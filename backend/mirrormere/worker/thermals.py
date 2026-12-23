"""Cross-platform defensive thermal sensor reader (CPU, GPU, and NVMe SSD)."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_VALID_COMPUTE_MIN_C = 5.0
_VALID_COMPUTE_MAX_C = 125.0
_VALID_NVME_MIN_C = 10.0
_VALID_NVME_MAX_C = 110.0

_NVIDIA_SMI_TIMEOUT_S = 1.5
_NVIDIA_SMI_MIN_INTERVAL_S = 5.0

_NVIDIA_CACHE_LOCK = threading.Lock()
_NVIDIA_LAST_POLLED_AT: float | None = None
_NVIDIA_LAST_TEMP_C: float | None = None


@dataclass(frozen=True, slots=True)
class ThermalSnapshot:
    """Point-in-time system thermal telemetry (None when a sensor is unavailable)."""

    cpu_temp_c: float | None = None
    gpu_temp_c: float | None = None
    nvme_temp_c: float | None = None
    max_compute_temp_c: float | None = None
    captured_at: str = ""


def _read_text_stripped(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None


def _parse_millidegrees(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        milli = int(raw.strip())
    except ValueError:
        return None
    return round(milli / 1000.0, 1)


def _read_hwmon_temps(hwmon_dir: Path) -> list[tuple[str, float]]:
    """Read `(label_lower, temp_c)` tuples from a single hwmon directory."""
    readings: list[tuple[str, float]] = []
    try:
        input_files = sorted(hwmon_dir.glob("temp*_input"))
    except OSError:
        return readings

    for inp in input_files:
        temp_c = _parse_millidegrees(_read_text_stripped(inp))
        if temp_c is None:
            continue
        label_path = inp.with_name(inp.name.replace("_input", "_label"))
        label = (_read_text_stripped(label_path) or inp.stem).strip().lower()
        readings.append((label, temp_c))
    return readings


def _filter_valid(
    readings: list[tuple[str, float]],
    *,
    lo: float,
    hi: float,
) -> list[tuple[str, float]]:
    return [(lbl, val) for lbl, val in readings if lo <= val <= hi]


def _pick_cpu_temp_from_hwmon(by_name: dict[str, list[list[tuple[str, float]]]]) -> float | None:
    # 1. AMD Ryzen k10temp / zenpower: prefer Tctl or Tdie
    for driver in ("k10temp", "zenpower"):
        candidates: list[float] = []
        for dev_readings in by_name.get(driver, ()):
            valid = _filter_valid(dev_readings, lo=_VALID_COMPUTE_MIN_C, hi=_VALID_COMPUTE_MAX_C)
            if not valid:
                continue
            preferred = [val for lbl, val in valid if lbl in ("tctl", "tdie")]
            candidates.append(max(preferred) if preferred else max(val for _, val in valid))
        if candidates:
            return round(max(candidates), 1)

    # 2. Intel coretemp: prefer Package id *
    for driver in ("coretemp", "cpu_thermal", "soc_thermal"):
        candidates = []
        for dev_readings in by_name.get(driver, ()):
            valid = _filter_valid(dev_readings, lo=_VALID_COMPUTE_MIN_C, hi=_VALID_COMPUTE_MAX_C)
            if not valid:
                continue
            preferred = [val for lbl, val in valid if "package" in lbl]
            candidates.append(max(preferred) if preferred else max(val for _, val in valid))
        if candidates:
            return round(max(candidates), 1)

    return None


def _pick_cpu_temp_from_thermal_zones(thermal_zone_root: Path) -> float | None:
    if not thermal_zone_root.is_dir():
        return None
    preferred: list[float] = []
    fallback: list[float] = []
    try:
        entries = sorted(thermal_zone_root.glob("thermal_zone*"))
    except OSError:
        return None

    for tz_dir in entries:
        if not tz_dir.is_dir():
            continue
        temp_c = _parse_millidegrees(_read_text_stripped(tz_dir / "temp"))
        if temp_c is None or not (_VALID_COMPUTE_MIN_C <= temp_c <= _VALID_COMPUTE_MAX_C):
            continue
        ztype = (_read_text_stripped(tz_dir / "type") or "").lower()
        if any(skip in ztype for skip in ("iwlwifi", "wifi", "phy", "nvme", "battery", "bat")):
            continue
        if any(hint in ztype for hint in ("x86_pkg_temp", "k10temp", "cpu", "tcpu", "acpitz")):
            preferred.append(temp_c)
        else:
            fallback.append(temp_c)

    if preferred:
        return round(max(preferred), 1)
    if fallback:
        return round(max(fallback), 1)
    return None


def _pick_nvme_temp_from_hwmon(by_name: dict[str, list[list[tuple[str, float]]]]) -> float | None:
    drive_temps: list[float] = []
    for dev_readings in by_name.get("nvme", ()):
        valid = _filter_valid(dev_readings, lo=_VALID_NVME_MIN_C, hi=_VALID_NVME_MAX_C)
        if not valid:
            continue
        composite = [val for lbl, val in valid if lbl == "composite"]
        if composite:
            drive_temps.append(max(composite))
        else:
            drive_temps.append(max(val for _, val in valid))
    if not drive_temps:
        return None
    return round(max(drive_temps), 1)


def _pick_gpu_temp_from_hwmon(by_name: dict[str, list[list[tuple[str, float]]]]) -> float | None:
    gpu_temps: list[float] = []
    for driver in ("amdgpu", "nouveau"):
        for dev_readings in by_name.get(driver, ()):
            valid = _filter_valid(dev_readings, lo=_VALID_COMPUTE_MIN_C, hi=_VALID_COMPUTE_MAX_C)
            if not valid:
                continue
            preferred = [val for lbl, val in valid if lbl in ("edge", "junction", "gpu")]
            gpu_temps.append(max(preferred) if preferred else max(val for _, val in valid))
    if not gpu_temps:
        return None
    return round(max(gpu_temps), 1)


def _is_nvidia_dgpu_suspended(pci_devices_root: Path) -> bool:
    """Return True if NVIDIA display PCI devices exist and ALL are currently runtime-suspended."""
    if not pci_devices_root.is_dir():
        return False
    found_nvidia_display = False
    try:
        devices = sorted(pci_devices_root.iterdir())
    except OSError:
        return False

    for dev in devices:
        if not dev.is_dir():
            continue
        vendor = (_read_text_stripped(dev / "vendor") or "").lower()
        if vendor != "0x10de":
            continue
        dev_class = (_read_text_stripped(dev / "class") or "").lower()
        # Display controller PCI base class is 0x03 (e.g. 0x030000 VGA, 0x030200 3D controller)
        if not dev_class.startswith("0x03"):
            continue
        found_nvidia_display = True
        runtime_status = (_read_text_stripped(dev / "power" / "runtime_status") or "").lower()
        if runtime_status != "suspended":
            return False

    return found_nvidia_display


def _query_nvidia_smi_temp(
    *,
    pci_devices_root: Path,
    timeout_s: float = _NVIDIA_SMI_TIMEOUT_S,
    min_interval_s: float = _NVIDIA_SMI_MIN_INTERVAL_S,
    clock: Callable[[], float] = time.monotonic,
) -> float | None:
    """Query NVIDIA GPU temperature via nvidia-smi without waking a suspended dGPU."""
    if _is_nvidia_dgpu_suspended(pci_devices_root):
        return None

    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None

    global _NVIDIA_LAST_POLLED_AT, _NVIDIA_LAST_TEMP_C
    now = clock()
    with _NVIDIA_CACHE_LOCK:
        if (
            _NVIDIA_LAST_POLLED_AT is not None
            and (now - _NVIDIA_LAST_POLLED_AT) < min_interval_s
        ):
            return _NVIDIA_LAST_TEMP_C

    temp_c: float | None = None
    try:
        proc = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            parsed: list[float] = []
            for line in proc.stdout.splitlines():
                raw = line.strip().split(",")[0].strip()
                if not raw:
                    continue
                try:
                    val = float(raw)
                except ValueError:
                    continue
                if _VALID_COMPUTE_MIN_C <= val <= _VALID_COMPUTE_MAX_C:
                    parsed.append(val)
            if parsed:
                temp_c = round(max(parsed), 1)
    except (OSError, subprocess.SubprocessError):
        temp_c = None

    with _NVIDIA_CACHE_LOCK:
        _NVIDIA_LAST_POLLED_AT = now
        _NVIDIA_LAST_TEMP_C = temp_c
    return temp_c


def reset_nvidia_smi_cache() -> None:
    """Reset module-level nvidia-smi rate-limit cache (primarily for deterministic tests)."""
    global _NVIDIA_LAST_POLLED_AT, _NVIDIA_LAST_TEMP_C
    with _NVIDIA_CACHE_LOCK:
        _NVIDIA_LAST_POLLED_AT = None
        _NVIDIA_LAST_TEMP_C = None


def read_system_thermals(
    *,
    hwmon_root: Path | None = None,
    thermal_zone_root: Path | None = None,
    pci_devices_root: Path | None = None,
    nvidia_smi_runner: Callable[[], float | None] | None = None,
    allow_nvidia_smi: bool = True,
    now_utc: datetime | None = None,
) -> ThermalSnapshot:
    """Read CPU, GPU, and NVMe SSD temperatures defensively across platforms.

    Returns ``None`` for any sensor unavailable on this host/sandbox and never raises.
    """
    hw_root = hwmon_root if hwmon_root is not None else Path("/sys/class/hwmon")
    tz_root = thermal_zone_root if thermal_zone_root is not None else Path("/sys/class/thermal")
    pci_root = pci_devices_root if pci_devices_root is not None else Path("/sys/bus/pci/devices")
    captured_at = (
        datetime.now(UTC) if now_utc is None else now_utc.astimezone(UTC)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")

    by_name: dict[str, list[list[tuple[str, float]]]] = {}
    if hw_root.is_dir():
        try:
            hw_dirs = sorted(hw_root.glob("hwmon*"))
        except OSError:
            hw_dirs = []
        for hw_dir in hw_dirs:
            if not hw_dir.is_dir():
                continue
            drv = (_read_text_stripped(hw_dir / "name") or "").lower()
            if not drv:
                continue
            readings = _read_hwmon_temps(hw_dir)
            if readings:
                by_name.setdefault(drv, []).append(readings)

    cpu_temp_c = _pick_cpu_temp_from_hwmon(by_name)
    if cpu_temp_c is None:
        cpu_temp_c = _pick_cpu_temp_from_thermal_zones(tz_root)

    nvme_temp_c = _pick_nvme_temp_from_hwmon(by_name)

    gpu_temp_c: float | None = None
    if nvidia_smi_runner is not None:
        try:
            raw_gpu = nvidia_smi_runner()
            if raw_gpu is not None and _VALID_COMPUTE_MIN_C <= float(raw_gpu) <= _VALID_COMPUTE_MAX_C:
                gpu_temp_c = round(float(raw_gpu), 1)
        except Exception:
            gpu_temp_c = None
    elif allow_nvidia_smi:
        gpu_temp_c = _query_nvidia_smi_temp(pci_devices_root=pci_root)

    if gpu_temp_c is None:
        gpu_temp_c = _pick_gpu_temp_from_hwmon(by_name)

    compute_temps = [t for t in (cpu_temp_c, gpu_temp_c) if t is not None]
    max_compute_temp_c = round(max(compute_temps), 1) if compute_temps else None

    return ThermalSnapshot(
        cpu_temp_c=cpu_temp_c,
        gpu_temp_c=gpu_temp_c,
        nvme_temp_c=nvme_temp_c,
        max_compute_temp_c=max_compute_temp_c,
        captured_at=captured_at,
    )
