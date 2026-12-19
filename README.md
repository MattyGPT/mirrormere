<p align="center">
  <img src="share/mirrormere.svg" width="96" height="96" alt="Mirrormere logo" />
</p>

<h1 align="center">Mirrormere</h1>

<p align="center">
  <strong>Local-first, privacy-respecting, AI-assisted photo library manager &amp; darkroom</strong><br/>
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

> **Strict Non-Destructive Guarantee:** Your photo folders are opened strictly read-only (`O_RDONLY`). Mirrormere **never** modifies, renames, deletes, or writes sidecars into your original photo directories by default. All catalog databases, multi-tier WebP proxies, cached AI masks, shadow XMP sidecars, and generative variants live cleanly in OS-native application directories (`platformdirs`).

---

## Visual Tour

### 1. Virtualized 6K Timeline & Instant Curation
Browse 130,000+ photos at 60fps with keyset pagination (`<1 ms` deep cursor p95), instant pick/star curation, Year/Month date scrubbing, **Darkroom Briefing** (`g h`), **Ask Mirrormere** (`a`), and live Omarchy theme sync.

![Mirrormere Timeline Grid](docs/screenshots/01-timeline-grid.png)

### 2. Non-Destructive Darkroom Editor, Film Looks, Local AI Masks & Personal Taste
Develop frames non-destructively in Loupe view (`e`) with procedural & `.cube` 3D **Film Looks**, on-demand **Selective Masks (Local AI)** (`0 MiB VRAM`), **My Darkroom Style** (`Apply My Style` learned locally from your saved edits with per-slider locks), tone controls, and Lightroom/Darktable/DxO `.xmp` export.

![Mirrormere Loupe Editor with Film Looks, Local AI Selective Masks, and Apply My Style](docs/screenshots/02-loupe-editor.png)

### 3. 100% Offline World Map & GeoNames Clustering
Explore your geotagged library on a zero-network dark vector world map (`g m`) powered by SQLite R-Tree clustering (`rtree_asset_gps`), thumbnail cluster pins, and `Shift+Drag` lasso selection to filter or save any region as a Smart Collection.

![Mirrormere 100% Offline World Map with Photo Clusters](docs/screenshots/03-world-map.png)

### 4. Print-Ready Photo Book Builder & Print Lab Presets
Compose coffee-table books (`g b`) with a Narrative Arc outline, 6 physical mm spread templates, live **Color Harmony Palette** extraction, real-time `<240 DPI` print warnings, and one-click **Print Lab Presets** (*Blurb*, *Saal Digital*, *WhiteWall*, *Artifact Uprising*) for print-ready PDF and 300-DPI spread JPEG export.

![Mirrormere Photo Book Builder with 2-Photo Spread, Color Harmony Palette, and Blurb Print Lab Preset](docs/screenshots/04-photobook-builder.png)

---

## Architecture

Mirrormere uses a **shell-agnostic split-process architecture** with zero external database or queue daemons: a lightweight FastAPI server keeps 60fps 6K browsing instantaneous while an isolated Python background worker handles media decoding, offline geocoding, 0-VRAM CPU ONNX vision/face/OCR/whisper pipelines, and local `llama-server` VLM tagging over a single SQLite WAL catalog.

