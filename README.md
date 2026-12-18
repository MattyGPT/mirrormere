# Mirrormere

Local-first, AI-assisted photo library manager built for **Omarchy Linux** (Hyprland/Wayland, 6K HiDPI, keyboard-centric) and portable across Linux, macOS, and Windows.

## Architecture (Milestone 1)

- **Strict Immutability:** Original photo libraries are opened read-only. All catalog state, proxies, shadow XMP sidecars, and generative variants live under OS-native app directories (`platformdirs`).
- **Unified SQLite Catalog:** Single-file SQLite WAL database (`catalog.db`) with `FTS5` full-text search, `sqlite-vec` vector tables, and a 6-lane background job queue — zero external database or broker daemons.
- **Offline Reverse Geocoding:** Separate read-only `geonames.db` (`R*Tree` + `cos(lat)` Haversine) with `--enrich-landmarks` enabled by default (`<1 ms` offline lookups).
- **Split-Process Python 3.12 Backend:** Lightweight FastAPI/uvicorn API server + isolated background worker (`pyvips`, `exiftool -stay_open`, `ffmpeg`, local `llama-server` VLM with JSON-schema/GBNF output).
- **In-App Live Settings:** Zero manual config file editing. Runtime settings live in SQLite (`app_settings` with `settings_version` hot-reload); only 4 pre-DB bootstrap keys live in `bootstrap.toml`.
- **5-Layer Cloud Privacy Guardrails:** Global offline mode, write-only OS keyring API key storage, pre-flight cost/proxy confirmation, immutable approvals with DB-level `CHECK` constraints, and an append-only usage ledger.

## Quickstart

```bash
# 1. Install Python 3.12 backend dependencies via uv
uv sync --python 3.12

# 2. Build offline GeoNames reference database (with landmarks enabled by default)
uv run python scripts/build-geonames.py

# 3. Install Omarchy desktop launcher (optional)
./scripts/install-omarchy.sh

# 4. Run backend tests & lint
uv run pytest tests/backend/
uv run ruff check backend/ tests/ scripts/
```

## Keyboard Shortcuts (M1)

| Key | Action |
| :--- | :--- |
| `h` / `j` / `k` / `l` | Navigate photo grid / previous & next in Loupe |
| `gg` / `G` | Jump to top / bottom of timeline |
| `Enter` / `Esc` | Open Loupe / close Loupe or modal |
| `1`–`5`, `0` | Set star rating / clear rating |
| `p` / `x` / `u` | Pick / Reject / Unflag |
| `Space` | Play/pause video or Live Photo companion |
| `i` | Toggle metadata & VLM inspector in Loupe |
| `/` | Focus search & filter bar |
| `g p` | Toggle background pipeline drawer |
| `,` or `Ctrl+,` | Open Settings Screen |
| `?` | Toggle keyboard shortcut overlay |

## License

MIT — see [LICENSE](LICENSE).
