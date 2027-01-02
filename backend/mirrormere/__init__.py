"""Mirrormere — local-first, AI-assisted photo library manager."""

import os
import sys

# Ensure standalone uv Python on macOS finds Homebrew libvips/glib dylibs via cffi/ctypes.
if sys.platform == "darwin":
    _brew_lib_dirs = [d for d in ("/opt/homebrew/lib", "/usr/local/lib") if os.path.isdir(d)]
    if _brew_lib_dirs:
        _existing = [p for p in os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "").split(":") if p]
        for _d in _brew_lib_dirs:
            if _d not in _existing:
                _existing.append(_d)
        os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(_existing)

APP_NAME = "Mirrormere"
__version__ = "0.1.0"

__all__ = ["APP_NAME", "__version__"]
