<p align="center">
  <img src="share/mirrormere.svg" width="96" height="96" alt="Mirrormere logo" />
</p>

<h1 align="center">Mirrormere v5</h1>

<p align="center">
  <strong>Local-first, privacy-respecting photo library, 120fps WebGL2 linear darkroom, Print Studio &amp; native Android companion</strong><br/>
  Built for <strong>Omarchy Linux</strong> (Hyprland / Wayland, 6K HiDPI, keyboard-centric), portable across Linux, macOS, and Windows, and accessible anywhere via optional <strong>Hybrid Edge Remote Access</strong>, <strong>Strict-CSP Share Galleries</strong>, <strong>Local MCP</strong>, and <strong>Native Android</strong>.
</p>

<p align="center">
  <a href="https://mirrormere.app/about"><strong>&#10024; Explore the Mirrormere Homepage &amp; Feature Tour &rarr; mirrormere.app/about</strong></a>
</p>

<p align="center">
  <a href="https://mirrormere.app/about"><img alt="Homepage mirrormere.app/about" src="https://img.shields.io/badge/Homepage-mirrormere.app%2Fabout-7aa2f7?style=flat-square&logoColor=1a1b26&labelColor=24283b" /></a>
  <img alt="WebGL2 32-bit Linear Darkroom" src="https://img.shields.io/badge/Darkroom-120fps_WebGL2_%2B_RAW_Denoise-bb9af7?style=flat-square&labelColor=24283b" />
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-7aa2f7?style=flat-square&logo=python&logoColor=1a1b26&labelColor=24283b" />
  <img alt="React 19 + TypeScript" src="https://img.shields.io/badge/React_19-TypeScript-7dcfff?style=flat-square&logo=react&logoColor=1a1b26&labelColor=24283b" />
  <img alt="Android Kotlin + Compose" src="https://img.shields.io/badge/Android-Compose_%2B_Room_%2B_Paging_3-a6e3a1?style=flat-square&logo=android&logoColor=1a1b26&labelColor=24283b" />
  <img alt="SQLite WAL + USearch HNSW" src="https://img.shields.io/badge/SQLite_WAL-FTS5_%2B_USearch_HNSW-9ece6a?style=flat-square&logo=sqlite&logoColor=1a1b26&labelColor=24283b" />
  <img alt="Local stdio MCP" src="https://img.shields.io/badge/MCP-Local_stdio_Server-e0af68?style=flat-square&labelColor=24283b" />
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-c0caf5?style=flat-square&labelColor=24283b" />
</p>

---

> **Local-First &amp; Non-Destructive by Default:** Your main photo folders are opened read-only (`O_RDONLY`) during indexing and browsing. All catalog databases, multi-tier WebP proxies, cached AI masks, shadow XMP sidecars, denoised linear buffers, virtual copies, and generative variants live cleanly in OS-native application directories (`platformdirs`). Original files are only touched when you explicitly invoke an action that modifies them (e.g., filing Phone Inbox uploads, atomically moving photos between folders with 1-click Undo, writing GPS/capture-date EXIF or `.xmp` sidecars, approving Replace Original, or sending a discard to desktop Trash). Even with optional Hybrid Edge remote access enabled, your full-resolution originals **never leave your home machine**.

---

## What's New in Mirrormere v5

- **120fps WebGL2 32-Bit Linear Darkroom & DeepPRIME-Class RAW AI Denoise:** Scene-referred linear-light GPU pipeline with Bradford Chromatic Adaptation white balance, parametric Tone Curve, 8-channel HSL, 3-Way Color Grading, live Histogram & Vectorscope (`J` Clipping Zebras), `Alt`-drag Sharpening Mask preview, Click-to-Mask point selection, Spot Heal & Clone Stamp, Reference-Photo OKLab Look Transfer, Virtual Copies, Copy/Paste/Sync settings, pre-demosaic Bayer ONNX (`RawNIND UtNet2` / `RawForge TreeNet`) + built-in **Anscombe BM3D** RAW AI denoising (`0–100%` luminance-only Amount), and **16-bit Linear DNG** export.
- **SD Card Shoot Importer, Eye-Locked Burst Culler & En-Masse Batch Develop:** Auto-detect mounted `DCIM` camera cards with pre-copy duplicate skipping, RAW+JPEG pairing, flexible date templates, automatic **House Style / Preset** application, **Auto-Horizon Straighten**, and **ISO-gated RAW AI Denoise** — paired with an **Eye-Locked 1:1 Focus-Peaking Burst Culler** (`Z` / `F`) and floating **Batch Develop Bar** across Timeline, Folders, and Collections.
- **Smart Inbox, Semantic Folder Search & Atomic Drag-and-Drop Moves:** Toggle **Immediate Trash** vs. staged trash review in Phone Inbox, open the searchable Folder Picker on **Stage for Filing** with **1-click Unstage**, filter nested shoots naturally with semantic multi-token Folder Search (`"evie's birthday"` → `"Evie's 11th birthday"`), jump directly via **Instant Matching Folders** in `/` Search, and move photos via **Move to Folder…** or **drag-and-drop** onto tree folders with **1-click Undo**.
- **Print Studio: Photo Books, Printable 12-Month Calendars & Prompt-Driven AI Curator:** Compose physical-scale millimeter Photo Books and **Printable 12-Month Wall & Desk Photo Calendars** (with US Federal & Liturgical holidays plus **auto-age family Birthdays & Anniversaries**), guided by a prompt-driven Local & Cloud **AI Print Curator** that provides **"Why this shot?"** rationales and 1-click **Runner-Up swaps**.
- **Public Share Galleries with Guest Proofing Loop & Strict CSP:** Vite-bundled static share/home/offline templates drop `script-src 'unsafe-inline'` for strict `script-src 'self'` CSP, while **Guest Proofing Pick Goals** and per-photo **Guest Notes** flow straight back into Print Studio with **1-click Create Book / Calendar from Guest Picks**.
- **Camera-to-Phone GPX Bridge & Multi-Stop Story Trips:** Sync phone GPX tracks onto mirrorless/DSLR shoots with clock-offset calibration, explore regions with a Map **Mercator Lasso & Filmstrip**, and browse automatic **Multi-Stop Story Trips**.
- **Local AI Model Manager & Zero-Port Local stdio MCP Server (`mirrormere mcp`):** Install and verify optional local ONNX models with strict **SHA-256 verification** (`mirrormere models list/install/verify`), and connect Claude Desktop, Cursor, or Antigravity safely over local stdio JSON-RPC 2.0 (read-only by default, `--allow-edits` opt-in).
- **Android Companion Overhaul & Hardened Security:** Jetpack Navigation Compose + ViewModels, **Room + Paging 3 offline cache**, **resumable chunked multi-GB uploads**, Motion Photos, debounced tile maps, plus hardened Loopback auto-admin vs. remote WebAuthn Passkeys/TOTP/Bearer tokens, read-only OCI Standby failover, and a comprehensive in-app **Help & Reference** view.

