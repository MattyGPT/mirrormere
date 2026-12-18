<p align="center">
  <img src="share/mirrormere.svg" width="96" height="96" alt="Mirrormere logo" />
</p>

<h1 align="center">Mirrormere</h1>

<p align="center">
  <strong>Local-first, privacy-respecting, AI-assisted photo library manager</strong><br/>
  Built for <strong>Omarchy Linux</strong> (Hyprland / Wayland, 6K HiDPI, keyboard-centric) and portable across Linux, macOS, and Windows.
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-7aa2f7?style=flat-square&logo=python&logoColor=1a1b26&labelColor=24283b" />
  <img alt="React 19 + TypeScript" src="https://img.shields.io/badge/React_19-TypeScript-7dcfff?style=flat-square&logo=react&logoColor=1a1b26&labelColor=24283b" />
  <img alt="SQLite WAL + sqlite-vec" src="https://img.shields.io/badge/SQLite_WAL-FTS5_%2B_sqlite--vec-9ece6a?style=flat-square&logo=sqlite&logoColor=1a1b26&labelColor=24283b" />
  <img alt="Omarchy Linux" src="https://img.shields.io/badge/Omarchy-Wayland_%2B_Live_Theme-bb9af7?style=flat-square&labelColor=24283b" />
  <img alt="Local-First" src="https://img.shields.io/badge/Originals-Read--Only_Immutable-e0af68?style=flat-square&labelColor=24283b" />
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-c0caf5?style=flat-square&labelColor=24283b" />
</p>

---

> **Strict Non-Destructive Guarantee:** Your photo folders are opened strictly read-only (`O_RDONLY`). Mirrormere **never** modifies, renames, deletes, or writes sidecars into your original photo directories by default. All catalog databases, multi-tier WebP proxies, shadow XMP sidecars, and generative variants live cleanly in OS-native application directories (`platformdirs`).

---

## Architecture

Mirrormere uses a **shell-agnostic split-process architecture** with zero external database or queue daemons: a lightweight FastAPI server keeps 60fps 6K browsing instantaneous while an isolated Python background worker handles media decoding, offline geocoding, CPU semantic/face ONNX inference, and local `llama-server` VLM tagging over a single SQLite WAL catalog.

```mermaid
flowchart LR
    subgraph Desktop["Desktop Shell (Omarchy Chromium --app / Cross-OS Browser)"]
        UI["React 19 + TypeScript SPA<br/>Virtualized 6K Grid · Vim Router · Live Theme"]
    end

    subgraph API["Process 1: FastAPI Server (127.0.0.1:8742)"]
        REST["REST + CSRF/Host Guard<br/>Immutable WebP + Range Video"]
        SSE["SSE Hub + Omarchy<br/>colors.toml Watcher"]
    end

    subgraph Storage["Local Storage (Zero Daemons)"]
        CAT[("catalog.db<br/>SQLite WAL · FTS5 · sqlite-vec<br/>6-Lane Job Queue")]
        GEO[("geonames.db<br/>Read-Only R-Tree<br/>+ Landmarks")]
        CACHE["CACHE_DIR/proxies/<br/>320 · 640 · 2560 · 1024"]
    end

    subgraph Worker["Process 2: Background Worker"]
        ING["scandir + Watchdog<br/>exiftool -stay_open · pyvips · ffmpeg"]
        AI["CPU ONNX (0 MiB VRAM)<br/>bge-small · InsightFace"]
        VLM["Local VLM Client<br/>Circuit Breaker + JSON Schema"]
    end

    ORIG[("Your Photo Folders<br/>STRICTLY READ-ONLY")]
    LLAMA["Local llama-server<br/>:1234 (GPU VRAM)"]
    CLOUD["Opt-In Gemini / Nano Banana 3<br/>(5-Layer Guardrail · Off by Default)"]

    UI <-->|"HTTP/1.1 + SSE"| REST
    UI <-->|"Live CSS tokens"| SSE
    REST <--> CAT
    REST --> CACHE
    REST -.->|"O_RDONLY Range"| ORIG
    Worker <--> CAT
    Worker --> GEO
    Worker --> CACHE
    ING -.->|"O_RDONLY"| ORIG
    VLM <-->|"concurrency=1"| LLAMA
    Worker -.->|"Explicit user approval only"| CLOUD
```

