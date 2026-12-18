"""Omarchy live theme parser (colors.toml + Hyprland rounding) and watchdog watcher."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from mirrormere.models import ThemeResponse, ThemeTokens

DEFAULT_OMARCHY_THEME_DIR = Path.home() / ".local" / "state" / "omarchy" / "current" / "theme"
DEFAULT_HYPR_LOOKNFEEL = Path.home() / ".config" / "hypr" / "looknfeel.conf"

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")
_ROUNDING_RE = re.compile(r"^\s*rounding\s*=\s*(\d+)", re.MULTILINE)

TOKYO_NIGHT_TOKENS = ThemeTokens(
    bg="#1a1b26",
    bg_elevated="#24283b",
    fg="#c0caf5",
    fg_muted="#7882b0",
    accent="#7aa2f7",
    border="#2f3549",
    danger="#f7768e",
    warning="#e0af68",
    success="#9ece6a",
    radius_px=6,
)


def _valid_hex(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if _HEX_COLOR_RE.match(cleaned):
        return cleaned
    return None


def _pick_color(data: dict[str, Any], keys: tuple[str, ...], fallback: str) -> str:
    for key in keys:
        found = _valid_hex(data.get(key))
        if found is not None:
            return found
    return fallback


def _shift_hex_brightness(hex_color: str, delta: int) -> str:
    """Shift a #RRGGBB color slightly brighter/darker for elevated surfaces."""
    if len(hex_color) < 7 or not hex_color.startswith("#"):
        return TOKYO_NIGHT_TOKENS.bg_elevated
    r = max(0, min(255, int(hex_color[1:3], 16) + delta))
    g = max(0, min(255, int(hex_color[3:5], 16) + delta))
    b = max(0, min(255, int(hex_color[5:7], 16) + delta))
    return f"#{r:02x}{g:02x}{b:02x}"