---

## Visual Tour

### 1. Virtualized 6K Timeline, Batch Develop & Instant Curation
Browse 130,000+ photos at 60fps with O(log N) keyset pagination (`<1 ms` deep cursor p95), `V` Justified/Square layout toggle, `J` Badge Density control, rubber-band drag marquee & `Ctrl+A` selection with the floating **Batch Develop Bar**, **SD Card Shoot Importer**, **Eye-Locked 1:1 Focus-Peaking Burst Culler**, **Semantic Folder Tree** with drag-and-drop moves, **Darkroom Briefing** (`g h`), **Ask Mirrormere** (`a`), and live Omarchy theme sync.

![Mirrormere Timeline Grid](docs/screenshots/01-timeline-grid.png)

### 2. Editorial Public Share Galleries & Guest Proofing Loop (Strict CSP · OCI Edge)
Publish zero-crop justified & **Editorial Magazine Stream** public albums (`/s/{slug-or-token}`) served with external Vite-built bundles under strict `script-src 'self'` CSP, scrolling Ken Burns hero cover reels, 3 live-switchable editorial themes (*Obsidian*, *Editorial Paper*, *Cinema*), **Guest Proofing Pick Goals & Guest Notes** (with 1-click **Create Book / Calendar from Guest Picks**), Range-streamed faststart MP4 video, OpenGraph `1200×630` link cards, 1-click **Download All / Download My Favorites (`.zip`)**, and instant `410` revocation.

![Mirrormere Public Share Gallery with Scrolling Hero Reel and Justified Grid](docs/screenshots/05-share-gallery.png)

### 3. 0ms Fullscreen Lightbox, In-Page Share Sheet & Scannable QR Codes
Tap any photo for a pre-decoded fullscreen lightbox with ambient color glow, filmstrip navigation, EXIF drawer, and an **In-Page Share Sheet** offering `#photo=ID` deep links, instant scannable SVG QR codes, native device share, SMS, WhatsApp, and Email — zero login or app required for guests.

![Mirrormere Share Gallery Lightbox and In-Page Share Sheet with QR Code](docs/screenshots/06-share-sheet-lightbox.png)

