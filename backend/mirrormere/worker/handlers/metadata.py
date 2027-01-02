"""Persistent exiftool daemon pool, PIL/ffprobe fallback, and EXIF/timestamp extraction."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import re
import selectors
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any

from PIL import ExifTags, Image

from mirrormere.config import BootstrapConfig
from mirrormere.db.connection import Database
from mirrormere.db.queries.assets import sync_asset_search_doc
from mirrormere.db.queries.jobs import enqueue_job
from mirrormere.db.queries.map_ocr import delete_asset_gps_rtree, upsert_asset_gps_rtree
from mirrormere.worker.handlers.scanner import (
    detect_pairs_for_library,
    format_utc_iso,
    mtime_ns_to_utc,
    newest_first_priority,
    parse_date_with_precision_from_filename,
    parse_date_with_precision_from_folder,
)

logger = logging.getLogger(__name__)

_EXIF_DT_RE = re.compile(
    r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$"
)
_XMP_DT_MIN_RE = re.compile(
    r"^(\d{4})[:\-](\d{2})[:\-](\d{2})[ T](\d{2}):(\d{2})(Z|[+-]\d{2}:?\d{2})?$"
)
_XMP_DATE_ONLY_RE = re.compile(r"^(\d{4})[:\-](\d{2})[:\-](\d{2})$")
_OFFSET_RE = re.compile(r"^([+-])(\d{2}):?(\d{2})$")
_XMP_GPS_DMS_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:deg|°)\s*(\d+(?:\.\d+)?)\s*['′]\s*(\d+(?:\.\d+)?)\s*[\"″]?\s*([NSEW])?\s*$",
    re.IGNORECASE,
)

_NS_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_NS_XML = "http://www.w3.org/XML/1998/namespace"
_NS_XMP = "http://ns.adobe.com/xap/1.0/"
_NS_DC = "http://purl.org/dc/elements/1.1/"
_NS_LR = "http://ns.adobe.com/lightroom/1.0/"
_NS_EXIF = "http://ns.adobe.com/exif/1.0/"
_NS_PHOTOSHOP = "http://ns.adobe.com/photoshop/1.0/"

_XMP_LABEL_TO_FLAG: dict[str, str] = {
    "green": "pick",
    "red": "reject",
}


def _parse_xmp_datetime(
    raw: Any,
    *,
    offset_raw: Any = None,
) -> tuple[datetime, int | None, str] | None:
    """Parse XMP ISO-8601/EXIF datetime strings, returning (utc_dt, tz_offset_min, precision)."""
    parsed = _parse_exif_datetime(raw, offset_raw=offset_raw)
    if parsed is not None:
        return parsed[0], parsed[1], "time"
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.startswith("0000"):
        return None

    m_min = _XMP_DT_MIN_RE.match(text)
    if m_min:
        year, month, day, hour, minute = (int(m_min.group(i)) for i in range(1, 6))
        tz_offset_min = _parse_offset_minutes(m_min.group(6))
        if tz_offset_min is None and offset_raw is not None:
            tz_offset_min = _parse_offset_minutes(str(offset_raw))
        tzinfo = timezone(timedelta(minutes=tz_offset_min)) if tz_offset_min is not None else UTC
        try:
            dt = datetime(year, month, day, hour, minute, 0, tzinfo=tzinfo)
        except ValueError:
            return None
        return dt.astimezone(UTC), tz_offset_min, "time"

    m_day = _XMP_DATE_ONLY_RE.match(text)
    if m_day:
        year, month, day = (int(m_day.group(i)) for i in range(1, 4))
        try:
            dt = datetime(year, month, day, 12, 0, 0, tzinfo=UTC)
        except ValueError:
            return None
        return dt, None, "day"

    return None


def _parse_xmp_gps_coord(raw_val: Any, ref: str | None = None) -> float | None:
    """Parse XMP GPS coordinate strings (DD,MM.mmmmN, DD,MM,SS.ssW, decimal, or DMS)."""
    if raw_val is None or isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, (int, float)):
        deg = float(raw_val)
        hemi = (ref or "").strip().upper()[:1]
        if hemi in ("S", "W"):
            return -abs(deg)
        return deg

    text = str(raw_val).strip()
    if not text:
        return None

    # Check human-readable DMS (e.g. 40 deg 26' 26.23" N)
    m_dms = _XMP_GPS_DMS_RE.match(text)
    if m_dms:
        d = float(m_dms.group(1))
        mins = float(m_dms.group(2))
        secs = float(m_dms.group(3))
        sign = -1.0 if d < 0 else 1.0
        deg = sign * (abs(d) + mins / 60.0 + secs / 3600.0)
        hemi = (m_dms.group(4) or ref or "").strip().upper()[:1]
        if hemi in ("S", "W"):
            deg = -abs(deg)
        elif hemi in ("N", "E"):
            deg = abs(deg)
        return deg

    trailing_hemi = ""
    if text[-1].upper() in ("N", "S", "E", "W"):
        trailing_hemi = text[-1].upper()
        text = text[:-1].strip()

    if "," in text:
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if len(parts) == 2:
            d = _to_float(parts[0])
            mins = _to_float(parts[1])
            if d is None or mins is None:
                return None
            sign = -1.0 if d < 0 else 1.0
            deg = sign * (abs(d) + abs(mins) / 60.0)
        elif len(parts) == 3:
            d = _to_float(parts[0])
            mins = _to_float(parts[1])
            secs = _to_float(parts[2])
            if d is None or mins is None or secs is None:
                return None
            sign = -1.0 if d < 0 else 1.0
            deg = sign * (abs(d) + abs(mins) / 60.0 + abs(secs) / 3600.0)
        else:
            return None
    else:
        deg_opt = _to_float(text)
        if deg_opt is None:
            return None
        deg = deg_opt

    hemi = trailing_hemi or (ref or "").strip().upper()[:1]
    if hemi in ("S", "W"):
        deg = -abs(deg)
    elif hemi in ("N", "E"):
        deg = abs(deg)
    return deg


def _extract_rdf_alt_text(elem: ET.Element) -> str | None:
    """Extract text from an rdf:Alt container (preferring xml:lang='x-default') or plain text."""
    li_tag = f"{{{_NS_RDF}}}li"
    lang_attr = f"{{{_NS_XML}}}lang"
    default_text: str | None = None
    first_text: str | None = None
    for li in elem.iter(li_tag):
        txt = (li.text or "").strip()
        if not txt:
            continue
        if first_text is None:
            first_text = txt
        if (li.attrib.get(lang_attr) or "").strip().lower() == "x-default":
            default_text = txt
            break
    if default_text is not None:
        return default_text
    if first_text is not None:
        return first_text
    direct = (elem.text or "").strip()
    return direct or None


def _extract_rdf_list(elem: ET.Element) -> list[str]:
    """Extract ordered non-empty strings from an rdf:Bag / rdf:Seq container or direct text."""
    li_tag = f"{{{_NS_RDF}}}li"
    items: list[str] = []
    for li in elem.iter(li_tag):
        txt = (li.text or "").strip()
        if txt:
            items.append(txt)
    if items:
        return items
    direct = (elem.text or "").strip()
    return [direct] if direct else []


def _parse_xmp_xml_root(raw_bytes: bytes) -> ET.Element | None:
    """Parse XMP RDF/XML bytes strictly via ElementTree, tolerating xpacket wrappers and BOM."""
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff").strip()
    if not text:
        return None
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        pass

    for start_tok, end_tok in (
        ("<x:xmpmeta", "</x:xmpmeta>"),
        ("<rdf:RDF", "</rdf:RDF>"),
    ):
        s_idx = text.find(start_tok)
        e_idx = text.rfind(end_tok)
        if s_idx != -1 and e_idx != -1 and e_idx > s_idx:
            snippet = text[s_idx : e_idx + len(end_tok)]
            try:
                return ET.fromstring(snippet)
            except ET.ParseError:
                continue
    return None


def find_companion_xmp_paths(abs_path: Path) -> list[Path]:
    """Find companion .xmp sidecars in merge order: stem.xmp first, then filename.xmp."""
    candidates: list[Path] = []
    seen: set[Path] = set()
    for pair in (
        (abs_path.with_suffix(".xmp"), abs_path.with_suffix(".XMP")),
        (Path(f"{abs_path}.xmp"), Path(f"{abs_path}.XMP")),
    ):
        for cand in pair:
            if cand.is_file():
                resolved = cand.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    candidates.append(cand)
                break
    return candidates


def parse_xmp_sidecar(path: Path) -> dict[str, Any]:
    """Fast O_RDONLY ElementTree parser for standard Lightroom/Darktable/ExifTool XMP sidecars."""
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            with os.fdopen(fd, "rb", closefd=False) as fh:
                raw_bytes = fh.read()
        finally:
            os.close(fd)
    except OSError as exc:
        logger.warning("Cannot read companion XMP sidecar %s: %s", path, exc)
        return {}

    root = _parse_xmp_xml_root(raw_bytes)
    if root is None:
        logger.warning("Malformed XML in companion XMP sidecar %s; skipping", path)
        return {}

    desc_tag = f"{{{_NS_RDF}}}Description"
    descriptions = list(root.iter(desc_tag))
    if not descriptions:
        return {}

    scalars: dict[str, str] = {}
    subjects: list[str] = []
    hier_subjects: list[str] = []
    title: str | None = None
    description: str | None = None
    creator: str | None = None
    copyright_txt: str | None = None

    scalar_keys: dict[str, str] = {
        f"{{{_NS_XMP}}}Rating": "rating_raw",
        f"{{{_NS_XMP}}}Label": "label",
        f"{{{_NS_XMP}}}CreateDate": "create_date",
        f"{{{_NS_EXIF}}}DateTimeOriginal": "date_time_original",
        f"{{{_NS_EXIF}}}GPSLatitude": "gps_lat_raw",
        f"{{{_NS_EXIF}}}GPSLatitudeRef": "gps_lat_ref",
        f"{{{_NS_EXIF}}}GPSLongitude": "gps_lon_raw",
        f"{{{_NS_EXIF}}}GPSLongitudeRef": "gps_lon_ref",
        f"{{{_NS_EXIF}}}GPSAltitude": "gps_alt_raw",
        f"{{{_NS_EXIF}}}GPSAltitudeRef": "gps_alt_ref",
        f"{{{_NS_PHOTOSHOP}}}DateCreated": "date_created",
        f"{{{_NS_PHOTOSHOP}}}City": "city",
        f"{{{_NS_PHOTOSHOP}}}State": "state",
        f"{{{_NS_PHOTOSHOP}}}Country": "country",
    }

    title_tag = f"{{{_NS_DC}}}title"
    desc_text_tag = f"{{{_NS_DC}}}description"
    subj_tag = f"{{{_NS_DC}}}subject"
    creator_tag = f"{{{_NS_DC}}}creator"
    rights_tag = f"{{{_NS_DC}}}rights"
    hier_tag = f"{{{_NS_LR}}}hierarchicalSubject"

    for desc in descriptions:
        for attr_k, attr_v in desc.attrib.items():
            val = attr_v.strip()
            if not val:
                continue
            mapped = scalar_keys.get(attr_k)
            if mapped is not None:
                scalars[mapped] = val
            elif attr_k == title_tag:
                title = val
            elif attr_k == desc_text_tag:
                description = val
            elif attr_k == creator_tag:
                creator = val
            elif attr_k == rights_tag:
                copyright_txt = val

        for child in desc:
            tag = child.tag
            mapped = scalar_keys.get(tag)
            if mapped is not None:
                txt = (child.text or "").strip()
                if txt:
                    scalars[mapped] = txt
            elif tag == title_tag:
                val = _extract_rdf_alt_text(child)
                if val:
                    title = val
            elif tag == desc_text_tag:
                val = _extract_rdf_alt_text(child)
                if val:
                    description = val
            elif tag == subj_tag:
                subjects.extend(_extract_rdf_list(child))
            elif tag == hier_tag:
                hier_subjects.extend(_extract_rdf_list(child))
            elif tag == creator_tag:
                creators = _extract_rdf_list(child)
                if creators:
                    creator = ", ".join(creators)
            elif tag == rights_tag:
                val = _extract_rdf_alt_text(child)
                if val:
                    copyright_txt = val

    out: dict[str, Any] = {}

    if "date_time_original" in scalars:
        out["date_time_original"] = scalars["date_time_original"]
    if "date_created" in scalars:
        out["date_created"] = scalars["date_created"]
    if "create_date" in scalars:
        out["create_date"] = scalars["create_date"]

    gps_lat = _parse_xmp_gps_coord(scalars.get("gps_lat_raw"), scalars.get("gps_lat_ref"))
    gps_lon = _parse_xmp_gps_coord(scalars.get("gps_lon_raw"), scalars.get("gps_lon_ref"))
    if (
        gps_lat is not None
        and gps_lon is not None
        and -90.0 <= gps_lat <= 90.0
        and -180.0 <= gps_lon <= 180.0
        and not (gps_lat == 0.0 and gps_lon == 0.0)
    ):
        out["gps_lat"] = gps_lat
        out["gps_lon"] = gps_lon

    gps_alt = _to_float(scalars.get("gps_alt_raw"))
    if gps_alt is not None:
        if _to_int(scalars.get("gps_alt_ref")) == 1:
            gps_alt = -abs(gps_alt)
        out["gps_alt_m"] = gps_alt

    rating_int = _to_int(scalars.get("rating_raw"))
    if rating_int is not None and 1 <= rating_int <= 5:
        out["rating"] = rating_int

    label_val = scalars.get("label")
    if label_val:
        out["label"] = label_val
        mapped_flag = _XMP_LABEL_TO_FLAG.get(label_val.strip().lower())
        if mapped_flag is not None:
            out["flag"] = mapped_flag

    if title:
        out["title"] = title
    if description:
        out["description"] = description
    if creator:
        out["creator"] = creator
    if copyright_txt:
        out["copyright"] = copyright_txt
    if subjects:
        out["subjects"] = list(dict.fromkeys(subjects))
    if hier_subjects:
        out["hierarchical_subjects"] = list(dict.fromkeys(hier_subjects))
    for loc_key in ("city", "state", "country"):
        if loc_key in scalars:
            out[loc_key] = scalars[loc_key]

    return out


def load_companion_xmp_metadata(abs_path: Path) -> tuple[dict[str, Any], list[Path]]:
    """Read and merge any companion .xmp sidecars next to abs_path (filename.xmp overrides stem.xmp)."""
    paths = find_companion_xmp_paths(abs_path)
    if not paths:
        return {}, []
    merged: dict[str, Any] = {}
    for p in paths:
        parsed = parse_xmp_sidecar(p)
        if not parsed:
            continue
        for k, v in parsed.items():
            if k in ("subjects", "hierarchical_subjects") and isinstance(v, list):
                existing = list(merged.get(k, []))
                seen_low = {s.lower() for s in existing}
                for item in v:
                    if item.lower() not in seen_low:
                        existing.append(item)
                        seen_low.add(item.lower())
                merged[k] = existing
            elif v is not None and v != "":
                merged[k] = v
    return merged, paths


def _parse_offset_minutes(offset_str: str | None) -> int | None:
    if not offset_str:
        return None
    s = offset_str.strip()
    if s.upper() == "Z":
        return 0
    m = _OFFSET_RE.match(s)
    if not m:
        return None
    sign = 1 if m.group(1) == "+" else -1
    hours = int(m.group(2))
    mins = int(m.group(3))
    if hours > 14 or mins >= 60:
        return None
    return sign * (hours * 60 + mins)


def _parse_exif_datetime(
    raw: Any,
    *,
    offset_raw: Any = None,
    subsec_raw: Any = None,
) -> tuple[datetime, int | None] | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text.startswith("0000"):
        return None
    m = _EXIF_DT_RE.match(text)
    if not m:
        return None
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    frac_str = m.group(7)
    tz_str = m.group(8)
    if not frac_str and subsec_raw is not None:
        digits = "".join(ch for ch in str(subsec_raw) if ch.isdigit())
        if digits:
            frac_str = digits
    microsecond = int((frac_str[:6]).ljust(6, "0")) if frac_str else 0

    tz_offset_min = _parse_offset_minutes(tz_str)
    if tz_offset_min is None and offset_raw is not None:
        tz_offset_min = _parse_offset_minutes(str(offset_raw))

    tzinfo = timezone(timedelta(minutes=tz_offset_min)) if tz_offset_min is not None else UTC
    try:
        dt = datetime(year, month, day, hour, minute, second, microsecond, tzinfo=tzinfo)
    except ValueError:
        return None
    return dt.astimezone(UTC), tz_offset_min


def _format_shutter_display(seconds: float | None) -> str | None:
    if seconds is None or seconds <= 0:
        return None
    if seconds >= 1.0:
        if abs(seconds - round(seconds)) < 0.05:
            return f"{int(round(seconds))}s"
        return f"{seconds:.1f}s"
    denom = round(1.0 / seconds)
    if denom >= 2:
        return f"1/{denom}s"
    return f"{seconds:.2f}s"


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip()
    if not text:
        return None
    if "/" in text:
        try:
            return float(Fraction(text))
        except (ValueError, ZeroDivisionError):
            return None
    try:
        return float(text.split()[0])
    except ValueError:
        return None


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    if f is None:
        return None
    return int(round(f))


def _to_str(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, list):
        items = [str(x).strip() for x in val if x is not None and str(x).strip()]
        return ", ".join(items) if items else None
    text = str(val).strip()
    return text if text else None


class _ExifToolDaemon:
    """Single persistent `exiftool -stay_open True -@ -` subprocess."""

    def __init__(
        self,
        exiftool_bin: str,
        *,
        max_files_before_recycle: int = 10_000,
        timeout_s: float = 10.0,
    ) -> None:
        self._bin = exiftool_bin
        self._max_files = max_files_before_recycle
        self._timeout_s = timeout_s
        self._proc: subprocess.Popen[bytes] | None = None
        self._seq = 0
        self._processed_count = 0

    def _ensure_started(self) -> subprocess.Popen[bytes]:
        if self._proc is not None and self._proc.poll() is None:
            if self._processed_count < self._max_files:
                return self._proc
            self.close()

        self._processed_count = 0
        self._proc = subprocess.Popen(
            [
                self._bin,
                "-stay_open",
                "True",
                "-@",
                "-",
                "-common_args",
                "-json",
                "-n",
                "-G1",
                "-s",
                "-fast",
                "-charset",
                "filename=utf8",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return self._proc

    def execute_batch(self, paths: list[Path]) -> list[dict[str, Any]]:
        if not paths:
            return []
        proc = self._ensure_started()
        assert proc.stdin is not None and proc.stdout is not None

        self._seq += 1
        marker = f"{{ready{self._seq}}}".encode("ascii")
        cmd_lines = [str(p) for p in paths]
        cmd_lines.append(f"-execute{self._seq}")
        payload = ("\n".join(cmd_lines) + "\n").encode("utf-8")

        try:
            proc.stdin.write(payload)
            proc.stdin.flush()
        except OSError:
            self.close()
            raise

        buf = bytearray()
        deadline = time.monotonic() + self._timeout_s
        sel = selectors.DefaultSelector()
        fd = proc.stdout.fileno()
        sel.register(fd, selectors.EVENT_READ)
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise TimeoutError(f"exiftool batch timed out after {self._timeout_s}s")
                events = sel.select(timeout=min(0.25, remaining))
                if not events:
                    if proc.poll() is not None:
                        self.close()
                        raise RuntimeError("exiftool process exited unexpectedly")
                    continue
                chunk = os.read(fd, 65_536)
                if not chunk:
                    self.close()
                    raise RuntimeError("exiftool stdout closed unexpectedly")
                buf.extend(chunk)
                idx = buf.find(marker)
                if idx != -1:
                    raw_out = bytes(buf[:idx]).decode("utf-8", errors="replace").strip()
                    break
        finally:
            sel.close()

        self._processed_count += len(paths)
        if not raw_out:
            return [{} for _ in paths]

        # Extract JSON array cleanly
        start = raw_out.find("[")
        end = raw_out.rfind("]")
        if start == -1 or end == -1 or end < start:
            return [{} for _ in paths]
        try:
            parsed = json.loads(raw_out[start : end + 1])
            if isinstance(parsed, list):
                return [item if isinstance(item, dict) else {} for item in parsed]
        except json.JSONDecodeError:
            logger.warning("Failed to decode exiftool JSON output")
        return [{} for _ in paths]

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write(b"-stay_open\nFalse\n")
                    proc.stdin.flush()
                    proc.stdin.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        finally:
            if proc.stdout is not None:
                with contextlib.suppress(OSError):
                    proc.stdout.close()


class ExifToolPool:
    """Thread-safe pool of persistent exiftool daemons with clean shutdown and PIL/ffprobe fallback."""

    def __init__(
        self,
        pool_size: int = 3,
        *,
        exiftool_bin: str | None = None,
        timeout_s: float = 10.0,
    ) -> None:
        self.pool_size = max(1, int(pool_size))
        self._bin = exiftool_bin if exiftool_bin is not None else (
            shutil.which("exiftool")
            or next(
                (p for p in ("/usr/bin/vendor_perl/exiftool", "/usr/bin/site_perl/exiftool", "/usr/local/bin/exiftool") if Path(p).is_file()),
                None,
            )
        )
        self._timeout_s = timeout_s
        self._daemons: list[_ExifToolDaemon] = []
        self._queue: queue.Queue[_ExifToolDaemon] = queue.Queue()
        self._closed = False
        self._lock = threading.Lock()
        self.extractor_version = "fallback-pil-ffprobe"

        if self._bin:
            for _ in range(self.pool_size):
                d = _ExifToolDaemon(self._bin, timeout_s=self._timeout_s)
                self._daemons.append(d)
                self._queue.put(d)
            self.extractor_version = f"exiftool-{self._detect_version()}"

    @property
    def available(self) -> bool:
        return bool(self._bin) and not self._closed

    def _detect_version(self) -> str:
        if not self._bin:
            return "none"
        try:
            proc = subprocess.run(
                [self._bin, "-ver"],
                capture_output=True,
                text=True,
                timeout=3.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return "unknown"

    def read_tags(self, path: Path) -> dict[str, Any]:
        """Extract raw metadata dict for a single path using the daemon pool or fallback."""
        results = self.read_batch([path])
        return results[0] if results else {}

    def read_batch(self, paths: list[Path]) -> list[dict[str, Any]]:
        if not paths:
            return []
        if not self.available:
            return [_fallback_extract_raw(p) for p in paths]

        daemon = self._queue.get()
        try:
            if self._closed:
                return [_fallback_extract_raw(p) for p in paths]
            try:
                return daemon.execute_batch(paths)
            except Exception as exc:
                logger.warning("exiftool batch failed (%s); falling back to PIL/ffprobe", exc)
                daemon.close()
                return [_fallback_extract_raw(p) for p in paths]
        finally:
            if not self._closed:
                self._queue.put(daemon)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for daemon in self._daemons:
                daemon.close()
            self._daemons.clear()

    def __enter__(self) -> ExifToolPool:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _dms_to_deg(val: Any, ref: str | None) -> float | None:
    if isinstance(val, (int, float)):
        deg = float(val)
    elif isinstance(val, (tuple, list)) and len(val) >= 3:
        d = _to_float(val[0])
        m = _to_float(val[1])
        s = _to_float(val[2])
        if d is None or m is None or s is None:
            return None
        deg = d + m / 60.0 + s / 3600.0
    else:
        return None
    if ref and str(ref).upper() in ("S", "W"):
        deg = -abs(deg)
    return deg


def _fallback_extract_raw(path: Path) -> dict[str, Any]:
    """Safe read-only PIL / ffprobe fallback when exiftool is absent."""
    result: dict[str, Any] = {"SourceFile": str(path)}
    ext = path.suffix.lstrip(".").lower()

    # Video fallback via ffprobe
    if ext in {"mov", "mp4", "m4v", "avi", "3gp", "mkv", "webm"}:
        ffprobe = shutil.which("ffprobe")
        if ffprobe:
            try:
                proc = subprocess.run(
                    [
                        ffprobe,
                        "-v",
                        "quiet",
                        "-print_format",
                        "json",
                        "-show_format",
                        "-show_streams",
                        str(path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    data = json.loads(proc.stdout)
                    fmt = data.get("format", {})
                    tags = fmt.get("tags", {}) or {}
                    if "duration" in fmt:
                        result["QuickTime:Duration"] = _to_float(fmt["duration"])
                    if "creation_time" in tags:
                        result["QuickTime:CreationDate"] = tags["creation_time"]
                    for k, v in tags.items():
                        if "content.identifier" in k.lower():
                            result["QuickTime:ContentIdentifier"] = v
                    for st in data.get("streams", []):
                        if st.get("codec_type") == "video":
                            result["File:ImageWidth"] = st.get("width")
                            result["File:ImageHeight"] = st.get("height")
                            result["QuickTime:VideoCodec"] = st.get("codec_name")
                            fps_raw = st.get("avg_frame_rate") or st.get("r_frame_rate")
                            fps = _to_float(fps_raw)
                            if fps and fps > 0:
                                result["QuickTime:VideoFrameRate"] = fps
                        elif st.get("codec_type") == "audio":
                            result["QuickTime:AudioCodec"] = st.get("codec_name")
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
                pass
        return result

    # Image fallback via Pillow strictly O_RDONLY
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            with os.fdopen(fd, "rb", closefd=False) as fh, Image.open(fh) as img:
                result["File:ImageWidth"] = img.width
                result["File:ImageHeight"] = img.height
                exif = img.getexif()
                if exif:
                    tag_map = {ExifTags.TAGS.get(k, str(k)): v for k, v in exif.items()}
                    if "Make" in tag_map:
                        result["IFD0:Make"] = _to_str(tag_map["Make"])
                    if "Model" in tag_map:
                        result["IFD0:Model"] = _to_str(tag_map["Model"])
                    if "Orientation" in tag_map:
                        result["IFD0:Orientation"] = _to_int(tag_map["Orientation"])
                    if "Software" in tag_map:
                        result["IFD0:Software"] = _to_str(tag_map["Software"])
                    if "DateTime" in tag_map:
                        result["IFD0:ModifyDate"] = _to_str(tag_map["DateTime"])

                    # Sub-IFDs (ExifIFD = 0x8769, GPSInfo = 0x8825)
                    try:
                        exif_ifd = exif.get_ifd(0x8769)
                        for k, v in exif_ifd.items():
                            tname = ExifTags.TAGS.get(k, str(k))
                            if tname == "DateTimeOriginal":
                                result["ExifIFD:DateTimeOriginal"] = _to_str(v)
                            elif tname == "DateTimeDigitized":
                                result["ExifIFD:CreateDate"] = _to_str(v)
                            elif tname == "OffsetTimeOriginal":
                                result["ExifIFD:OffsetTimeOriginal"] = _to_str(v)
                            elif tname == "SubSecTimeOriginal":
                                result["ExifIFD:SubSecTimeOriginal"] = _to_str(v)
                            elif tname == "LensModel":
                                result["ExifIFD:LensModel"] = _to_str(v)
                            elif tname == "FocalLength":
                                result["ExifIFD:FocalLength"] = _to_float(v)
                            elif tname == "FNumber":
                                result["ExifIFD:FNumber"] = _to_float(v)
                            elif tname == "ExposureTime":
                                result["ExifIFD:ExposureTime"] = _to_float(v)
                            elif tname == "ISOSpeedRatings":
                                result["ExifIFD:ISO"] = _to_int(v)
                    except Exception:
                        pass

                    try:
                        gps_ifd = exif.get_ifd(0x8825)
                        gps_named = {ExifTags.GPSTAGS.get(k, str(k)): v for k, v in gps_ifd.items()}
                        lat = _dms_to_deg(
                            gps_named.get("GPSLatitude"),
                            _to_str(gps_named.get("GPSLatitudeRef")),
                        )
                        lon = _dms_to_deg(
                            gps_named.get("GPSLongitude"),
                            _to_str(gps_named.get("GPSLongitudeRef")),
                        )
                        if lat is not None and lon is not None:
                            result["Composite:GPSLatitude"] = lat
                            result["Composite:GPSLongitude"] = lon
                        alt = _to_float(gps_named.get("GPSAltitude"))
                        if alt is not None:
                            if _to_int(gps_named.get("GPSAltitudeRef")) == 1:
                                alt = -abs(alt)
                            result["Composite:GPSAltitude"] = alt
                    except Exception:
                        pass
        finally:
            os.close(fd)
    except Exception as exc:
        logger.debug("PIL metadata fallback skipped for %s: %s", path, exc)

    return result


def _lookup_tag(raw: dict[str, Any], *keys: str) -> Any:
    """Look up a tag by exact G1:Name key first, then by bare tag suffix."""
    for key in keys:
        if key in raw and raw[key] is not None and raw[key] != "":
            return raw[key]
    # Suffix match (e.g., 'DateTimeOriginal' matches 'ExifIFD:DateTimeOriginal')
    lower_targets = [k.split(":", 1)[-1].lower() for k in keys]
    for raw_k, val in raw.items():
        if val is None or val == "":
            continue
        bare = raw_k.split(":", 1)[-1].lower()
        if bare in lower_targets:
            return val
    return None


_PRECISION_ORDER: dict[str, int] = {"year": 0, "month": 1, "day": 2, "time": 3}


def _dates_disagree(
    dt_a: datetime,
    prec_a: str,
    dt_b: datetime,
    prec_b: str,
) -> bool:
    """Compare two capture dates at the coarser of their precisions (year, month, or day)."""
    level = min(_PRECISION_ORDER.get(prec_a, 3), _PRECISION_ORDER.get(prec_b, 3))
    if level == 0:
        return dt_a.year != dt_b.year
    if level == 1:
        return (dt_a.year, dt_a.month) != (dt_b.year, dt_b.month)
    return (dt_a.year, dt_a.month, dt_a.day) != (dt_b.year, dt_b.month, dt_b.day)


def parse_normalized_metadata(
    raw: dict[str, Any],
    *,
    filename: str,
    mtime_ns: int,
    dir_path: str = "",
    sidecar_xmp: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize raw exiftool/fallback tags + companion XMP sidecar overrides into asset + asset_metadata columns."""
    xmp = sidecar_xmp or {}
    # Timestamp precedence:
    # 0. Explicit companion .xmp sidecar override (exif:DateTimeOriginal > photoshop:DateCreated > xmp:CreateDate)
    # 1. Archival scan guard: leading-year filename ("1995 Holiday 3") overriding conflicting scanner EXIF
    #    when enclosing folder is absent or matches the scan year (records date_conflict_year for review).
    # 2. SubSecDateTimeOriginal / DateTimeOriginal -> exif_original
    # 3. ExifIFD:CreateDate / CreateDate -> exif_create
    # 4. XMP:DateCreated / XMP:CreateDate -> xmp
    # 5. QuickTime:CreationDate / QuickTime:MediaCreateDate / QuickTime:CreateDate -> quicktime
    # 6. Filename date/timestamp -> filename
    # 7. Enclosing folder date/year -> folder
    # 8. File mtime_ns -> mtime
    offset_raw = _lookup_tag(
        raw,
        "ExifIFD:OffsetTimeOriginal",
        "ExifIFD:OffsetTimeDigitized",
        "ExifIFD:OffsetTime",
    )
    subsec_raw = _lookup_tag(
        raw,
        "ExifIFD:SubSecTimeOriginal",
        "ExifIFD:SubSecTimeDigitized",
        "ExifIFD:SubSecTime",
    )

    sidecar_dt: datetime | None = None
    sidecar_tz_min: int | None = None
    sidecar_date_precision: str = "time"
    sidecar_date_raw: str | None = None
    for xmp_dt_key in ("date_time_original", "date_created", "create_date"):
        val = xmp.get(xmp_dt_key)
        if not val:
            continue
        parsed_xmp_dt = _parse_xmp_datetime(val, offset_raw=offset_raw)
        if parsed_xmp_dt is not None:
            sidecar_dt, sidecar_tz_min, sidecar_date_precision = parsed_xmp_dt
            sidecar_date_raw = str(val).strip()
            break

    camera_dt: datetime | None = None
    tz_offset_min: int | None = None
    camera_source: str | None = None
    date_time_original_raw = sidecar_date_raw or _to_str(
        _lookup_tag(raw, "Composite:SubSecDateTimeOriginal", "ExifIFD:DateTimeOriginal")
    )

    candidates: list[tuple[str, tuple[str, ...]]] = [
        ("exif_original", ("Composite:SubSecDateTimeOriginal", "ExifIFD:DateTimeOriginal")),
        ("exif_create", ("ExifIFD:CreateDate", "IFD0:CreateDate", "Composite:SubSecCreateDate")),
        ("xmp", ("XMP-photoshop:DateCreated", "XMP-xmp:CreateDate", "XMP:DateCreated", "XMP:CreateDate")),
        (
            "quicktime",
            (
                "QuickTime:CreationDate",
                "Keys:CreationDate",
                "QuickTime:MediaCreateDate",
                "QuickTime:CreateDate",
                "Track1:MediaCreateDate",
            ),
        ),
    ]

    for source_name, tag_keys in candidates:
        for tk in tag_keys:
            val = raw.get(tk)
            if val is None:
                continue
            parsed = _parse_exif_datetime(val, offset_raw=offset_raw, subsec_raw=subsec_raw)
            if parsed is not None:
                camera_dt, tz_offset_min = parsed
                camera_source = source_name
                break
        if camera_dt is not None:
            break

    # Suffix fallback for DateTimeOriginal / CreateDate if group name differed
    if camera_dt is None:
        for source_name, bare_key in (
            ("exif_original", "DateTimeOriginal"),
            ("exif_create", "CreateDate"),
            ("quicktime", "MediaCreateDate"),
        ):
            val = _lookup_tag(raw, bare_key)
            parsed = _parse_exif_datetime(val, offset_raw=offset_raw, subsec_raw=subsec_raw)
            if parsed is not None:
                camera_dt, tz_offset_min = parsed
                camera_source = source_name
                break

    fn_parsed = parse_date_with_precision_from_filename(filename)
    folder_parsed = parse_date_with_precision_from_folder(dir_path)

    # Archival scan heuristic: year-prefixed filename ("1995 Holiday 3") beats a conflicting scanner EXIF
    # year when the folder either has no date or agrees with the filename year.
    is_archival_scan = (
        sidecar_dt is None
        and fn_parsed is not None
        and fn_parsed[1] == "year"
        and camera_dt is not None
        and fn_parsed[0].year != camera_dt.year
        and (folder_parsed is None or folder_parsed[0].year == fn_parsed[0].year)
    )

    # If a companion .xmp sidecar merely echoed the camera's own capture timestamp (same second),
    # keep the camera's native timestamp so subsecond precision and EXIF timezone stay intact.
    xmp_echoes_camera = (
        sidecar_dt is not None
        and camera_dt is not None
        and sidecar_date_precision == "time"
        and abs((sidecar_dt - camera_dt).total_seconds()) <= 2.0
    )

    if sidecar_dt is not None and not xmp_echoes_camera:
        captured_dt = sidecar_dt
        date_precision = sidecar_date_precision
        date_source = "xmp"
        date_origin = "camera"
        tz_offset_min = sidecar_tz_min
    elif is_archival_scan and fn_parsed is not None:
        captured_dt, date_precision = fn_parsed
        date_source = "filename"
        date_origin = "filename"
        tz_offset_min = None
    elif camera_dt is not None and camera_source is not None:
        captured_dt = camera_dt
        date_precision = "time"
        date_source = camera_source
        date_origin = "camera"
    elif fn_parsed is not None:
        captured_dt, date_precision = fn_parsed
        date_source = "filename"
        date_origin = "filename"
    elif folder_parsed is not None:
        captured_dt, date_precision = folder_parsed
        # asset_metadata.date_source CHECK constraint allows 'filename' / 'mtime'; assets.date_origin tracks 'folder'
        date_source = "filename"
        date_origin = "folder"
    else:
        captured_dt = mtime_ns_to_utc(mtime_ns)
        date_precision = "day"
        date_source = "mtime"
        date_origin = "mtime"

    # Detect reviewable conflicts between camera EXIF, filename date, and folder date
    # (Skip flagging a conflict when an explicit XMP sidecar intentionally overrode the date.)
    date_conflict_year: int | None = None
    if sidecar_dt is None:
        other_sources: list[tuple[datetime, str]] = []
        if folder_parsed is not None:
            other_sources.append(folder_parsed)
        if fn_parsed is not None:
            other_sources.append(fn_parsed)
        if camera_dt is not None:
            other_sources.append((camera_dt, "time"))
        for other_dt, other_prec in other_sources:
            if _dates_disagree(captured_dt, date_precision, other_dt, other_prec):
                date_conflict_year = other_dt.year
                break

    # Dimensions & Orientation
    orientation = _to_int(_lookup_tag(raw, "IFD0:Orientation", "Orientation")) or 1
    if not (1 <= orientation <= 8):
        orientation = 1

    raw_w = _to_int(
        _lookup_tag(
            raw,
            "File:ImageWidth",
            "EXIF:ExifImageWidth",
            "ExifIFD:ExifImageWidth",
            "QuickTime:ImageWidth",
            "ImageWidth",
        )
    )
    raw_h = _to_int(
        _lookup_tag(
            raw,
            "File:ImageHeight",
            "EXIF:ExifImageHeight",
            "ExifIFD:ExifImageHeight",
            "QuickTime:ImageHeight",
            "ImageHeight",
        )
    )
    # Apply EXIF orientation swap for 90°/270° rotated photos
    if raw_w and raw_h and orientation in (5, 6, 7, 8):
        width, height = raw_h, raw_w
    else:
        width, height = raw_w, raw_h
    aspect_ratio = round(width / height, 5) if (width and height and height > 0) else None

    # Duration (videos / Live Photo .mov)
    dur_sec = _to_float(
        _lookup_tag(
            raw,
            "Composite:Duration",
            "QuickTime:Duration",
            "QuickTime:MediaDuration",
            "Track1:MediaDuration",
            "Duration",
        )
    )
    duration_ms = int(round(dur_sec * 1000)) if (dur_sec is not None and dur_sec > 0) else None

    # GPS (companion XMP sidecar overrides raw file defaults when present)
    sidecar_lat = _to_float(xmp.get("gps_lat"))
    sidecar_lon = _to_float(xmp.get("gps_lon"))
    if (
        sidecar_lat is not None
        and sidecar_lon is not None
        and -90.0 <= sidecar_lat <= 90.0
        and -180.0 <= sidecar_lon <= 180.0
        and not (sidecar_lat == 0.0 and sidecar_lon == 0.0)
    ):
        gps_lat: float | None = sidecar_lat
        gps_lon: float | None = sidecar_lon
    else:
        gps_lat = _to_float(_lookup_tag(raw, "Composite:GPSLatitude", "GPS:GPSLatitude", "GPSLatitude"))
        gps_lon = _to_float(_lookup_tag(raw, "Composite:GPSLongitude", "GPS:GPSLongitude", "GPSLongitude"))
        gps_lat_ref = _to_str(_lookup_tag(raw, "GPS:GPSLatitudeRef", "GPSLatitudeRef"))
        gps_lon_ref = _to_str(_lookup_tag(raw, "GPS:GPSLongitudeRef", "GPSLongitudeRef"))
        if gps_lat is not None and gps_lat_ref and gps_lat_ref.upper().startswith("S") and gps_lat > 0:
            gps_lat = -gps_lat
        if gps_lon is not None and gps_lon_ref and gps_lon_ref.upper().startswith("W") and gps_lon > 0:
            gps_lon = -gps_lon
        if (
            gps_lat is None
            or gps_lon is None
            or not (-90.0 <= gps_lat <= 90.0 and -180.0 <= gps_lon <= 180.0)
            or (gps_lat == 0.0 and gps_lon == 0.0)
        ):
            gps_lat = None
            gps_lon = None

    sidecar_alt = _to_float(xmp.get("gps_alt_m"))
    gps_alt_m = (
        sidecar_alt
        if sidecar_alt is not None
        else _to_float(_lookup_tag(raw, "Composite:GPSAltitude", "GPS:GPSAltitude", "GPSAltitude"))
    )
    gps_img_direction = _to_float(_lookup_tag(raw, "GPS:GPSImgDirection", "GPSImgDirection"))
    gps_accuracy_m = _to_float(_lookup_tag(raw, "GPS:GPSHPositioningError", "GPSHPositioningError"))

    # Camera & exposure
    shutter_sec = _to_float(
        _lookup_tag(raw, "ExifIFD:ExposureTime", "Composite:ShutterSpeed", "ExposureTime")
    )
    shutter_display = _format_shutter_display(shutter_sec)

    flash_val = _lookup_tag(raw, "ExifIFD:Flash", "Flash")
    flash_fired: int | None = None
    if isinstance(flash_val, (int, float)):
        flash_fired = 1 if (int(flash_val) & 1) else 0
    elif isinstance(flash_val, str) and flash_val.strip():
        flash_fired = 1 if ("fired" in flash_val.lower() and "did not" not in flash_val.lower()) else 0

    # Keywords (merge sidecar dc:subject + lr:hierarchicalSubject with raw IPTC/XMP keywords)
    merged_keywords: list[str] = []
    seen_kw: set[str] = set()

    def _add_kw(term: str) -> None:
        cleaned = term.strip()
        if cleaned and cleaned.lower() not in seen_kw:
            seen_kw.add(cleaned.lower())
            merged_keywords.append(cleaned)

    for subj in xmp.get("subjects") or []:
        _add_kw(str(subj))
    for h_subj in xmp.get("hierarchical_subjects") or []:
        h_str = str(h_subj).strip()
        if h_str:
            for node in h_str.split("|"):
                _add_kw(node)

    kw_raw = _lookup_tag(raw, "IPTC:Keywords", "XMP-dc:Subject", "XMP:Subject", "Keywords")
    if isinstance(kw_raw, list):
        for k in kw_raw:
            _add_kw(str(k))
    elif isinstance(kw_raw, str) and kw_raw.strip():
        _add_kw(kw_raw)

    keywords_json: str | None = json.dumps(merged_keywords) if merged_keywords else None

    apple_content_id = _to_str(
        _lookup_tag(
            raw,
            "QuickTime:ContentIdentifier",
            "Keys:ContentIdentifier",
            "MakerNotes:ContentIdentifier",
            "Apple:ContentIdentifier",
            "MakerNotes:AssetIdentifier",
            "QuickTime:MediaGroupUUID",
            "ContentIdentifier",
        )
    )

    local_captured_dt = (
        captured_dt + timedelta(minutes=tz_offset_min)
        if tz_offset_min is not None
        else captured_dt
    )

    return {
        "captured_at_utc": format_utc_iso(captured_dt),
        "captured_tz_offset_min": tz_offset_min,
        "captured_year": local_captured_dt.year,
        "captured_month": local_captured_dt.month,
        "captured_day": local_captured_dt.day,
        "date_source": date_source,
        "date_precision": date_precision,
        "date_origin": date_origin,
        "date_conflict_year": date_conflict_year,
        "date_time_original_raw": date_time_original_raw,
        "offset_time_original": _to_str(offset_raw),
        "subsec_time": _to_str(subsec_raw),
        "width": width,
        "height": height,
        "orientation": orientation,
        "aspect_ratio": aspect_ratio,
        "duration_ms": duration_ms,
        "camera_make": _to_str(_lookup_tag(raw, "IFD0:Make", "QuickTime:Make", "Make")),
        "camera_model": _to_str(_lookup_tag(raw, "IFD0:Model", "QuickTime:Model", "Model")),
        "lens_make": _to_str(_lookup_tag(raw, "ExifIFD:LensMake", "LensMake")),
        "lens_model": _to_str(
            _lookup_tag(raw, "ExifIFD:LensModel", "Composite:LensID", "LensModel", "Lens")
        ),
        "camera_serial": _to_str(_lookup_tag(raw, "ExifIFD:SerialNumber", "SerialNumber")),
        "focal_length_mm": _to_float(_lookup_tag(raw, "ExifIFD:FocalLength", "FocalLength")),
        "focal_length_35mm": _to_float(
            _lookup_tag(
                raw,
                "ExifIFD:FocalLengthIn35mmFormat",
                "Composite:FocalLength35efl",
                "FocalLengthIn35mmFormat",
            )
        ),
        "aperture_fnumber": _to_float(
            _lookup_tag(raw, "ExifIFD:FNumber", "Composite:Aperture", "FNumber")
        ),
        "shutter_speed_sec": shutter_sec,
        "shutter_display": shutter_display,
        "iso": _to_int(_lookup_tag(raw, "ExifIFD:ISO", "ISO")),
        "exposure_bias_ev": _to_float(
            _lookup_tag(raw, "ExifIFD:ExposureCompensation", "ExposureCompensation")
        ),
        "metering_mode": _to_str(_lookup_tag(raw, "ExifIFD:MeteringMode", "MeteringMode")),
        "flash_fired": flash_fired,
        "white_balance_mode": _to_str(_lookup_tag(raw, "ExifIFD:WhiteBalance", "WhiteBalance")),
        "gps_lat": gps_lat,
        "gps_lon": gps_lon,
        "gps_alt_m": gps_alt_m,
        "gps_img_direction": gps_img_direction,
        "gps_accuracy_m": gps_accuracy_m,
        "title": _to_str(xmp.get("title")) or _to_str(_lookup_tag(raw, "XMP-dc:Title", "IPTC:ObjectName", "Title")),
        "caption": _to_str(xmp.get("description"))
        or _to_str(
            _lookup_tag(
                raw,
                "XMP-dc:Description",
                "IPTC:Caption-Abstract",
                "IFD0:ImageDescription",
                "Description",
            )
        ),
        "creator": _to_str(xmp.get("creator")) or _to_str(_lookup_tag(raw, "XMP-dc:Creator", "IFD0:Artist", "Artist")),
        "copyright": _to_str(xmp.get("copyright"))
        or _to_str(_lookup_tag(raw, "XMP-dc:Rights", "IFD0:Copyright", "Copyright")),
        "keywords_json": keywords_json,
        "icc_profile_name": _to_str(
            _lookup_tag(raw, "ICC_Profile:ProfileDescription", "ProfileDescription")
        ),
        "software": _to_str(_lookup_tag(raw, "IFD0:Software", "QuickTime:Software", "Software")),
        "video_codec": _to_str(
            _lookup_tag(raw, "QuickTime:CompressorID", "QuickTime:VideoCodec", "CompressorName")
        ),
        "audio_codec": _to_str(
            _lookup_tag(raw, "QuickTime:AudioFormat", "QuickTime:AudioCodec", "AudioFormat")
        ),
        "fps": _to_float(
            _lookup_tag(raw, "QuickTime:VideoFrameRate", "Track1:VideoFrameRate", "VideoFrameRate")
        ),
        "apple_content_id": apple_content_id,
        "has_gps": 1 if (gps_lat is not None and gps_lon is not None) else 0,
        "xmp_rating": xmp.get("rating") if isinstance(xmp.get("rating"), int) and 1 <= xmp["rating"] <= 5 else None,
        "xmp_flag": xmp.get("flag") if xmp.get("flag") in ("pick", "reject") else None,
        "xmp_city": _to_str(xmp.get("city")),
        "xmp_state": _to_str(xmp.get("state")),
        "xmp_country": _to_str(xmp.get("country")),
    }