---

## Feature Highlights

| Area | Capabilities |
| :--- | :--- |
| **Blazing 130k+ Timeline** | `@tanstack/react-virtual` responsive grid backed by O(log N) SQLite row-value keyset pagination (`<1 ms` deep cursor p95 on 130k rows), right-edge Year/Month date scrubber, and 6K@2x `loupe_2560` previews. |
| **Media & Live Photos** | Native `libvips` SIMD (`pyvips`) decoding for JPEG, HEIC, PNG, WebP, TIFF, and RAW (`.arw`, `.dng`, `.cr3`, `.nef`) with `lcms2` sRGB color management, `ffmpeg` video posters, HTTP `Range` video playback, and automatic Apple Live Photo (`.jpg`/`.heic` + `.mov`) & RAW+JPEG stacking. |
| **Hybrid Semantic Search** | `<25 ms` offline Reciprocal Rank Fusion (RRF) combining `FTS5` BM25 keywords, `sqlite-vec` 384-d cosine embeddings (`BAAI/bge-small-en-v1.5` CPU ONNX), and structured facet chips (camera, lens, location, people, year range, rating, quality, tags). |
| **Deterministic People & Faces** | Strictly non-LLM CPU ONNX face detection & 512-d ArcFace embeddings (**0 MiB VRAM**), aging-resilient multi-prototype matching, deterministic Chinese Whispers clustering, permanent *"Not This Person"* negative constraints, Loupe face overlays (`f`), and grouped `Ctrl+Z` undo. |
| **Offline GeoNames + Landmarks** | Sub-millisecond offline R-tree + `cos(lat)` Haversine reverse geocoding (`Country > Region > City > Neighborhood/Landmark`) with `--enrich-landmarks` enabled by default. Strict provenance: `user_override > exif_gps > vlm_inferred`. |
| **Bursts, Dedup & Organization** | Automatic continuous-burst stacking with Laplacian sharpness pre-ranking & Loupe filmstrip winner picker, non-destructive exact/near-duplicate review, Manual & AST-validated Smart Collections, offline Trip detection, and *On This Day* memories. |
| **Dual-Track Edits & XMP Interop** | Non-destructive parametric Loupe editor (`e`) with shadow XMP mirror and Lightroom/Darktable/DxO export (`export_bundle` default, `sidecar_tree`, locked opt-in `in_place`, standard `dc:`/`lr:`/`mwg-rs:`/`crs:` tags), plus on-demand Nano Banana 3 cleanup variants with Before/After split compare (`\`). |
| **Photo Books & Operational Resilience** | Print-ready Photo Book Builder (`g b`) with narrative-arc spread composer, 6 physical mm templates, real-time `<240 DPI` print checks, color-harmony strips, ReportLab PDF & 300-DPI spread JPEG export, pseudonymized opt-in Gemini curation (`Person_A`), online `VACUUM INTO` + `zstd` backups, catalog integrity verification, dead-letter queue retry/cancel, battery auto-pause governance, and non-secret settings JSON export/import. |
| **Omarchy Native Feel** | Live `watchdog` theme sync from `~/.local/state/omarchy/current/theme/colors.toml` over SSE (with Tokyo Night dark fallback off-Omarchy), `Super+Space` `.desktop` launcher (`omarchy-launch-webapp`), and 100% keyboard-driven vim modal navigation. |
| **Zero Manual Config Editing** | 6-tab in-app **Settings Screen** (`,` / `Ctrl+,`) stored atomically in SQLite (`app_settings`) with ~1s `settings_version` hot-reload to the background worker and write-only OS `keyring` secret storage. |

---

## Hybrid AI & Privacy Model

Mirrormere is engineered to coexist cleanly with an 8 GiB VRAM local `llama-server` (`--models-max 1 --parallel 1`) and enforces strict zero-silent-cloud guardrails.

| Workload | Execution Target | VRAM Usage | Network / Privacy Policy |
| :--- | :--- | :---: | :--- |
| **Metadata, EXIF, GeoNames, Proxies** | Local CPU (`exiftool`, `libvips`, `ffmpeg`, SQLite R-tree) | `0 MiB` | **100% Offline** |
| **Semantic Text Embeddings** | Local CPU ONNX (`BAAI/bge-small-en-v1.5`, 384-d via `fastembed`) | `0 MiB` | **100% Offline** (never evicts `llama-server`) |
| **Deterministic Face Clustering** | Local CPU ONNX (`InsightFace SCRFD + ArcFace 512-d`, non-LLM) | `0 MiB` | **100% Offline** |
| **Local Scene / Quality / OCR Tagging** | Local `llama-server` (`prefer_loaded_vision`, `allow_model_swap=false`, strict GBNF JSON schema) | Managed by `llama-server` | **100% Local Loopback** (polite `/slots` yield + circuit breaker, zero retry burn when offline) |
| **Frontier Critique, Cleanup & Curation** | Opt-in Gemini (`gemini-4-neon`, `gemini-4-carbon`, `gemini-3.8-flash`) & Nano Banana 3 (`gemini-nano-banana-3`) | `0 MiB` | **5-Layer Guardrail:** Global Offline Mode toggle, write-only OS keyring, pre-flight USD/token confirmation modal, immutable DB `ai_approvals` + SQLite `CHECK`, EXIF-stripped proxies only, append-only `ai_usage_ledger` |

---

## Quickstart

### Prerequisites

- **Python 3.12** (managed automatically via [`uv`](https://docs.astral.sh/uv/))
- **Node.js 20+ & `pnpm`** (only required to build the frontend bundle)
- **System media tools:** `libvips`, `exiftool`, `ffmpeg`
  - **Omarchy / Arch:** `sudo pacman -S libvips perl-image-exiftool ffmpeg`
  - **macOS (Homebrew):** `brew install vips exiftool ffmpeg`
  - **Debian / Ubuntu:** `sudo apt install libvips42 libimage-exiftool-perl ffmpeg`

### Setup & Launch

```bash
# 1. Clone and install Python 3.12 backend dependencies
git clone <your-repo-url> mirrormere
cd mirrormere
uv sync --python 3.12

# 2. Build the React SPA production bundle
cd frontend && pnpm install && pnpm build && cd ..

# 3. Build the offline GeoNames + landmarks reference database (~100 MB, 100% offline thereafter)
uv run mirrormere build-geonames

# 4. (Optional on Omarchy / Linux) Install desktop launcher & icon for Super+Space
./scripts/install-omarchy.sh

# 5. Launch Mirrormere (starts API + background worker and opens native --app window)
uv run mirrormere open
```

Once open, press `,` to open **Settings → Libraries & Storage** and add your photo folder(s) — zero manual config editing required.

---

## Vim Keyboard Shortcuts

Bare-key shortcuts are automatically disabled while typing in any input, textarea, or filter box. Press `?` anytime for the in-app overlay.

| Scope | Key | Action |
| :--- | :--- | :--- |
| **Navigation** | `g t` / `g f` / `g c` / `g r` / `g o` / `g d` / `g b` | Switch to **Timeline** / **People** / **Collections** / **Trips** / **On This Day** / **Duplicates** / **Photo Books** |
| **Navigation** | `g p` · `,` or `Ctrl+,` · `?` | Toggle **Pipeline Drawer** · Open **Settings** · Toggle **Shortcut Help** |
| **Search** | `/` or `Ctrl+K` | Open Hybrid Search & Command Bar |
| **Grid** | `h` / `j` / `k` / `l` (or arrows) | Move tile focus |
| **Grid** | `gg` / `G` | Jump to newest / oldest photo |
| **Grid / Loupe** | `Enter` / `Esc` | Open Loupe / close Loupe or modal |
| **Curation** | `1`–`5`, `0` | Set star rating / clear rating |
| **Curation** | `p` / `x` / `u` | Pick / Reject / Unflag |
| **Loupe** | `i` · `f` · `e` · `\` · `Space` · `[` / `]` · `b` | Toggle Inspector · Faces Overlay · Parametric Edit Mode · Before/After Split Compare · Play Video/Live · Step Burst · Pick Winner |
| **People** | `Ctrl+Z` | Undo last grouped face/merge/split action |

---

## Headless CLI Reference

Every operational workflow is scriptable and agent-friendly without requiring a display:

```bash
mirrormere open                              # Start API + Worker and launch native app window
mirrormere serve --host 127.0.0.1 --port 8742 # Run FastAPI server directly
mirrormere worker                            # Run isolated background ingestion/AI worker
mirrormere scan /path/to/photos --sync       # Register read-only library and reconcile
mirrormere status --json                     # Machine-readable catalog & pipeline telemetry
mirrormere search "golden hour" --json       # Headless hybrid/keyword/people search
mirrormere people --json                     # Machine-readable named people & unnamed clusters
mirrormere export-xmp <ids...> [--mode export_bundle|sidecar_tree] [--json]  # Export XMP sidecars non-destructively
mirrormere export-book <book_id> [--format pdf|spread_jpegs] [--output <path>] [--json]  # Export print-ready PDF or 300-DPI spread JPEGs
mirrormere backup [--output <dir>] [--json]  # Online SQLite VACUUM INTO + zstd catalog backup with daily/weekly retention
mirrormere verify [--json]                   # Run SQLite integrity_check, WAL/proxy/variant & dead-letter audit
mirrormere spend [--json]                    # Monthly cloud AI spend vs budget & append-only ledger
mirrormere pause [lane] / resume [lane]      # Pause or resume background lanes
mirrormere offline on|off                    # Toggle global offline guardrail
mirrormere build-geonames                    # Build/update offline GeoNames + landmarks DB
mirrormere install-desktop                   # Install .desktop entry & SVG icon
```

---

## Roadmap

| Milestone | Scope | Status |
| :--- | :--- | :---: |
| **M1: Local-First MVP** | Immutable ingestion, move/rename detection, `>25%` mass-vanish guard, EXIF + offline GeoNames/landmarks, multi-tier `pyvips`/`ffmpeg` proxies, local `llama-server` VLM + circuit breaker, 60fps 6K virtualized grid, live Omarchy theme, 6-tab Settings Screen | **Complete** |
| **M2: Hybrid Search & Organization** | CPU ONNX `bge-small-en-v1.5` semantic embeddings, `<25 ms` RRF hybrid search + facet chips, pHash/dHash dedup & burst stacking, Manual & Smart Collections (AST), offline Trip detector, *On This Day* memories | **Complete** |
| **M3: Deterministic People & Faces** | Lean CPU ONNX InsightFace (`SCRFD` + `ArcFace 512-d`, 0 MiB VRAM), multi-prototype aging-resilient matching, Chinese Whispers clustering, HITL merge/split/reject/undo | **Complete** |
| **M4: Dual-Track Edits & Cloud Frontier** | Parametric Loupe editor + Lightroom/Darktable/DxO XMP export (`export_bundle` default) + 5-layer opt-in Gemini (`gemini-4-neon`) & Nano Banana 3 (`gemini-nano-banana-3`) split-slider variants | **Complete** |
| **M5: Photo Book Builder & Hardening** | Narrative arc spread composer, `<240 DPI` print checks, print-ready PDF & 300-DPI spread JPEG export, pseudonymized Gemini book curation, online `VACUUM INTO` + `zstd` backups, catalog integrity verification, dead-letter queue & battery governance, non-secret settings JSON export/import, CI & systemd/Electron packaging | **Complete** |

---

## Packaging & Deployment

- **Linux (`systemd` user services):** Ready-to-use user unit templates live in [`share/systemd/`](share/systemd/) ([`mirrormere-api.service`](share/systemd/mirrormere-api.service) and [`mirrormere-worker.service`](share/systemd/mirrormere-worker.service)) using portable `%h` and `%t` specifiers.
- **Cross-Platform Desktop Shell (Linux / macOS / Windows):** See [`docs/cross-platform-electron.md`](docs/cross-platform-electron.md) for the thin Electron wrapper blueprint (`AppImage`, `.dmg`, `.exe`) packaging the identical local FastAPI + Worker engine and React SPA.

---

## Development & Testing

```bash
# Backend unit, integration & E2E tests + Ruff lint
uv run pytest -v
uv run ruff check backend/ tests/ scripts/

# Frontend typecheck, Vitest unit suite & production build
cd frontend && pnpm typecheck && pnpm test && pnpm build
```

## License

MIT — see [LICENSE](LICENSE). Offline GeoNames reference data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