### 4. 120fps WebGL2 32-Bit Linear Darkroom & DeepPRIME-Class RAW AI Denoise
Develop RAW & JPEG non-destructively in Loupe (`e`) at 120fps on WebGL2 with Bradford WB, Tone Curve, 8-channel HSL, 3-Way Color Grading, 32³ **OKLab Film Looks**, `.cube` 3D LUTs & **Reference-Photo OKLab Look Transfer**, live **Histogram & Vectorscope** (`J` Clipping Zebras), `Alt`-drag Sharpening Mask, **Click-to-Mask** point selection, **Spot Heal / Clone Stamp**, **Virtual Copies**, **DeepPRIME-class Bayer ONNX / Anscombe BM3D RAW AI Denoise** (`0–100%` luminance Amount + **16-bit Linear DNG** export), and opt-in **4K Nano Banana 3** cleanup with Before/After split (`\`).

![Mirrormere Loupe Editor with WebGL2 Linear Darkroom, OKLab Film Looks and Live Histogram](docs/screenshots/02-loupe-editor.png)

### 5. Sub-2ms Hybrid AI Search, Structured Operators & Instant Matching Folders
Press `/` or `Ctrl+K` to search across your entire catalog with float16 BLAS + Reciprocal Rank Fusion uniting SQLite FTS5 keywords, 384-d `bge-small` text vectors, 512-d CLIP visual embeddings, `RapidOCR` text, and `faster-whisper` video transcripts — complete with structured operators (`person:`, `camera:`, `lens:`, `rating:4+`, `iso:`, `year:`), **Instant Matching Folders**, quality gates, and 1-click **Smart Collections**.

![Mirrormere Hybrid AI Search Command Bar](docs/screenshots/07-hybrid-search.png)

### 6. Interactive Photo Map, GPX Bridge & Multi-Stop Story Trips
Explore geotagged memories on 5 key-free locally cached **Dark / Streets / Satellite / Terrain / Offline** maps (`g m`) with SQLite R-Tree clustering, **Mercator Lasso & Synchronized Filmstrip**, **Camera-to-Phone GPX Bridge** track matching, automatic **Multi-Stop Story Trips**, **Needs GPS** triage with CLIP visual clues & Saved Places, and batched background **ExifTool** EXIF/XMP writing.

![Mirrormere Photo Map with Photo Clusters](docs/screenshots/03-world-map.png)

### 7. Print Studio: Photo Books, Printable 12-Month Calendars & AI Curator
Compose coffee-table Photo Books and **Printable 12-Month Wall & Desk Calendars** (`g b`) with a prompt-driven **Local & Cloud AI Print Curator** (`"Why this shot?"` rationales & 1-click **Runner-Up swaps**), physical mm spreads with bleed/trim guides, drag-and-drop filmstrip, live Color Harmony palettes, `<240 DPI` alerts, **US Federal / Liturgical holidays & auto-age family Birthdays/Anniversaries**, and **Print Lab Presets** (*Blurb*, *Saal Digital*, *WhiteWall*, *Artifact Uprising*) for 300-DPI PDF & spread JPEG export.

![Mirrormere Print Studio Photo Book Builder with Spread Composer and Blurb Print Lab Preset](docs/screenshots/04-photobook-builder.png)

### 8. Native Offline-Capable Android Companion & Responsive Mobile PWA
Access your private library, editorial shared albums, and instant QR share sheets seamlessly from any phone — via our signed **Kotlin + Jetpack Navigation Compose** Android app featuring **Room + Paging 3 offline caching**, **resumable chunked multi-GB uploads**, Motion Photos & Media3 ExoPlayer video, debounced maps, and Passkey-protected mobile web UI.

![Mirrormere Mobile Library, Editorial Share Gallery, and Share Sheet](docs/screenshots/08-mobile-companion.png)

---

## Architecture

Mirrormere uses a **shell-agnostic split-process architecture** with zero external database or queue daemons. A bounded SQLite WAL read pool, float16 BLAS vector cache, USearch HNSW face index, and cross-process SSE journal keep 6K browsing and 120fps WebGL2 darkroom editing instantaneous, while an isolated Python background worker handles chunked NAS scanning, rawpy/libvips/ffmpeg media decoding, SHA-256 verified ONNX pipelines, local RAW AI denoising, thermal-guarded local `llama-server` VLM tagging, and opt-in multi-provider cloud AI routing.

For anywhere access, an optional **Hybrid Edge** stack (`deploy/oci/`) routes private app traffic over **Cloudflare Tunnel + Tailscale WireGuard** straight to your home server with automatic failover to a **WebP-only read-only OCI standby replica**, while **Public Share Galleries** (`/s/*`) are served with strict-CSP Vite bundles and immutable Cloudflare CDN media caching. Local AI assistants can also query your catalog safely via **`mirrormere mcp`** over local stdio with zero listening TCP sockets.

```mermaid
flowchart LR
    subgraph Clients["Clients (Desktop · Mobile PWA · Native Android · Local MCP)"]
        UI["React 19 + TypeScript SPA<br/>120fps WebGL2 Darkroom · 6K Grid · Print Studio · Help"]
        AND["Native Android App (Kotlin + NavCompose)<br/>Room + Paging 3 Offline Cache · Chunked Uploads · ExoPlayer"]
        PWA["Mobile Responsive PWA<br/>Passkeys / TOTP MFA · Touch Loupe"]
        MCP["Claude Desktop / Cursor / Antigravity<br/>Local stdio JSON-RPC 2.0 (mirrormere mcp)"]
    end

    subgraph Edge["Optional Remote Hybrid Edge (Zero Public Ports)"]
        CF["Cloudflare Tunnel + Nginx Edge<br/>Strict CSP script-src 'self'"]
        STB["OCI Edge &amp; Standby Replica<br/>Read-Only Proxies · Direct /s/* Share Bundles"]
    end

    subgraph API["Process 1: FastAPI Server (127.0.0.1:8742 / --allow-remote)"]
        REST["REST + Passkeys / TOTP MFA / Bearer Tokens<br/>Bounded SQLite Pool · Chunked Uploads · Proofing · Print Studio"]
        SSE["Cross-Process SSE Journal + ExifTool Progress + Omarchy Theme"]
    end

    subgraph Storage["Local Storage (Zero Daemons)"]
        CAT[("catalog.db<br/>SQLite WAL · FTS5 · R-Tree GPS<br/>float16 BLAS · USearch HNSW · 9-Lane Queue")]
        GEO[("geonames.db<br/>Read-Only R-Tree + Landmarks")]
        CACHE["DATA_DIR &amp; CACHE_DIR/<br/>proxies · raw_denoise · SHA-256 models<br/>masks · tiles · sprites · xmp · backups"]
    end

    subgraph Worker["Process 2: Background Worker"]
        ING["Chunked NAS Scan + Watchdog + SD Importer + Inbox<br/>Batched exiftool · rawpy · pyvips · ffmpeg"]
        AI["CPU ONNX &amp; NumPy (0 MiB VRAM)<br/>CLIP · bge-small · InsightFace HNSW · Pets Re-ID<br/>Bayer RAW Denoise / Anscombe BM3D · RapidOCR · Whisper · Masks"]
        VLM["Local VLM + GPU Thermal Guard<br/>Circuit Breaker + Crash-Safe Governance"]
    end

    ORIG[("Your Photo Folders<br/>Home Disk / NAS Only (O_RDONLY)")]
    LLAMA["Local llama-server<br/>:1234 (GPU VRAM)"]
    CLOUD["Opt-In Multi-Provider Cloud AI<br/>OpenAI-Compatible + Gemini / Nano Banana 3"]

    UI <-->|"HTTP/1.1 + SSE"| REST
    AND <-->|"HTTPS + Bearer Token + Chunked Upload"| CF
    PWA <-->|"HTTPS + Passkey/MFA"| CF
    MCP <-->|"Local stdio (Zero Ports)"| CAT
    CF <-->|"Tailscale WireGuard"| REST
    CF -.->|"Automatic read-only failover when home PC sleeps"| STB
    REST <--> CAT
    REST --> CACHE
    REST -.->|"O_RDONLY Range"| ORIG
    Worker <--> CAT
    Worker --> GEO
    Worker --> CACHE
    ING -.->|"O_RDONLY / Explicit Import, File, Move or EXIF"| ORIG
    VLM <-->|"Thermal Guard"| LLAMA
    Worker -.->|"5-Layer Guardrail + Global Offline Mode"| CLOUD
```

---

## Feature Highlights

| Area | Capabilities |
| :--- | :--- |
| **120fps WebGL2 32-Bit Linear Darkroom & RAW AI Denoise** | Scene-referred 32-bit float GPU pipeline (`e`) with Bradford Chromatic Adaptation WB, parametric Tone Curve, 8-channel HSL, 3-Way Color Grading, 32³ OKLab procedural Film Looks & custom `.cube` 3D LUTs, **Reference-Photo OKLab Look Transfer**, live **Histogram & Vectorscope** (`J` Clipping Zebras), `Alt`-drag Sharpening Mask preview, **Click-to-Mask** point selection (BiRefNet / Depth Anything V2 + guided matte refinement), non-destructive **Spot Heal & Clone Stamp**, **Virtual Copies**, full Undo/Redo History (`Ctrl+Z` / `Ctrl+Shift+Z`), Copy/Paste/Sync settings, **DeepPRIME-class Bayer ONNX** (`RawNIND UtNet2` / `RawForge TreeNet`) + zero-download **Anscombe BM3D** RAW denoising (`0–100%` luminance-only Amount), **16-bit Linear DNG** & Lightroom/Darktable/DxO `.xmp` export, and opt-in **4K Nano Banana 3** cleanup with Before/After split (`\`). |
| **SD Card Shoot Importer, Eye-Locked Culler & Batch Develop** | Auto-detect mounted `DCIM` camera cards with fast pre-copy duplicate skip, RAW+JPEG pairing, flexible date/shoot path templates (`{YYYY}/{MM}/{YYYY}-{MM}-{DD}`), optional filename normalization, automatic **House Style / Preset** application, **Auto-Horizon Straighten**, and **ISO-gated RAW AI Denoise**. In grids, multi-select via `Shift+Click`, `Ctrl+A`, or rubber-band drag marquee to use the **Batch Develop Bar** across Timeline, Folders, or Collections, and inspect sharpness instantly with the **Eye-Locked 1:1 Focus-Peaking Burst Culler** (`Z` / `F`). |
| **Smart Inbox, Semantic Folder Search & Atomic Moves** | Dedicated **Phone Inbox** with event grouping, full pre-filing AI indexing, toggleable **Immediate Trash** checkbox vs. staged trash review, and **Stage for Filing** launching the searchable **Library Folder Picker** (AI suggestions, inline new folder, **1-click Unstage**). In **Folders**, locate deeply nested shoots via **Semantic & Multi-Token Folder Search** (`"evie's birthday"` → `"Evie's 11th birthday"`), jump via **Instant Matching Folders** in `/` Search, and move photos cleanly via **Move to Folder…** or **drag-and-drop** onto tree folders with **1-click Undo**. |
| **Print Studio: Photo Books, Printable Calendars & AI Curator** | Compose coffee-table **Photo Books** and **Printable 12-Month Wall & Desk Photo Calendars** (`g b`) with a prompt-driven **Local & Cloud AI Print Curator** providing **"Why this shot?"** rationales and 1-click **Runner-Up swaps**. Features physical-scale mm spreads with bleed/trim guides, drag-and-drop filmstrip, live Color Harmony palettes, `<240 DPI` warnings, **US Federal & Liturgical holidays + auto-age family Birthdays & Anniversaries**, and 300-DPI PDF / spread JPEG **Print Lab Presets** (*Blurb*, *Saal Digital*, *WhiteWall*, *Artifact Uprising*). |
| **Editorial Public Share Galleries & Guest Proofing Loop** | Publish `/s/{slug-or-token}` galleries directly to OCI Edge + Cloudflare CDN with Vite-built static bundles enforcing strict `script-src 'self'` CSP (zero inline JS/handlers). Features scrolling Ken Burns hero cover reels, 3 editorial themes (*Obsidian*, *Editorial Paper*, *Cinema*), Justified Grid & Editorial Magazine Stream toggle, 0ms pre-decoded lightbox, QR & native share sheets, Range-streamed MP4, **Guest Proofing Pick Goals & Guest Notes** → **1-click Create Book / Calendar from Guest Picks**, GPS/EXIF stripped by default, 1-click ZIP downloads, and instant `410` revocation. |
| **0-VRAM Hybrid AI Search, USearch HNSW People & GPX Trips** | `<2 ms` float16 BLAS + Reciprocal Rank Fusion across SQLite `FTS5`, `bge-small` 384-d text vectors, `CLIP` 512-d visual embeddings (*Find Similar*), `RapidOCR` image text, and `faster-whisper` video transcripts, plus structured search tokens (`person:`, `camera:`, `lens:`, `rating:4+`, `iso:`, `year:`) and **Ask Mirrormere** (`a`). **People** adds USearch HNSW clustering, EAR blink detection, **Smart Combobox** naming, **Batch Merge**, Pets Re-ID, and `Ctrl+Z` undo. **Map & Trips** offer 5 locally cached map styles, **Mercator Lasso & Filmstrip**, **Camera-to-Phone GPX Bridge**, automatic **Multi-Stop Story Trips**, and batched **ExifTool** writes. |
| **Local AI Model Manager & Zero-Port Local MCP Server** | Manage optional local ONNX models (Denoise, Masks, Pets, Vision) in Settings or CLI with strict **SHA-256 verification** (`mirrormere models list/install/verify/remove`) and Global Offline Mode enforcement. Connect Claude Desktop, Cursor, or Antigravity via **`mirrormere mcp`** over local stdio JSON-RPC 2.0 (zero listening TCP sockets, read-only by default, explicit `--allow-edits` for non-destructive catalog operations). |
| **Native Offline-Capable Android Companion (`android/`)** | Lightweight signed **Kotlin + Jetpack Navigation Compose** app (Android 9–15) with ViewModels, **Room + Paging 3 offline cache**, **resumable chunked multi-GB uploads**, Motion Photos & Media3 ExoPlayer video, debounced Web Mercator map + tap-to-pin GPS, native Ask AI & 4K Nano Banana edits, 6-tab Explore hub, Phone Inbox Folder Picker, Android Share Sheet upload, Biometric lock, and strictly opt-in WorkManager camera sync. |
| **Hardened Security, Backups & Omarchy Native Craft** | Loopback (`127.0.0.1`) auto-admin vs. hardened remote auth (WebAuthn **Passkeys**, `scrypt` + **TOTP MFA**, revocable `mmt_*` Bearer tokens), zero-port Tailscale + Cloudflare Tunnel Hybrid Edge with read-only **OCI Standby** failover, Global Offline Mode guardrail, online `VACUUM INTO` + `mirrormere backup --full` `.tar.zst` archives & safe `mirrormere restore`, WCAG-tuned live Omarchy `colors.toml` theme sync, and comprehensive in-app **Help & Reference** view. |

---

## Hybrid AI & Privacy Model

Mirrormere is engineered to coexist cleanly with an 8 GiB VRAM local `llama-server` (`--models-max 1 --parallel 1`) — every local vision, face, pet, OCR, speech, masking, and taste-prediction pipeline runs strictly on CPU (`0 MiB VRAM`), local RAW denoising & GPU VLM tagging are governed by thermal/battery/crash-safe guards, and a 5-layer guardrail plus **Global Offline Mode** blocks any silent cloud traffic.

| Workload | Execution Target | VRAM Usage | Network / Privacy Policy |
| :--- | :--- | :---: | :--- |
| **Metadata, EXIF, GeoNames, R-Tree Map & Proxies** | Local CPU (`exiftool`, `rawpy`, `libvips`, `ffmpeg`, SQLite R-Tree) | `0 MiB` | **100% Offline** (optional locally cached Esri/OSM map tile proxy) |
| **WebGL2 Linear Darkroom & RAW AI Denoise** | Local GPU (WebGL2) + Local ONNX (`RawNIND UtNet2` / `RawForge TreeNet`) or built-in **Anscombe BM3D** | `0 MiB` (CPU) / GPU shader | **100% Offline** (SHA-256 verified optional ONNX weights; never uploads RAWs) |
| **Visual & Semantic Search, Aesthetics & Clutter** | Local CPU ONNX (`Qdrant/clip-ViT-B-32` 512-d & `BAAI/bge-small-en-v1.5` 384-d) + float16 BLAS | `0 MiB` | **100% Offline** (never evicts `llama-server`) |
| **Faces (HNSW), Blink Culling & Pets Re-ID** | Local CPU ONNX (`InsightFace SCRFD + ArcFace 512-d`, USearch HNSW, EAR blink & Pet Re-ID) | `0 MiB` | **100% Offline** (strictly non-LLM) |
| **OCR, Video Keyframes & Speech Transcription** | Local CPU (`RapidOCR PP-OCRv4`, `ffmpeg` keyframes + opt-in `faster-whisper`) | `0 MiB` | **100% Offline** (synced directly into `FTS5`) |
| **Click-to-Mask & Reference Look Transfer** | Local CPU (OpenCV guided matte + optional SHA-256 ONNX BiRefNet / Depth Anything V2 + NumPy OKLab) | `0 MiB` | **100% Offline** (learns exclusively from your local edits) |
| **Local Scene / Quality Tagging** | Local `llama-server` (`prefer_loaded_vision`, strict GBNF JSON schema) | Managed by `llama-server` | **100% Local Loopback** (polite `/slots` yield, circuit breaker & **GPU Thermal Guard**) |
| **Local AI Assistants (`mirrormere mcp`)** | Local stdio JSON-RPC 2.0 subprocess | `0 MiB` | **Zero TCP Ports** — default read-only; `--allow-edits` never alters originals |
| **Opt-In Cloud AI, Print Curation & 4K Nano Banana 3** | Opt-in **OpenAI-Compatible** & **Gemini** models with **Per-Task Routing** | `0 MiB` | **5-Layer Guardrail:** Global Offline Mode, OS keyring, pre-flight USD/token approval, EXIF-stripped proxies, append-only `ai_usage_ledger` |

---

## Quickstart

### Prerequisites

- **Python 3.12** (managed automatically via [`uv`](https://docs.astral.sh/uv/))
- **Node.js 20+ & `pnpm`** (only required to build the frontend & static share bundles)
- **System media tools:** `libvips`, `exiftool`, `ffmpeg`
  - **Omarchy / Arch:** `sudo pacman -S libvips perl-image-exiftool ffmpeg`
  - **macOS (Homebrew):** `brew install vips exiftool ffmpeg`
  - **Debian / Ubuntu:** `sudo apt install libvips42 libimage-exiftool-perl ffmpeg`

### Desktop Setup & Launch

```bash
# 1. Clone and install Python 3.12 backend dependencies
git clone https://github.com/MattyGPT/mirrormere.git
cd mirrormere
uv sync --python 3.12

# 2. Build the React SPA production bundle
cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ..

# 3. Build the offline GeoNames + landmarks reference database (~100 MB, 100% offline thereafter)
uv run mirrormere build-geonames

# 4. (Optional) Inspect or install SHA-256 verified local AI models (RAW AI Denoise, Masks, Pets)
uv run mirrormere models list
uv run mirrormere models install rawnind-utnet2-bayer

# 5. (Optional on Omarchy / Linux) Install desktop launcher & icon for Super+Space
./scripts/install-omarchy.sh

# 6. Launch Mirrormere (starts API + background worker and opens native --app window)
uv run mirrormere open
```

Once open, press `,` to open **Settings → Libraries** and add your main photo folder(s) and optional Phone Inbox folder(s), or press `?` / open **Help** anytime for the interactive in-app manual.

---

## Native Android Companion (`android/`)

Mirrormere ships a first-party **Kotlin + Jetpack Navigation Compose** Android app targeting Android 9+ (API 28–35) with ViewModels, **Room + Paging 3 offline cache**, **resumable chunked multi-GB uploads**, encrypted credential storage (`EncryptedSharedPreferences`), Motion Photos & Media3 ExoPlayer video playback, debounced Web Mercator tile maps, and strictly **opt-in** (OFF by default) WorkManager background camera-roll sync.

```bash
# Build & run unit tests (requires JDK 17 and Android SDK 35)
cd android
./gradlew testDebugUnitTest assembleDebug --no-daemon

# Signed minified R8 release APK using an untracked local keystore.properties
./gradlew testDebugUnitTest assembleRelease --no-daemon
```

> Release signing expects a gitignored `android/keystore.properties` (`storeFile`, `storePassword`, `keyAlias`, `keyPassword`) pointing to a keystore outside the repo. GitHub Actions automatically verifies unit tests and builds a debug APK on every push touching `android/` (`.github/workflows/android-build.yml`).

---

## Remote Access & Hybrid Edge (`deploy/oci/`)

Access your home catalog securely from your phone, laptop, or tablet anywhere without uploading your original photo library to the cloud:

1. **Enable Remote Auth on your home server:** Launch with `mirrormere serve --host 0.0.0.0 --allow-remote --public-hosts your-domain.example` and configure an account with **Passkeys (WebAuthn)** or **Password + TOTP MFA** in **Settings → Remote & Edge Sync**. Generate per-device **Bearer Tokens (`mmt_*`)** for the native Android app.
2. **Deploy the Hybrid Edge Stack (`deploy/oci/`):** Copy `deploy/oci/.env.example` to `.env` on an inexpensive VPS (e.g., Oracle Cloud Always Free ARM) joined to your Tailscale tailnet and run `deploy/oci/deploy.sh`.
   - **Zero public ports:** Traffic enters via Cloudflare Tunnel → Nginx Edge → Tailscale WireGuard directly to your home PC.
   - **Automatic Read-Only Standby Failover:** Periodically sync only a safe online `catalog.db` snapshot + lightweight WebP proxies (`deploy/oci/sync-standby.sh`) so browsing, search, map, and sharing keep working seamlessly in read-only mode even when your home PC is asleep — while your full-resolution originals stay 100% at home.
   - **Strict-CSP Public Share Galleries (`/s/*`) & Product Homepage (`/about`):** Creating a Share Link pre-renders tiered WebP (`640w` / `1280w` / `2560w`), `1200×630` OpenGraph cover, faststart MP4 videos, and download JPEGs into an immutable bundle alongside Vite-built `/s/static/*` scripts and CSS (`script-src 'self'`, zero inline JS). Guest Proofing picks and notes route straight back to your homelab; revoking a link immediately purges OCI media and returns `410 Gone`.

---

## Local MCP Server (`mirrormere mcp`)

Connect **Claude Desktop**, **Cursor**, or **Antigravity** directly to your local catalog with zero listening TCP ports:

```json
{
  "mcpServers": {
    "mirrormere": {
      "command": "uv",
      "args": ["run", "mirrormere", "mcp"]
    }
  }
}
```

- **Read-only by default:** Exposes `catalog_status`, `search_photos`, `get_photo_info`, `get_photo_preview` (EXIF-stripped WebP), `list_collections`, `list_models`, and `detect_horizon`.
- **Opt-in non-destructive edits (`--allow-edits`):** Enables `create_collection`, `apply_edit_recipe`, `apply_preset_batch`, and `queue_ai_denoise` — never touching original files on disk.

---

## Vim Keyboard Shortcuts

Bare-key shortcuts pause automatically while typing in inputs or inside dialogs. Press `?` anytime for the compact overlay or open **Help & Reference** for the live-searchable guide.

| Scope | Key | Action |
| :--- | :--- | :--- |
| **Grid Navigation** | `h` / `j` / `k` / `l` (or Arrows) · `g g` / `G` | Move focus · Jump to newest / oldest loaded photo |
| **Grid Layout & Select** | `V` · `J` · `-` / `+` · `Ctrl+A` · `Shift+Click` / Drag | Toggle Justified/Square · Cycle Badge Density · Tile density · Select all · Range / Rubber-band drag marquee |
| **Culling & Triage** | `1`–`5`, `0` · `P` / `X` / `U` · `Del` · `[` `]` / `B` | Set / clear stars · Pick / Reject / Unflag · Trash · Step burst / Pick Best Shot |
| **Loupe & Darkroom** | `E` · `I` · `Z` · `F` · `\` · `J` · `Space` | Toggle Develop · Info/EXIF · 1:1 Native & Eye-Locked Burst Zoom (`z` Faces Strip) · Focus Peaking / Face Boxes · Hold Original · Clipping Zebras · Play Video/Live |
| **Darkroom Precision** | `Ctrl+Z` / `Ctrl+Shift+Z` · `Alt+Drag` · `Dbl-Click` | History Undo / Redo · Preview Sharpening Mask · Reset slider |
| **Search & Global** | `/` or `Ctrl+K` · `A` · `,` or `Ctrl+,` · `?` · `Esc` | Hybrid Search (+ Instant Folders) · Ask AI · Settings · Shortcuts Overlay · Close |
| **View Chords (`g`+key)** | `g t` `g l` `g i` `g f` `g c` `g m` `g r` `g b` `g o` `g d` `g s` `g h` `g p` | Timeline · Folders · Inbox · People · Collections · Map · Trips · Print Studio · On This Day · Clean Up · Shared Links · Darkroom Briefing · Background Tasks |

---

## Headless CLI Reference

Every operational workflow is scriptable and agent-friendly without requiring a display:

```bash
# Launch, Server & Worker
mirrormere open                                                              # Start API + Worker and launch native app window
mirrormere serve --host 127.0.0.1 --port 8742                                # Run FastAPI server directly (loopback default)
mirrormere serve --bind-tailscale                                            # Auto-detect Tailscale IPv4 + enable bearer auth
mirrormere serve --host 0.0.0.0 --allow-remote --public-hosts example.app    # Hardened remote auth (Passkeys/MFA/Tokens)
mirrormere token [--rotate] [--json]                                         # Display or rotate companion bearer token
mirrormere worker                                                            # Run isolated background ingestion/AI worker

# Libraries, SD Card Import, RAW AI Denoise & Local AI Models
mirrormere scan /path/to/photos --sync                                       # Register library and reconcile
mirrormere import-card /media/SD/DCIM --library-id 1 \
  --house-style --auto-horizon --ai-denoise [--dry-run] [--json]             # Import SD card with dedupe, presets, leveling & denoise
mirrormere denoise <asset_id|path> [--model auto] [--strength 70] [--queue]  # Run or enqueue local RAW AI Denoise
mirrormere models list [--category denoise|masks|pets|vision] [--json]       # List optional local AI models & SHA-256 status
mirrormere models install <model_id> [--offline] [--json]                    # Download, SHA-256 verify & install local ONNX model
mirrormere models verify [--json]                                            # Re-verify SHA-256 integrity of installed models
mirrormere models remove <model_id> [--json]                                 # Remove an installed model from DATA_DIR/models/

# Search, People, Exports & Local MCP
mirrormere status --json                                                     # Machine-readable catalog & pipeline telemetry
mirrormere search "golden hour" --json                                       # Headless hybrid/keyword/semantic/people search
mirrormere people --json                                                     # Machine-readable named people, pets & clusters
mirrormere export-xmp <ids...> [--mode export_bundle|sidecar_tree] [--json]  # Export XMP sidecars non-destructively
mirrormere export-book <book_id> [--format pdf|spread_jpegs] [--output PATH] # Export print-ready 300-DPI PDF or spread JPEGs
mirrormere export-gallery <collection_id> [--password PW] [--output DIR]     # Export static web gallery (optional AES-256-GCM)
mirrormere mcp [--allow-edits]                                               # Run local stdio JSON-RPC 2.0 MCP server

# Backup, Restore, Verification & Operations
mirrormere backup [--full] [--output DIR] [--json]                           # Online VACUUM INTO .db.zst or --full .tar.zst archive
mirrormere restore <backup.db.zst|backup.tar.zst> [--force] [--json]         # Safely restore catalog & full archive with lock/integrity check
mirrormere verify [--json]                                                   # SQLite integrity_check, proxy/variant & dead-letter audit
mirrormere spend [--json]                                                    # Monthly cloud AI spend vs budget & append-only ledger
mirrormere pause [lane] / resume [lane]                                      # Pause or resume background worker lanes
mirrormere offline on|off                                                    # Toggle Global Offline guardrail
mirrormere build-geonames                                                    # Build/update offline GeoNames + landmarks DB
mirrormere install-desktop                                                   # Install .desktop entry & SVG icon
```

---

## Roadmap

| Milestone | Scope | Status |
| :--- | :--- | :---: |
| **M1–M5: Local-First Core, Search, People, Darkroom & Photo Books** | Immutable ingestion, EXIF + offline GeoNames, multi-tier `pyvips`/`ffmpeg` proxies, 60fps 6K virtualized grid, live Omarchy theme, `<25 ms` RRF hybrid search, 0-VRAM CPU InsightFace people clustering, non-destructive Loupe editor + XMP export, Photo Book Builder + Print Lab PDF/JPEG export, backups & integrity verification | **Complete** |
| **v2: Visual Search, Video Intel, Film Looks, Masks & Personal Taste** | 512-d CPU CLIP (*Find Similar*, clutter/aesthetics), EAR blink/eye-sharpness culling, RapidOCR FTS5, video keyframes + hover sprites + `faster-whisper` transcripts, `.cube` 3D Film Looks, local CPU Selective Masks, `<5 ms` NumPy Personal Taste (`Apply My Style`), Pets Re-ID, **Ask Mirrormere**, Darkroom Briefing, encrypted Static Web Galleries | **Complete** |
| **v3: Phone Inbox, AI GPS Studio, Multi-Provider AI & Hybrid Edge** | Folder Tree Browser, superimposed star badges, Phone Inbox + Smart AI Filing + visual Library Folder Picker, Multi-Channel Sharing Suite, Compare Selected & Pick Best Shot review modal, AI GPS Tagging Studio + locally cached Esri/OSM maps + Loupe Mini-Map + Saved Places + Capture Date Editor + batched ExifTool writes, dual-provider Cloud AI routing + GPU Thermal Guard, Passkey/TOTP MFA/Bearer auth + OCI Hybrid Edge with read-only standby failover | **Complete** |
| **v4: Native Android Companion (`android/`)** | Signed Kotlin + Jetpack Compose app: Month/Year Timeline + fast Year scrubber + multi-select bulk actions, Media3 ExoPlayer video, interactive tile map + tap-to-pin GPS, swipe-to-dismiss Loupe + Save to Gallery + Capture Date editing, native Ask AI + in-app 4K Nano Banana edits, 6-tab Explore hub, Phone Inbox + Folder Picker, Share Sheet upload, Biometric lock, and strictly opt-in background camera sync | **Complete** |
| **v5: Studio Overhaul — WebGL2 Linear Darkroom, RAW AI Denoise, Print Studio & Calendars, SD Importer, Smart Folders, Local MCP & Android Offline Arch** | 120fps WebGL2 32-bit linear darkroom (Bradford WB, Tone Curve, 8-ch HSL, 3-Way Grading, Histogram/Vectorscope, `Alt`-drag Sharpening Mask, Click-to-Mask, Spot Heal/Clone, Reference-Photo OKLab Look Transfer, Virtual Copies), DeepPRIME-class Bayer ONNX / Anscombe BM3D RAW AI Denoise & 16-bit Linear DNG export, SD Card Shoot Importer & Batch Develop Bar, Eye-Locked 1:1 Focus-Peaking Burst Culler, Smart Inbox (Immediate Trash + Folder Picker staging) & Semantic Folder Search / Atomic Drag-and-Drop Moves, Print Studio (Printable 12-Month Calendars + US/Liturgical/Auto-Age Family Holidays + Prompt-Driven AI Curator with `"Why this shot?"` & Runner-Ups), Guest Proofing Loop → 1-Click Book/Calendar, Strict-CSP Vite Share/Home Bundles, Camera-to-Phone GPX Bridge & Story Trips, SHA-256 Local Model Manager, Local stdio MCP Server (`mirrormere mcp`), USearch HNSW + float16 BLAS + bounded SQLite pool, Android NavCompose + Room + Paging 3 offline cache + resumable chunked multi-GB uploads, and in-app Help & Reference | **Complete** |

---

## Packaging & Deployment

- **Linux (`systemd` user services):** Ready-to-use user unit templates live in [`share/systemd/`](share/systemd/) ([`mirrormere-api.service`](share/systemd/mirrormere-api.service) and [`mirrormere-worker.service`](share/systemd/mirrormere-worker.service)) using portable `%h` and `%t` specifiers.
- **Remote Hybrid Edge (`deploy/oci/`):** Ready-to-deploy Docker Compose + Nginx + Cloudflare Tunnel + Read-Only Standby Replica + sync scripts in [`deploy/oci/`](deploy/oci/).
- **Cross-Platform Desktop Shell (Linux / macOS / Windows):** See [`docs/cross-platform-electron.md`](docs/cross-platform-electron.md) for the thin Electron wrapper blueprint (`AppImage`, `.dmg`, `.exe`) packaging the identical local FastAPI + Worker engine and React SPA.

---

## Development & Testing

```bash
# Backend unit, integration & E2E tests + Ruff lint
uv run pytest -v
uv run ruff check backend/ tests/ scripts/

# Frontend typecheck, Vitest unit suite, SPA build & strict-CSP share template bundles
cd frontend
pnpm typecheck && pnpm test && pnpm build
npx tsc --noEmit -p share-templates/tsconfig.json && npx vite build --config vite.share.config.ts

# Native Android unit tests & APK build
cd ../android && ./gradlew testDebugUnitTest assembleDebug --no-daemon
```

---

## Acknowledgements

Mirrormere builds on the shoulders of generous open-source photography and engineering projects:

- **[LVLY](https://github.com/christianreber/LVLY)** ([lvly.christianreber.com](https://lvly.christianreber.com)) by **[Christian Reber](https://github.com/christianreber)** (`MIT`) — inspiration for the 32³ OKLab procedural film LUT engine with skin-tone protection and gamut projection, closed-loop local Auto Enhance, highlight-rolloff exposure & endpoint-anchored contrast, archival scan date parsing & batch date shifting, unified Clean Up triage, and Loupe/comparison ergonomics.
- **[Rawmakase](https://github.com/pch/rawmakase)** (`pch/rawmakase`, `MIT`) & **[RawNIND](https://github.com/trougnouf/nind-denoise)** (`UtNet2`, `CC-BY-4.0`) — inspiration and research foundations for the linear RAW darkroom pipeline, pre-demosaic Bayer AI denoising, highlight feathering, and live scopes.
- **[LightCraft](https://github.com/storytold/lightcraft)** (`storytold/lightcraft`, `MIT/Apache-2.0`) — inspiration for guided-filter log-luma tone mapping, Anscombe BM3D fallback denoising, and SHA-256 verified local model manifests.
- **[Compositor](https://github.com/robbietilton/Compositor)** (`robbietilton/Compositor`, `MIT`) — inspiration for spot healing, guided matte refinement, and safe local stdio MCP workflows.
- **Core Open-Source Ecosystem:** FastAPI, React, Vite, WebGL2, LibRaw (`rawpy`), libvips (`pyvips`), ExifTool, FFmpeg, SQLite / `sqlite-vec`, USearch, ONNX Runtime, OpenCV, ReportLab, Leaflet, TanStack, Jetpack Compose / Room / Paging 3 / Media3, and **Omarchy Linux**.

---

## License

Copyright &copy; 2026–2027 **Matt Garland** ([mgarland@gmail.com](mailto:mgarland@gmail.com)).

Released under the **MIT License** — see [LICENSE](LICENSE). Offline GeoNames reference data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