```mermaid
flowchart LR
    subgraph Clients["Clients (Desktop Native + Tailscale Mobile PWA)"]
        UI["React 19 + TypeScript SPA<br/>Virtualized 6K Grid · Vim Router · Offline Map · Live Theme"]
        PWA["Mobile Companion PWA<br/>Tailscale Bearer Auth · Touch Loupe"]
    end

    subgraph API["Process 1: FastAPI Server (127.0.0.1:8742 / --bind-tailscale)"]
        REST["REST + CSRF/Host/Bearer Guard<br/>Immutable WebP · Range Video · Masks · LUTs"]
        SSE["SSE Hub + Omarchy<br/>colors.toml Watcher"]
    end

    subgraph Storage["Local Storage (Zero Daemons)"]
        CAT[("catalog.db<br/>SQLite WAL · FTS5 · R-Tree GPS<br/>sqlite-vec (Text/Image/Video/Face)<br/>9-Lane Job Queue")]
        GEO[("geonames.db<br/>Read-Only R-Tree<br/>+ Landmarks")]
        CACHE["CACHE_DIR/<br/>proxies (320·640·2560·1024)<br/>masks · sprites · face_crops"]
    end

    subgraph Worker["Process 2: Background Worker"]
        ING["scandir + Watchdog + Syncthing Inbox<br/>exiftool -stay_open · pyvips · ffmpeg"]
        AI["CPU ONNX & NumPy (0 MiB VRAM)<br/>CLIP ViT-B/32 · bge-small · InsightFace + Blink<br/>Pets Re-ID · RapidOCR · faster-whisper · Masks · Taste"]
        VLM["Local VLM Client<br/>Circuit Breaker + JSON Schema"]
    end

    ORIG[("Your Photo Folders<br/>STRICTLY READ-ONLY")]
    LLAMA["Local llama-server<br/>:1234 (GPU VRAM)"]
    CLOUD["Opt-In Gemini / Nano Banana 3<br/>(5-Layer Guardrail · Off by Default)"]

    UI <-->|"HTTP/1.1 + SSE"| REST
    PWA <-->|"Tailscale + Bearer"| REST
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
| **Blazing 130k+ Timeline & Briefing** | `@tanstack/react-virtual` responsive grid backed by O(log N) SQLite row-value keyset pagination (`<1 ms` deep cursor p95 on 130k rows), right-edge Year/Month date scrubber, 6K@2x `loupe_2560` previews, and the local **Darkroom Briefing** (`g h`) surfacing burst keepers, archival rescues, *On This Day* memories, and triage counts. |
| **Media, Live Photos & Video Intelligence** | Native `libvips` SIMD (`pyvips`) decoding for JPEG, HEIC, PNG, WebP, TIFF, and RAW (`.arw`, `.dng`, `.cr3`, `.nef`) with `lcms2` sRGB color management, Apple Live Photo & RAW+JPEG stacking, `ffmpeg` hover-scrub sprite sheets, scene-change keyframe 512-d visual search, and opt-in local CPU `faster-whisper` spoken transcript FTS5 search with timestamp jump-to-play. |
| **Hybrid Visual + Text Search, OCR & Ask** | `<25 ms` offline Reciprocal Rank Fusion (RRF) combining `FTS5` BM25 keywords, `sqlite-vec` 384-d text embeddings (`BAAI/bge-small-en-v1.5`), 512-d image-native CLIP embeddings (`Qdrant/clip-ViT-B-32`) with *Find Similar* and zero-shot aesthetic/clutter scoring, local CPU RapidOCR (`PP-OCRv4`) text extraction, structured facet chips, and the 3-tier **Ask Mirrormere** (`a`) conversational assistant. |
| **People, Blink Culling & Pets Re-ID** | Strictly non-LLM CPU ONNX face detection & 512-d ArcFace embeddings (**0 MiB VRAM**), Eye Aspect Ratio (EAR) blink detection & Laplacian eye-sharpness burst culling, Loupe face overlays (`f`) + **Faces Close-Up** comparison strip (`z`), multi-prototype aging-resilient matching, permanent *"Not This Person"* negative constraints, `Ctrl+Z` undo, and isolated **Pets Re-ID** (`entity_type='pet'`). |
| **Offline World Map, GeoNames & Trips** | Interactive **100% Offline World Map** (`g m`) backed by `rtree_asset_gps` grid-binned thumbnail clusters, `Shift+Drag` lasso selection + Save Area as Smart Collection, offline GeoNames R-tree reverse geocoding (`--enrich-landmarks`), strict provenance (`user_override > exif_gps > vlm_inferred`), and automatic offline Trip detection with route polylines. |
| **Darkroom Editor, Film Looks, Masks & Taste** | Non-destructive Loupe editor (`e`) with built-in procedural & custom Adobe `.cube` 3D **Film Looks**, on-demand local CPU **Selective Masks** (Subject, Background, Sky, Depth Foreground/Background) with ruby overlay, `<5 ms` pure NumPy **Personal Taste** (`Apply My Style`) with per-slider locks, Lightroom/Darktable/DxO XMP export (`export_bundle` default), plus opt-in likeness-preserving Nano Banana 3 cleanup & multi-frame **Best Take** synthesis with Before/After split compare (`\`). |
| **Photo Books & Print Lab Presets** | Print-ready Photo Book Builder (`g b`) with Narrative Arc composer, 6 physical mm templates, live Color Harmony palette strips, `<240 DPI` print resolution alerts, Print Lab preflight presets (**Blurb**, **Saal Digital**, **WhiteWall**, **Artifact Uprising**), ReportLab PDF & 300-DPI spread JPEG export, and pseudonymized opt-in Gemini curation (`Person_A`). |
| **Tailscale Companion, Inbox & Static Galleries** | Zero-cloud remote browsing via `mirrormere serve --bind-tailscale` (auto-detected Tailscale IPv4 + keyring bearer token + mobile-responsive PWA), Syncthing drop-in inbox folder support with configurable settle delay, and self-contained **Static Web Galleries** (`mirrormere export-gallery`) with optional client-side PBKDF2-SHA256 + AES-256-GCM password encryption. |
| **Resilience & Omarchy Native Feel** | Live `watchdog` theme sync from `~/.local/state/omarchy/current/theme/colors.toml` over SSE (Tokyo Night dark fallback off-Omarchy), `Super+Space` `.desktop` launcher (`omarchy-launch-webapp`), 6-tab atomic SQLite **Settings Screen** (`,`), online `VACUUM INTO` + `zstd` backups, integrity verification, dead-letter queue retry/cancel, and battery auto-pause governance. |

---

## Hybrid AI & Privacy Model

Mirrormere is engineered to coexist cleanly with an 8 GiB VRAM local `llama-server` (`--models-max 1 --parallel 1`) — every local vision, face, pet, OCR, speech, masking, and taste-prediction pipeline runs strictly on CPU (`0 MiB VRAM`), and strict 5-layer guardrails block any silent cloud traffic.

| Workload | Execution Target | VRAM Usage | Network / Privacy Policy |
| :--- | :--- | :---: | :--- |
| **Metadata, EXIF, GeoNames, R-Tree Map & Proxies** | Local CPU (`exiftool`, `libvips`, `ffmpeg`, SQLite R-Tree) | `0 MiB` | **100% Offline** |
| **Visual Embeddings, Aesthetics & Clutter** | Local CPU ONNX (`Qdrant/clip-ViT-B-32`, 512-d via `fastembed`) | `0 MiB` | **100% Offline** (zero-shot search, *Find Similar*, clutter triage) |
| **Semantic Text Embeddings** | Local CPU ONNX (`BAAI/bge-small-en-v1.5`, 384-d via `fastembed`) | `0 MiB` | **100% Offline** (never evicts `llama-server`) |
| **Faces, Blink / Eye-Sharpness Culling & Pets Re-ID** | Local CPU ONNX (`InsightFace SCRFD + ArcFace 512-d`, EAR blink/eye metrics & isolated Pet Re-ID) | `0 MiB` | **100% Offline** (strictly non-LLM) |
| **Document & Screenshot OCR** | Local CPU ONNX (`RapidOCR PP-OCRv4`, `det/cls/rec` CPU-pinned) | `0 MiB` | **100% Offline** (synced directly into `FTS5`) |
| **Video Keyframes & Speech Transcription** | Local CPU (`ffmpeg` scene keyframes + CLIP + opt-in `faster-whisper` `large-v3-turbo`) | `0 MiB` | **100% Offline** (timestamped transcript search) |
| **Selective Masks & Personal Taste Predictor** | Local CPU (OpenCV / optional CPU ONNX BiRefNet & Depth Anything V2 + `<5 ms` pure NumPy style transfer) | `0 MiB` | **100% Offline** (learns exclusively from your local edits) |
| **Local Scene / Quality Tagging** | Local `llama-server` (`prefer_loaded_vision`, `allow_model_swap=false`, strict GBNF JSON schema) | Managed by `llama-server` | **100% Local Loopback** (polite `/slots` yield + circuit breaker, zero retry burn when offline) |
| **Frontier Critique, Likeness Cleanup, Best Take, Book Curation & Cloud Ask** | Opt-in Gemini (`gemini-4-neon`, `gemini-4-carbon`, `gemini-3.8-flash`) & Nano Banana 3 (`gemini-nano-banana-3`) | `0 MiB` | **5-Layer Guardrail:** Global Offline Mode toggle, write-only OS keyring, pre-flight USD/token confirmation modal, immutable DB `ai_approvals` + SQLite `CHECK`, EXIF-stripped proxies only, append-only `ai_usage_ledger` |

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
| **Navigation** | `g t` / `g f` / `g c` / `g r` / `g m` / `g b` / `g o` / `g d` | Switch to **Timeline** / **People** / **Collections** / **Trips** / **Photo Map** / **Photo Books** / **On This Day** / **Duplicates** |
| **Panels & Global** | `g h` · `g p` · `,` or `Ctrl+,` · `?` | Open **Darkroom Briefing** · Toggle **Background Tasks** · Open **Settings** · Toggle **Shortcut Help** |
| **Search & Ask** | `/` or `Ctrl+K` · `a` | Open **Hybrid Search & Filters** · Open **Ask Mirrormere** conversational assistant |
| **Grid** | `h` / `j` / `k` / `l` (or arrows) · `gg` / `G` | Move tile focus · Jump to newest / oldest photo |
| **Grid / Loupe** | `Enter` / `Esc` | Open Loupe / close Loupe, drawer, or modal |
| **Curation** | `1`–`5`, `0` · `p` / `x` / `u` | Set / clear star rating · Pick / Reject / Unflag |
| **Loupe** | `i` · `e` · `\` · `f` · `z` · `Space` · `[` / `]` · `b` | Toggle **Inspector** · **Edit Photo** panel · **Before/After** compare · **Face Boxes** · **Faces Close-Up** strip · Play Video/Live · Step Burst · Pick Best Shot |
| **People** | `Ctrl+Z` | Undo last grouped face/merge/split action |

---

## Headless CLI Reference

Every operational workflow is scriptable and agent-friendly without requiring a display:

```bash
mirrormere open                              # Start API + Worker and launch native app window
mirrormere serve --host 127.0.0.1 --port 8742 # Run FastAPI server directly (loopback default)
mirrormere serve --bind-tailscale            # Auto-detect Tailscale IPv4 + enable bearer auth for mobile PWA
mirrormere token [--rotate] [--json]         # Display or rotate the Tailscale companion bearer token
mirrormere worker                            # Run isolated background ingestion/AI worker
mirrormere scan /path/to/photos --sync       # Register read-only library and reconcile
mirrormere status --json                     # Machine-readable catalog & pipeline telemetry
mirrormere search "golden hour" --json       # Headless hybrid/keyword/semantic/people search
mirrormere people --json                     # Machine-readable named people, pets & unnamed clusters
mirrormere export-xmp <ids...> [--mode export_bundle|sidecar_tree] [--json]  # Export XMP sidecars non-destructively
mirrormere export-book <book_id> [--format pdf|spread_jpegs] [--output <path>] [--json]  # Export print-ready PDF or 300-DPI spread JPEGs
mirrormere export-gallery <collection_id> [--password <pw>] [--output <dir>] [--json]    # Export self-contained static web gallery (optional AES-256-GCM)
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
| **M3: Deterministic People & Faces** | Lean CPU ONNX InsightFace (`SCRFD` + `ArcFace 512-d`, `0 MiB VRAM`), multi-prototype aging-resilient matching, Chinese Whispers clustering, HITL merge/split/reject/undo | **Complete** |
| **M4: Dual-Track Edits & Cloud Frontier** | Parametric Loupe editor + Lightroom/Darktable/DxO XMP export (`export_bundle` default) + 5-layer opt-in Gemini (`gemini-4-neon`) & Nano Banana 3 (`gemini-nano-banana-3`) split-slider variants & multi-frame **Best Take** synthesis | **Complete** |
| **M5: Photo Book Builder & Hardening** | Narrative arc spread composer, `<240 DPI` print checks, print-ready PDF & 300-DPI spread JPEG export, pseudonymized Gemini book curation, online `VACUUM INTO` + `zstd` backups, catalog integrity verification, dead-letter queue & battery governance, non-secret settings JSON export/import, CI & systemd/Electron packaging | **Complete** |
| **v2 Sprint 2A: Visual Search, Culling, Map & OCR** | 512-d CPU CLIP visual embeddings (`Qdrant/clip-ViT-B-32`, *Find Similar*, zero-shot aesthetic/clutter scoring), EAR blink detection + eye-sharpness culling + Loupe **Faces Close-Up** strip (`z`), **100% Offline World Map** (`g m`, `rtree_asset_gps` clustering & lasso Smart Collections) + Trip route maps, local CPU RapidOCR (`PP-OCRv4`) FTS5 search | **Complete** |
| **v2 Sprint 2B: Video Intel, Film Looks, Masks & Ask** | Video scene-change keyframes, hover-scrub sprite sheets & local CPU `faster-whisper` spoken transcripts, procedural & `.cube` 3D **Film Looks**, Print Lab presets (*Blurb*, *Saal Digital*, *WhiteWall*, *Artifact Uprising*), on-demand local CPU **Selective Masks** (Subject/Sky/Depth), and 3-tier **Ask Mirrormere** (`a`) conversational assistant | **Complete** |
| **v2 Sprint 2C: Personal Taste, Pets, Tailscale PWA & Galleries** | Likeness-preserving Nano Banana 3 cleanup with face-reference provenance, `<5 ms` pure NumPy **Personal Taste** (`Apply My Style`) + per-slider locks & **Darkroom Briefing** (`g h`), isolated CPU **Pets Re-ID**, **Tailscale Mobile Companion PWA** (`serve --bind-tailscale` + `token`), Syncthing drop-in inbox, and encrypted **Static Web Galleries** (`export-gallery`) | **Complete** |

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