def extract_metadata(
    db: Database,
    config: BootstrapConfig,
    asset_id: int,
    *,
    exiftool_pool: ExifToolPool | None = None,
    enqueue_downstream: bool = True,
) -> dict[str, Any] | None:
    """Extract EXIF/video metadata for an asset, update DB + FTS5, and enqueue downstream jobs."""
    _ = config  # kept for uniform handler signature
    with db.read_conn() as rconn:
        row = rconn.execute(
            """
            SELECT
                a.id, a.library_id, a.rel_path, a.dir_path, a.filename, a.media_type,
                a.mtime_ns, a.primary_asset_id, l.root_path
            FROM assets a
            JOIN libraries l ON l.id = a.library_id
            WHERE a.id = ?
            """,
            (asset_id,),
        ).fetchone()
    if row is None:
        return None

    abs_path = Path(str(row["root_path"])).expanduser().resolve() / str(row["rel_path"])
    if not abs_path.is_file():
        logger.warning("Asset %d source file missing on disk: %s", asset_id, abs_path)
        return None

    own_pool: ExifToolPool | None = None
    pool = exiftool_pool
    if pool is None:
        own_pool = ExifToolPool(pool_size=1)
        pool = own_pool

    try:
        raw_tags = pool.read_tags(abs_path)
        extractor_version = pool.extractor_version
    finally:
        if own_pool is not None:
            own_pool.close()

    sidecar_xmp, sidecar_paths = load_companion_xmp_metadata(abs_path)

    norm = parse_normalized_metadata(
        raw_tags,
        filename=str(row["filename"]),
        mtime_ns=int(row["mtime_ns"]),
        dir_path=str(row["dir_path"] or ""),
        sidecar_xmp=sidecar_xmp,
    )
    raw_for_storage = dict(raw_tags)
    if sidecar_xmp:
        raw_for_storage["_sidecar_xmp"] = sidecar_xmp
    raw_exif_json = json.dumps(raw_for_storage, default=str, separators=(",", ":"))

    with db.write_tx() as wconn:
        wconn.execute(
            """
            INSERT INTO asset_metadata (
                asset_id,
                camera_make, camera_model, lens_make, lens_model, camera_serial,
                focal_length_mm, focal_length_35mm, aperture_fnumber,
                shutter_speed_sec, shutter_display, iso, exposure_bias_ev,
                metering_mode, flash_fired, white_balance_mode,
                date_time_original_raw, offset_time_original, subsec_time, date_source,
                gps_lat, gps_lon, gps_alt_m, gps_img_direction, gps_accuracy_m,
                title, caption, creator, copyright, keywords_json,
                icc_profile_name, software,
                video_codec, audio_codec, fps, apple_content_id,
                raw_exif_json, extractor_version, extracted_at
            )
            VALUES (
                ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?,
                ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            )
            ON CONFLICT(asset_id) DO UPDATE SET
                camera_make            = excluded.camera_make,
                camera_model           = excluded.camera_model,
                lens_make              = excluded.lens_make,
                lens_model             = excluded.lens_model,
                camera_serial          = excluded.camera_serial,
                focal_length_mm        = excluded.focal_length_mm,
                focal_length_35mm      = excluded.focal_length_35mm,
                aperture_fnumber       = excluded.aperture_fnumber,
                shutter_speed_sec      = excluded.shutter_speed_sec,
                shutter_display        = excluded.shutter_display,
                iso                    = excluded.iso,
                exposure_bias_ev       = excluded.exposure_bias_ev,
                metering_mode          = excluded.metering_mode,
                flash_fired            = excluded.flash_fired,
                white_balance_mode     = excluded.white_balance_mode,
                date_time_original_raw = excluded.date_time_original_raw,
                offset_time_original   = excluded.offset_time_original,
                subsec_time            = excluded.subsec_time,
                date_source            = excluded.date_source,
                gps_lat                = excluded.gps_lat,
                gps_lon                = excluded.gps_lon,
                gps_alt_m              = excluded.gps_alt_m,
                gps_img_direction      = excluded.gps_img_direction,
                gps_accuracy_m         = excluded.gps_accuracy_m,
                title                  = excluded.title,
                caption                = excluded.caption,
                creator                = excluded.creator,
                copyright              = excluded.copyright,
                keywords_json          = excluded.keywords_json,
                icc_profile_name       = excluded.icc_profile_name,
                software               = excluded.software,
                video_codec            = excluded.video_codec,
                audio_codec            = excluded.audio_codec,
                fps                    = excluded.fps,
                apple_content_id       = excluded.apple_content_id,
                raw_exif_json          = excluded.raw_exif_json,
                extractor_version      = excluded.extractor_version,
                extracted_at           = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (
                asset_id,
                norm["camera_make"],
                norm["camera_model"],
                norm["lens_make"],
                norm["lens_model"],
                norm["camera_serial"],
                norm["focal_length_mm"],
                norm["focal_length_35mm"],
                norm["aperture_fnumber"],
                norm["shutter_speed_sec"],
                norm["shutter_display"],
                norm["iso"],
                norm["exposure_bias_ev"],
                norm["metering_mode"],
                norm["flash_fired"],
                norm["white_balance_mode"],
                norm["date_time_original_raw"],
                norm["offset_time_original"],
                norm["subsec_time"],
                norm["date_source"],
                norm["gps_lat"],
                norm["gps_lon"],
                norm["gps_alt_m"],
                norm["gps_img_direction"],
                norm["gps_accuracy_m"],
                norm["title"],
                norm["caption"],
                norm["creator"],
                norm["copyright"],
                norm["keywords_json"],
                norm["icc_profile_name"],
                norm["software"],
                norm["video_codec"],
                norm["audio_codec"],
                norm["fps"],
                norm["apple_content_id"],
                raw_exif_json,
                extractor_version,
            ),
        )

        wconn.execute(
            """
            UPDATE assets
            SET width                  = COALESCE(?, width),
                height                 = COALESCE(?, height),
                orientation            = ?,
                aspect_ratio           = COALESCE(?, aspect_ratio),
                duration_ms            = COALESCE(?, duration_ms),
                captured_at_utc        = ?,
                captured_tz_offset_min = ?,
                captured_year          = ?,
                captured_month         = ?,
                captured_day           = ?,
                date_precision         = ?,
                date_origin            = ?,
                date_conflict_year     = ?,
                has_gps                = ?,
                rating                 = CASE WHEN rating = 0 AND ? IS NOT NULL THEN ? ELSE rating END,
                flag                   = CASE WHEN flag = 'none' AND ? IS NOT NULL THEN ? ELSE flag END,
                updated_at             = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (
                norm["width"],
                norm["height"],
                norm["orientation"],
                norm["aspect_ratio"],
                norm["duration_ms"],
                norm["captured_at_utc"],
                norm["captured_tz_offset_min"],
                norm["captured_year"],
                norm["captured_month"],
                norm["captured_day"],
                norm["date_precision"],
                norm["date_origin"],
                norm["date_conflict_year"],
                norm["has_gps"],
                norm["xmp_rating"],
                norm["xmp_rating"],
                norm["xmp_flag"],
                norm["xmp_flag"],
                asset_id,
            ),
        )

        if sidecar_xmp and sidecar_paths:
            parsed_json = json.dumps(sidecar_xmp, default=str, separators=(",", ":"))
            wconn.execute(
                """
                UPDATE asset_external_sidecars
                SET parsed_meta_json = ?
                WHERE asset_id = ?
                  AND sidecar_type IN ('xmp_adobe', 'xmp_darktable')
                """,
                (parsed_json, asset_id),
            )

        if norm["gps_lat"] is not None and norm["gps_lon"] is not None:
            upsert_asset_gps_rtree(wconn, asset_id, norm["gps_lat"], norm["gps_lon"])
        else:
            delete_asset_gps_rtree(wconn, asset_id)
            if norm["xmp_country"] or norm["xmp_state"] or norm["xmp_city"]:
                existing_loc = wconn.execute(
                    "SELECT 1 FROM asset_locations WHERE asset_id = ?",
                    (asset_id,),
                ).fetchone()
                if existing_loc is None:
                    loc_parts = [
                        p
                        for p in (norm["xmp_country"], norm["xmp_state"], norm["xmp_city"])
                        if p
                    ]
                    display_path = " > ".join(loc_parts)
                    if display_path:
                        wconn.execute(
                            """
                            INSERT INTO asset_locations (
                                asset_id, country_name, admin1_name, city_name,
                                display_path, source, confidence, is_user_locked
                            )
                            VALUES (?, ?, ?, ?, ?, 'user_override', 1.0, 0)
                            """,
                            (
                                asset_id,
                                norm["xmp_country"],
                                norm["xmp_state"],
                                norm["xmp_city"],
                                display_path,
                            ),
                        )

        if norm["apple_content_id"]:
            detect_pairs_for_library(wconn, int(row["library_id"]))

        doc_changed = sync_asset_search_doc(wconn, asset_id)

        if enqueue_downstream:
            prio = newest_first_priority(norm["captured_at_utc"])
            if doc_changed:
                enqueue_job(
                    wconn,
                    lane="ingest_fast",
                    job_type="text_embed",
                    dedupe_key=f"text_embed:{asset_id}",
                    priority=80,
                    asset_id=asset_id,
                )

            if norm["has_gps"] == 1:
                enqueue_job(
                    wconn,
                    lane="ingest_fast",
                    job_type="geonames_resolve",
                    dedupe_key=f"geonames_resolve:{asset_id}",
                    priority=max(1, prio - 10),
                    asset_id=asset_id,
                )

            enqueue_job(
                wconn,
                lane="thumbs",
                job_type="thumb_gen",
                dedupe_key=f"thumb_gen:{asset_id}:eager",
                priority=prio,
                asset_id=asset_id,
                payload={"tiers": ["micro_320", "grid_640"]},
            )

            # Re-read media_type/primary_asset_id in case Live Photo pairing just stacked it
            latest = wconn.execute(
                "SELECT media_type, primary_asset_id FROM assets WHERE id = ?",
                (asset_id,),
            ).fetchone()
            already_has_vlm = (
                wconn.execute(
                    "SELECT 1 FROM vlm_annotations WHERE asset_id = ? AND is_active = 1 LIMIT 1",
                    (asset_id,),
                ).fetchone()
                is not None
            )
            skip_dup_vlm = (
                wconn.execute(
                    """
                    SELECT 1
                    FROM asset_pairs ap
                    JOIN vlm_annotations v
                      ON v.asset_id = ap.primary_asset_id AND v.is_active = 1
                    WHERE ap.secondary_asset_id = ?
                      AND ap.pair_type = 'exact_duplicate'
                      AND ap.status = 'active'
                    LIMIT 1
                    """,
                    (asset_id,),
                ).fetchone()
                is not None
            )
            if (
                latest is not None
                and str(latest["media_type"]) == "photo"
                and latest["primary_asset_id"] is None
                and not already_has_vlm
                and not skip_dup_vlm
            ):
                enqueue_job(
                    wconn,
                    lane="vlm_local",
                    job_type="vlm_tag",
                    dedupe_key=f"vlm_tag:{asset_id}:v1",
                    priority=prio,
                    asset_id=asset_id,
                    payload={"prompt_version": "v1"},
                )

    return norm


extract_metadata_for_asset = extract_metadata
