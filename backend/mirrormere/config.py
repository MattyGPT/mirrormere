"""Cross-platform path resolution, minimal bootstrap config, and hardware auto-profiler."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w
from platformdirs import user_cache_dir, user_config_dir, user_data_dir

from mirrormere.resources import get_migrations_dir as _resolve_migrations_dir

APP_SLUG = "mirrormere"
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8742


@dataclass(frozen=True, slots=True)
class BootstrapConfig:
    """Minimal 4-key pre-database bootstrap settings loaded from CONFIG_DIR/bootstrap.toml."""

    data_dir: Path
    cache_dir: Path
    bind_host: str = DEFAULT_BIND_HOST
    port: int = DEFAULT_PORT
    config_dir: Path = field(default_factory=lambda: Path(user_config_dir(APP_SLUG)))
    env_overrides: frozenset[str] = field(default_factory=frozenset)

    @property
    def bootstrap_path(self) -> Path:
        return self.config_dir / "bootstrap.toml"

    @property
    def catalog_db_path(self) -> Path:
        return self.data_dir / "catalog.db"

    @property
    def geonames_db_path(self) -> Path:
        return self.data_dir / "reference" / "geonames.db"

    @property
    def variants_dir(self) -> Path:
        return self.data_dir / "variants"

    @property
    def sidecars_dir(self) -> Path:
        return self.data_dir / "sidecars"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def shares_dir(self) -> Path:
        env_dir = os.environ.get("MIRRORMERE_SHARES_DIR", "").strip()
        if env_dir:
            return Path(env_dir).expanduser()
        return self.data_dir / "shares"

    @property
    def proxies_dir(self) -> Path:
        return self.cache_dir / "proxies"

    @property
    def face_crops_dir(self) -> Path:
        return self.cache_dir / "face_crops"

    @property
    def secrets_fallback_path(self) -> Path:
        return self.data_dir / "secrets.json"

    def ensure_directories(self) -> None:
        """Create required application data/cache/config directories if absent."""
        for d in (
            self.config_dir,
            self.data_dir,
            self.data_dir / "reference",
            self.variants_dir,
            self.sidecars_dir,
            self.backups_dir,
            self.cache_dir,
            self.proxies_dir,
            self.face_crops_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True, slots=True)
class HardwareProfile:
    """Detected local hardware profile and recommended concurrency / cache caps."""

    cpu_cores: int
    ram_gib: float
    gpu_name: str | None
    vram_mib: int | None
    disk_free_gib: float
    recommended_lanes: dict[str, int]
    recommended_proxy_cache_gib: int


def get_default_paths() -> tuple[Path, Path, Path]:
    """Return OS-native (data_dir, cache_dir, config_dir) via platformdirs."""
    return (
        Path(user_data_dir(APP_SLUG)),
        Path(user_cache_dir(APP_SLUG)),
        Path(user_config_dir(APP_SLUG)),
    )


def get_repo_root() -> Path:
    """Resolve repository root when running from a source checkout."""
    # backend/mirrormere/config.py -> parents[2] is repo root
    return Path(__file__).resolve().parents[2]


def get_migrations_dir() -> Path:
    """Locate SQL migrations directory (env override, packaged wheel data, or dev checkout)."""
    return _resolve_migrations_dir()


def load_bootstrap_config(
    config_dir: Path | None = None,
    *,
    env: dict[str, str] | None = None,
) -> BootstrapConfig:
    """Load the 4-key bootstrap.toml with platformdirs defaults and MIRRORMERE_* env overrides."""
    environ = os.environ if env is None else env
    default_data, default_cache, default_config = get_default_paths()

    env_overrides: set[str] = set()
    if config_dir is not None:
        resolved_config_dir = Path(config_dir).expanduser()
    elif "MIRRORMERE_CONFIG_DIR" in environ and environ["MIRRORMERE_CONFIG_DIR"].strip():
        resolved_config_dir = Path(environ["MIRRORMERE_CONFIG_DIR"]).expanduser()
        env_overrides.add("config_dir")
    else:
        resolved_config_dir = default_config

    toml_data: dict[str, Any] = {}
    bootstrap_file = resolved_config_dir / "bootstrap.toml"
    if bootstrap_file.is_file():
        with bootstrap_file.open("rb") as fh:
            raw = tomllib.load(fh)
            if isinstance(raw, dict):
                toml_data = raw

    # 1. data_dir
    if "MIRRORMERE_DATA_DIR" in environ and environ["MIRRORMERE_DATA_DIR"].strip():
        data_dir = Path(environ["MIRRORMERE_DATA_DIR"]).expanduser()
        env_overrides.add("data_dir")
    elif isinstance(toml_data.get("data_dir"), str) and toml_data["data_dir"].strip():
        data_dir = Path(toml_data["data_dir"]).expanduser()
    else:
        data_dir = default_data

    # 2. cache_dir
    if "MIRRORMERE_CACHE_DIR" in environ and environ["MIRRORMERE_CACHE_DIR"].strip():
        cache_dir = Path(environ["MIRRORMERE_CACHE_DIR"]).expanduser()
        env_overrides.add("cache_dir")
    elif isinstance(toml_data.get("cache_dir"), str) and toml_data["cache_dir"].strip():
        cache_dir = Path(toml_data["cache_dir"]).expanduser()
    else:
        cache_dir = default_cache

    # 3. bind_host
    if "MIRRORMERE_BIND_HOST" in environ and environ["MIRRORMERE_BIND_HOST"].strip():
        bind_host = environ["MIRRORMERE_BIND_HOST"].strip()
        env_overrides.add("bind_host")
    elif isinstance(toml_data.get("bind_host"), str) and toml_data["bind_host"].strip():
        bind_host = toml_data["bind_host"].strip()
    else:
        bind_host = DEFAULT_BIND_HOST

    # 4. port
    if "MIRRORMERE_PORT" in environ and environ["MIRRORMERE_PORT"].strip():
        port = int(environ["MIRRORMERE_PORT"].strip())
        env_overrides.add("port")
    elif isinstance(toml_data.get("port"), int):
        port = toml_data["port"]
    else:
        port = DEFAULT_PORT

    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid Mirrormere port: {port}")

    return BootstrapConfig(
        data_dir=data_dir,
        cache_dir=cache_dir,
        bind_host=bind_host,
        port=port,
        config_dir=resolved_config_dir,
        env_overrides=frozenset(env_overrides),
    )


def save_bootstrap_config(cfg: BootstrapConfig) -> Path:
    """Atomically write the 4-key bootstrap.toml file."""
    cfg.config_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "data_dir": str(cfg.data_dir),
        "cache_dir": str(cfg.cache_dir),
        "bind_host": cfg.bind_host,
        "port": cfg.port,
    }
    encoded = tomli_w.dumps(payload).encode("utf-8")
    target = cfg.bootstrap_path
    fd, tmp_name = tempfile.mkstemp(prefix=".bootstrap.", suffix=".tmp", dir=str(cfg.config_dir))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target


def _detect_ram_gib() -> float:
    """Detect total system RAM in GiB across Linux/POSIX platforms."""
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    parts = line.split()
                    kb = int(parts[1])
                    return round(kb / (1024 * 1024), 2)
        except (OSError, ValueError, IndexError):
            pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return round((pages * page_size) / (1024**3), 2)
    except (AttributeError, OSError, ValueError):
        pass
    return 8.0


def _detect_nvidia_gpu() -> tuple[str | None, int | None]:
    """Query nvidia-smi if present; returns (gpu_name, vram_mib) or (None, None)."""
    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return None, None
    try:
        proc = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode != 0:
            return None, None
        first_line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
        if not first_line:
            return None, None
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) >= 2:
            return parts[0], int(float(parts[1]))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, None
    return None, None


def _detect_apple_silicon_gpu(ram_gib: float) -> tuple[str | None, int | None]:
    """Detect Apple Silicon integrated GPU / unified memory on macOS ARM64."""
    if sys.platform != "darwin" or platform.machine().lower() not in ("arm64", "aarch64"):
        return None, None
    chip_name = "Apple Silicon"
    sysctl = shutil.which("sysctl")
    if sysctl:
        try:
            proc = subprocess.run(
                [sysctl, "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                chip_name = proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    # macOS Metal working-set budget is roughly 75% of unified memory
    usable_vram_mib = max(2048, int(round(ram_gib * 1024 * 0.75)))
    return f"{chip_name} (Unified GPU)", usable_vram_mib


def _detect_disk_free_gib(path: Path) -> float:
    """Detect free disk space in GiB at the given path (walking up until existing)."""
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        return round(usage.free / (1024**3), 2)
    except OSError:
        return 0.0


def detect_hardware_profile(cache_dir: Path | None = None) -> HardwareProfile:
    """Inspect local CPU, RAM, optional NVIDIA GPU/VRAM, and disk space to tune defaults."""
    cpu_cores = os.cpu_count() or 4
    ram_gib = _detect_ram_gib()
    gpu_name, vram_mib = _detect_nvidia_gpu()
    if gpu_name is None:
        gpu_name, vram_mib = _detect_apple_silicon_gpu(ram_gib)
    probe_path = cache_dir if cache_dir is not None else get_default_paths()[1]
    disk_free_gib = _detect_disk_free_gib(probe_path)

    if cpu_cores >= 16 and ram_gib >= 32:
        lanes = {
            "ui_urgent": 2,
            "ingest_fast": 5,
            "thumbs": 4,
            "face_cpu": 2,
            "vlm_local": 1,
            "cloud_optin": 2,
        }
    elif cpu_cores >= 8 and ram_gib >= 16:
        lanes = {
            "ui_urgent": 2,
            "ingest_fast": 3,
            "thumbs": 3,
            "face_cpu": 1,
            "vlm_local": 1,
            "cloud_optin": 2,
        }
    else:
        lanes = {
            "ui_urgent": 1,
            "ingest_fast": 2,
            "thumbs": 2,
            "face_cpu": 1,
            "vlm_local": 1,
            "cloud_optin": 1,
        }

    if disk_free_gib >= 500:
        cache_cap_gib = 30
    elif disk_free_gib >= 100:
        cache_cap_gib = 15
    elif disk_free_gib >= 30:
        cache_cap_gib = 8
    else:
        cache_cap_gib = 4

    return HardwareProfile(
        cpu_cores=cpu_cores,
        ram_gib=ram_gib,
        gpu_name=gpu_name,
        vram_mib=vram_mib,
        disk_free_gib=disk_free_gib,
        recommended_lanes=lanes,
        recommended_proxy_cache_gib=cache_cap_gib,
    )