def read_hyprland_rounding(
    *,
    theme_dir: Path | None = None,
    looknfeel_path: Path | None = None,
    allow_hyprctl: bool = True,
) -> int:
    """Read Hyprland decoration rounding in px if available, defaulting to 6."""
    candidates: list[Path] = []
    if theme_dir is not None:
        candidates.append(theme_dir / "hyprland.conf")
    candidates.append(looknfeel_path if looknfeel_path is not None else DEFAULT_HYPR_LOOKNFEEL)

    for conf in candidates:
        if conf.is_file():
            try:
                text = conf.read_text(encoding="utf-8", errors="ignore")
                match = _ROUNDING_RE.search(text)
                if match:
                    return max(0, min(24, int(match.group(1))))
            except OSError:
                pass

    if allow_hyprctl and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        hyprctl = shutil.which("hyprctl")
        if hyprctl:
            try:
                proc = subprocess.run(
                    [hyprctl, "-j", "getoption", "decoration:rounding"],
                    capture_output=True,
                    text=True,
                    timeout=0.5,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parsed = json.loads(proc.stdout)
                    if isinstance(parsed, dict) and isinstance(parsed.get("int"), int):
                        return max(0, min(24, int(parsed["int"])))
            except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
                pass

    return 6


def parse_omarchy_colors_toml(
    colors_path: Path,
    *,
    radius_px: int = 6,
) -> ThemeResponse:
    """Parse an Omarchy colors.toml file into ThemeResponse, supporting both named and ANSI keys."""
    if not colors_path.is_file():
        return ThemeResponse(
            source="fallback_tokyo_night",
            tokens=TOKYO_NIGHT_TOKENS.model_copy(update={"radius_px": radius_px}),
        )

    try:
        with colors_path.open("rb") as fh:
            raw = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return ThemeResponse(
            source="fallback_tokyo_night",
            tokens=TOKYO_NIGHT_TOKENS.model_copy(update={"radius_px": radius_px}),
        )

    if not isinstance(raw, dict):
        return ThemeResponse(
            source="fallback_tokyo_night",
            tokens=TOKYO_NIGHT_TOKENS.model_copy(update={"radius_px": radius_px}),
        )

    # Flatten nested [colors] tables if a theme uses sub-tables
    flat: dict[str, Any] = dict(raw)
    for section in ("colors", "palette", "primary", "normal", "bright"):
        sub = raw.get(section)
        if isinstance(sub, dict):
            for k, v in sub.items():
                flat.setdefault(k, v)

    bg = _pick_color(flat, ("background", "bg", "color0"), TOKYO_NIGHT_TOKENS.bg)
    bg_elevated = _pick_color(
        flat,
        ("lighter_background", "selection_background", "surface", "color0"),
        "",
    )
    if not bg_elevated or bg_elevated.lower() == bg.lower():
        mode = str(flat.get("mode", "dark")).lower()
        bg_elevated = _shift_hex_brightness(bg, -12 if mode == "light" else 14)

    fg = _pick_color(flat, ("foreground", "fg", "color7"), TOKYO_NIGHT_TOKENS.fg)
    fg_muted = _pick_color(
        flat,
        ("muted", "dark_foreground", "color8", "bright_black"),
        TOKYO_NIGHT_TOKENS.fg_muted,
    )
    accent = _pick_color(
        flat,
        ("accent", "blue", "color4", "splash_accent"),
        TOKYO_NIGHT_TOKENS.accent,
    )
    border = _pick_color(
        flat,
        ("selection", "border", "color8", "lighter_background"),
        TOKYO_NIGHT_TOKENS.border,
    )
    danger = _pick_color(flat, ("red", "color1", "bright_red"), TOKYO_NIGHT_TOKENS.danger)
    warning = _pick_color(
        flat,
        ("yellow", "orange", "color3", "bright_yellow"),
        TOKYO_NIGHT_TOKENS.warning,
    )
    success = _pick_color(flat, ("green", "color2", "bright_green"), TOKYO_NIGHT_TOKENS.success)

    return ThemeResponse(
        source="omarchy",
        tokens=ThemeTokens(
            bg=bg,
            bg_elevated=bg_elevated,
            fg=fg,
            fg_muted=fg_muted,
            accent=accent,
            border=border,
            danger=danger,
            warning=warning,
            success=success,
            radius_px=radius_px,
        ),
    )


def load_theme(
    theme_dir: Path | None = None,
    *,
    allow_hyprctl: bool = True,
) -> ThemeResponse:
    """Load current Omarchy theme from theme_dir/colors.toml with crisp Tokyo Night dark fallback."""
    resolved_dir = theme_dir if theme_dir is not None else DEFAULT_OMARCHY_THEME_DIR
    radius = read_hyprland_rounding(theme_dir=resolved_dir, allow_hyprctl=allow_hyprctl)
    return parse_omarchy_colors_toml(resolved_dir / "colors.toml", radius_px=radius)


class _ThemeChangeHandler(FileSystemEventHandler):
    def __init__(
        self,
        theme_dir: Path,
        on_change: Callable[[ThemeResponse], None],
        *,
        allow_hyprctl: bool = True,
    ) -> None:
        super().__init__()
        self._theme_dir = theme_dir
        self._on_change = on_change
        self._allow_hyprctl = allow_hyprctl
        self._lock = threading.Lock()
        self._last_payload: str | None = None

    def _maybe_notify(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        names = {Path(str(event.src_path)).name}
        dest = getattr(event, "dest_path", None)
        if dest:
            names.add(Path(str(dest)).name)
        if not (names & {"colors.toml", "theme.generation", "hyprland.conf"}):
            return

        theme = load_theme(self._theme_dir, allow_hyprctl=self._allow_hyprctl)
        serialized = theme.model_dump_json()
        with self._lock:
            if serialized == self._last_payload:
                return
            self._last_payload = serialized
        self._on_change(theme)

    def on_modified(self, event: FileSystemEvent) -> None:
        self._maybe_notify(event)

    def on_created(self, event: FileSystemEvent) -> None:
        self._maybe_notify(event)

    def on_moved(self, event: FileSystemEvent) -> None:
        self._maybe_notify(event)


class OmarchyThemeWatcher:
    """Event-driven watchdog observer on ~/.local/state/omarchy/current/theme/ (gracefully disabled off-Omarchy)."""

    def __init__(
        self,
        on_change: Callable[[ThemeResponse], None],
        *,
        theme_dir: Path | None = None,
        allow_hyprctl: bool = True,
    ) -> None:
        self.theme_dir = theme_dir if theme_dir is not None else DEFAULT_OMARCHY_THEME_DIR
        self._on_change = on_change
        self._allow_hyprctl = allow_hyprctl
        self._observer: Observer | None = None

    @property
    def is_running(self) -> bool:
        return self._observer is not None and self._observer.is_alive()

    def start(self) -> bool:
        """Start watching theme_dir if it exists; returns False gracefully if absent."""
        if not self.theme_dir.is_dir():
            return False
        if self._observer is not None:
            return True

        handler = _ThemeChangeHandler(
            self.theme_dir,
            self._on_change,
            allow_hyprctl=self._allow_hyprctl,
        )
        observer = Observer()
        try:
            observer.schedule(handler, str(self.theme_dir), recursive=False)
            if self.theme_dir.parent.is_dir() and self.theme_dir.parent != self.theme_dir:
                observer.schedule(handler, str(self.theme_dir.parent), recursive=False)
            observer.daemon = True
            observer.start()
        except OSError:
            return False

        self._observer = observer
        return True

    def stop(self) -> None:
        """Stop the watchdog observer cleanly."""
        if self._observer is None:
            return
        try:
            self._observer.stop()
            self._observer.join(timeout=2.0)
        finally:
            self._observer = None
