<p align="center">
  <img src="share/mirrormere.svg" width="96" height="96" alt="Mirrormere logo" />
</p>

<h1 align="center">Mirrormere</h1>

<p align="center">
  <strong>Local-first, privacy-respecting, AI-assisted photo library manager, darkroom &amp; native Android companion</strong><br/>
  Built for <strong>Omarchy Linux</strong> (Hyprland / Wayland, 6K HiDPI, keyboard-centric), portable across Linux, macOS, and Windows, and accessible anywhere via optional <strong>Hybrid Edge Remote Access</strong> + <strong>Native Android</strong>.
</p>

<p align="center">
  <a href="https://mirrormere.app/about"><strong>&#10024; Explore the Mirrormere Homepage &amp; Feature Tour &rarr; mirrormere.app/about</strong></a>
</p>

<p align="center">
  <a href="https://mirrormere.app/about"><img alt="Homepage mirrormere.app/about" src="https://img.shields.io/badge/Homepage-mirrormere.app%2Fabout-7aa2f7?style=flat-square&logoColor=1a1b26&labelColor=24283b" /></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-7aa2f7?style=flat-square&logo=python&logoColor=1a1b26&labelColor=24283b" />
  <img alt="React 19 + TypeScript" src="https://img.shields.io/badge/React_19-TypeScript-7dcfff?style=flat-square&logo=react&logoColor=1a1b26&labelColor=24283b" />
  <img alt="Android Kotlin + Compose" src="https://img.shields.io/badge/Android-Kotlin_%2B_Compose-a6e3a1?style=flat-square&logo=android&logoColor=1a1b26&labelColor=24283b" />
  <img alt="SQLite WAL + sqlite-vec" src="https://img.shields.io/badge/SQLite_WAL-FTS5_%2B_sqlite--vec-9ece6a?style=flat-square&logo=sqlite&logoColor=1a1b26&labelColor=24283b" />
  <img alt="Omarchy Linux" src="https://img.shields.io/badge/Omarchy-Wayland_%2B_Live_Theme-bb9af7?style=flat-square&labelColor=24283b" />
  <img alt="Local-First" src="https://img.shields.io/badge/Originals-Local--First_Read--Only-e0af68?style=flat-square&labelColor=24283b" />
  <img alt="MIT License" src="https://img.shields.io/badge/License-MIT-c0caf5?style=flat-square&labelColor=24283b" />
</p>

---

> **Local-First &amp; Non-Destructive by Default:** Your main photo folders are opened read-only (`O_RDONLY`) during indexing and browsing. All catalog databases, multi-tier WebP proxies, cached AI masks, shadow XMP sidecars, and generative variants live cleanly in OS-native application directories (`platformdirs`). Original files are only touched when you explicitly invoke an action that modifies them (e.g., filing Phone Inbox uploads into a main library folder, writing GPS/capture-date EXIF or `.xmp` sidecars, replacing an original with an approved AI edit, or sending a photo to desktop Trash). Even with optional Hybrid Edge remote access enabled, your full-resolution originals **never leave your home machine**.

---

## Visual Tour

### 1. Virtualized 6K Timeline, Star Badges & Instant Curation
Browse 130,000+ photos at 60fps with keyset pagination (`<1 ms` deep cursor p95), superimposed golden star-rating badges on rated shots, **Folder Tree Browser**, Year/Month date scrubbing, multi-select **Compare Selected** & **Pick Best Shot**, **Darkroom Briefing** (`g h`), **Ask Mirrormere** (`a`), and live Omarchy theme sync.

![Mirrormere Timeline Grid](docs/screenshots/01-timeline-grid.png)

### 2. Editorial Public Share Galleries (OCI Edge + Cloudflare CDN)
Publish stunning, zero-crop justified & **Editorial Magazine Stream** public albums (`/s/{slug-or-token}`) directly to OCI Edge with scrolling Ken Burns hero cover reels, 3 live-switchable editorial themes (*Obsidian*, *Editorial Paper*, *Cinema*), **Guest Favorites (`♥`)**, Range-streamed faststart MP4 video, OpenGraph `1200×630` link cards, 1-click **Download All / Download My Favorites (`.zip`)**, and instant revocation.

![Mirrormere Public Share Gallery with Scrolling Hero Reel and Justified Grid](docs/screenshots/05-share-gallery.png)

### 3. 0ms Fullscreen Lightbox, In-Page Share Sheet & Scannable QR Codes
Tap any photo for a pre-decoded fullscreen lightbox with ambient color glow, filmstrip navigation, EXIF drawer, and an **In-Page Share Sheet** offering `#photo=ID` deep links, instant scannable SVG QR codes, native device share, SMS, WhatsApp, and Email — zero login or app required for guests.

![Mirrormere Share Gallery Lightbox and In-Page Share Sheet with QR Code](docs/screenshots/06-share-sheet-lightbox.png)

### 4. Non-Destructive OKLab Darkroom, Luminance Histogram & Local AI Masks
Develop frames non-destructively in Loupe view (`e`) with 32³ **OKLab procedural Film Looks** (8 skin-protected, gamut-projected looks + `.cube` 3D LUTs), highlight-rolloff exposure & endpoint-anchored contrast, a live **64-bin Luminance Histogram**, zero-LLM closed-loop local **Auto Enhance**, on-demand **Selective Masks (Local AI)** (`0 MiB VRAM`), **My Darkroom Style**, **Loupe Mini-Map**, and opt-in **4K Nano Banana 3** cleanup with a live **Before / After** split slider (`\`).

![Mirrormere Loupe Editor with OKLab Film Looks and 64-Bin Luminance Histogram](docs/screenshots/02-loupe-editor.png)

### 5. Sub-2ms Hybrid AI Search Command Bar (`0 MiB VRAM`)
Press `/` to search across your entire catalog with Reciprocal Rank Fusion uniting SQLite FTS5 keywords, 384-d `bge-small` text vectors, and 512-d CLIP visual embeddings — complete with Country/City/Camera/Lens/Year facets, Sharpness & Exposure quality gates, auto-extracted tags, and 1-click **Smart Collections**.

![Mirrormere Hybrid AI Search Command Bar](docs/screenshots/07-hybrid-search.png)

### 6. Interactive Photo Map & AI GPS Tagging Studio
Explore your geotagged library on key-free locally proxied/cached **Dark / Streets / Satellite / Terrain / Offline** maps (`g m`) powered by SQLite R-Tree clustering (`rtree_asset_gps`), or triage untagged shots in **Needs GPS** with Phone Time-Sync, CLIP Visual Match, Cloud AI location clues, Saved Places (Home), Capture Date fixing, and batched background **ExifTool** EXIF/XMP writing.

![Mirrormere Photo Map with Photo Clusters](docs/screenshots/03-world-map.png)

### 7. Print-Ready Photo Book Builder & Print Lab Presets
Compose coffee-table books (`g b`) with a Narrative Arc outline, 6 physical mm spread templates, live **Color Harmony Palette** extraction, real-time `<240 DPI` print warnings, and one-click **Print Lab Presets** (*Blurb*, *Saal Digital*, *WhiteWall*, *Artifact Uprising*) for print-ready PDF and 300-DPI spread JPEG export.

![Mirrormere Photo Book Builder with Spread Composer and Blurb Print Lab Preset](docs/screenshots/04-photobook-builder.png)

### 8. Responsive Mobile PWA & Native Android Companion
Access your private library, editorial shared albums, and instant QR share sheets seamlessly from any phone — via our lightweight ~9 MB **Kotlin + Jetpack Compose** Android app or Passkey-protected mobile web UI.

![Mirrormere Mobile Library, Editorial Share Gallery, and Share Sheet](docs/screenshots/08-mobile-companion.png)

---

## Architecture

Mirrormere uses a **shell-agnostic split-process architecture** with zero external database or queue daemons. A lightweight FastAPI server keeps 60fps 6K browsing instantaneous while an isolated Python background worker handles media decoding, offline geocoding, 0-VRAM CPU ONNX vision/face/OCR/whisper pipelines, thermal-guarded local `llama-server` VLM tagging, and parallel multi-provider cloud AI routing over a single SQLite WAL catalog.

For anywhere access, an optional **Hybrid Edge** stack (`deploy/oci/`) routes private app traffic over **Cloudflare Tunnel + Tailscale WireGuard** straight to your home server with automatic failover to a lightweight **WebP-only read-only standby replica**, while **Public Share Galleries** (`/s/{slug-or-token}`) are pre-rendered into immutable tiered WebP/JPEG/MP4 bundles and served **directly on OCI** with global Cloudflare CDN edge caching.

```mermaid
flowchart LR
    subgraph Clients["Clients (Desktop · Mobile PWA · Native Android)"]
        UI["React 19 + TypeScript SPA<br/>6K Grid · Vim Router · Leaflet Map · Inbox · Live Theme"]
        AND["Native Android App (Kotlin + Compose)<br/>ExoPlayer Video · Tile Map · Ask AI · Inbox · Opt-In Sync"]
        PWA["Mobile Responsive PWA<br/>Passkeys / TOTP MFA · Touch Loupe"]
    end

    subgraph Edge["Optional Remote Hybrid Edge (Zero Public Ports)"]
        CF["Cloudflare Tunnel + Nginx Edge"]
        STB["OCI Edge &amp; Standby Replica<br/>Read-Only Proxies · Direct /s/* Share Bundles"]
    end

    subgraph API["Process 1: FastAPI Server (127.0.0.1:8742 / --allow-remote)"]
        REST["REST + Passkeys / TOTP MFA / Device Bearer Tokens<br/>Immutable WebP · Range Video · Tile Proxy · Share Links"]
        SSE["SSE Hub + ExifTool Progress + Omarchy Theme Watcher"]
    end

    subgraph Storage["Local Storage (Zero Daemons)"]
        CAT[("catalog.db<br/>SQLite WAL · FTS5 · R-Tree GPS<br/>sqlite-vec + 9-Lane Job Queue")]
        GEO[("geonames.db<br/>Read-Only R-Tree + Landmarks")]
        CACHE["CACHE_DIR/<br/>proxies (320·640·2560·1024)<br/>masks · tiles · sprites · face_crops"]
    end

    subgraph Worker["Process 2: Background Worker"]
        ING["scandir + Watchdog + Phone Inbox<br/>Batched exiftool · pyvips · ffmpeg"]
        AI["CPU ONNX & NumPy (0 MiB VRAM)<br/>CLIP · bge-small · InsightFace + Blink<br/>Pets Re-ID · RapidOCR · faster-whisper · Masks · Taste"]
        VLM["Local VLM + GPU Thermal Guard<br/>Circuit Breaker + JSON Schema"]
    end

    ORIG[("Your Photo Folders<br/>Home Disk / NAS Only")]
    LLAMA["Local llama-server<br/>:1234 (GPU VRAM)"]
    CLOUD["Opt-In Multi-Provider Cloud AI<br/>OpenAI-Compatible (Qwen VL) + Gemini / Nano Banana 3"]

    UI <-->|"HTTP/1.1 + SSE"| REST
    AND <-->|"HTTPS + Bearer Token"| CF
    PWA <-->|"HTTPS + Passkey/MFA"| CF
    CF <-->|"Tailscale WireGuard"| REST
    CF -.->|"Automatic failover when home PC sleeps"| STB
    REST <--> CAT
    REST --> CACHE
    REST -.->|"O_RDONLY Range"| ORIG
    Worker <--> CAT
    Worker --> GEO
    Worker --> CACHE
    ING -.->|"O_RDONLY / Explicit Inbox File or EXIF"| ORIG
    VLM <-->|"Thermal Guard"| LLAMA
    Worker -.->|"Per-task routing + explicit approval"| CLOUD
```

---

## Feature Highlights

| Area | Capabilities |
| :--- | :--- |
| **Blazing 130k+ Timeline, Folders, Clean Up & Briefing** | `@tanstack/react-virtual` responsive grid with O(log N) keyset pagination (`<1 ms` deep cursor p95 on 130k rows), superimposed golden star-rating pill badges on rated tiles, **Folder Tree Browser** mirroring your on-disk layout, right-edge Year/Month date scrubber, **Compare Selected** (normalized 1×–8× synced zoom/pan, **Anchor Best** 2-pane mode, exact-byte toggle) & **Pick Best Shot** review modal, unified **Clean Up & Duplicates** triage hub (deduplicated count across duplicates, *Too dark / Too bright / Blurry / Low contrast* quality review, screenshots/clutter, *Check Dates* conflicts, non-favorite **Keep** dismissal & **Review Again**, pre-trash survivor verification), and the moment-diverse local **Darkroom Briefing** (`g h`). |
| **Phone Inbox, Smart AI Filing & Public Share Galleries** | Dedicated **Phone Inbox** for Resilio / Syncthing / Android uploads with event grouping, full-first-class indexing before filing, AI folder suggestions + interactive **Library Folder Picker** (search, browse tree, create new folder, optional filename normalization), safe Trash, and **Multi-Channel Sharing**: **OCI Edge Public Share Galleries** (`/s/{slug-or-token}`) with scrolling Ken Burns hero cover reels, 3 editorial themes (*Obsidian*, *Editorial Paper*, *Cinema*) + live visitor toggle, custom Hero cover picker, zero-crop justified grid + **Editorial Magazine Stream** view toggle, 0ms pre-decoded fullscreen lightbox (ambient color glow, zoom/pan, touch swipe, slideshow, filmstrip, EXIF drawer, `?` shortcuts, Range-streamed HTML5 video), **In-Page Sharing Sheet** (Copy Link, `#photo=ID` deep links, inline `segno` QR codes, native device/file share, SMS/WhatsApp/Email), OpenGraph `1200×630` link cards, 1-click **Download All / Download My Favorites (`.zip`)**, optional **Guest Favorites (♥)** with pick names, password/expiry & instant OCI revocation, plus a **Public Mirrormere Homepage** (`/about` & unauthenticated remote `/`), quick clipboard/folder export, S3/R2 publishing, and AES-256-GCM encrypted Static Web Galleries. |
| **AI GPS Tagging Studio, Interactive Map & Archival Dates** | Key-free locally proxied/disk-cached **Dark / Streets / Satellite / Terrain / Offline** Leaflet maps (`g m`) with `rtree_asset_gps` thumbnail clustering & `Shift+Drag` lasso Smart Collections, **Loupe Mini-Map**, **Needs GPS** workspace with Phone Time-Sync + CLIP Visual Similarity + Cloud AI recommendations, **Saved Places** (Home), **Ignore / Restore** untagged groups, archival scan & folder-name date parsing with conflict detection & burst clock guard, **Capture Date Editor** with folder-sibling suggestions, precision control, and **Batch Date Shifting (`±` years/months/days/hours/minutes)**, and batched background **ExifTool** EXIF/XMP sidecar writes with live SSE progress. |
| **Native Android Companion App (`android/`)** | Lightweight **~9 MB R8 signed Kotlin + Jetpack Compose** app with Month/Year Timeline + fast Year scrubber + long-press multi-select bulk actions, **Media3 ExoPlayer** authenticated video streaming, swipe-to-dismiss Loupe with **Save to Phone Gallery**, **Edit & Quick-Shift Capture Date (`±1h / ±1d`)**, interactive Compose Web Mercator tile map + tap-to-pin GPS, native **Ask Mirrormere** chat, in-app **Nano Banana 3 (4K)** edits with touch **Before / After slider** + **press-and-hold Original peek**, 6-tab **Explore** hub (*People · Map · Needs GPS · Folders · Albums · On This Day*), **Phone Inbox** with tappable batch date groups & full Folder Picker, Android Share Sheet upload target, Biometric lock, and strictly **opt-in** (off by default) WorkManager background camera sync. |
| **Remote Anywhere Access & Security** | Built-in **WebAuthn Passkeys (FIDO2)**, `scrypt` password + **TOTP MFA** (inline SVG QR + 8 recovery codes), revocable per-device SHA-256 **Bearer tokens (`mmt_*`)**, `--allow-remote` server mode, mobile-responsive PWA, and `deploy/oci/` Hybrid Edge stack (zero public ports via Cloudflare Tunnel + Tailscale WireGuard + WebP-only read-only standby failover). |
| **Media, Live Photos & Video Intelligence** | Native `libvips` SIMD (`pyvips`) decoding for JPEG, HEIC, PNG, WebP, TIFF, and RAW (`.arw`, `.dng`, `.cr3`, `.nef`) with `lcms2` sRGB color management, Apple Live Photo & RAW+JPEG stacking, `ffmpeg` hover-scrub sprite sheets, scene-change keyframe 512-d visual search, and opt-in local CPU `faster-whisper` spoken transcript FTS5 search with timestamp jump-to-play. |
| **Hybrid Visual + Text Search, OCR & Ask** | `<25 ms` offline Reciprocal Rank Fusion (RRF) combining `FTS5` BM25 keywords, `sqlite-vec` 384-d text embeddings (`BAAI/bge-small-en-v1.5`), 512-d image-native CLIP embeddings (`Qdrant/clip-ViT-B-32`) with *Find Similar* and zero-shot aesthetic/clutter scoring, local CPU RapidOCR (`PP-OCRv4`) text extraction, structured facet chips, and **Ask Mirrormere** (`a`) conversational search. |
| **People, Blink Culling & Pets Re-ID** | Strictly non-LLM CPU ONNX face detection & 512-d ArcFace embeddings (**0 MiB VRAM**), Eye Aspect Ratio (EAR) blink detection & Laplacian eye-sharpness burst culling, Loupe face overlays (`f`) + **Faces Close-Up** strip (`z`), bulk checkbox Confirm/Reject, 1-click *"Maybe Name"* assignment, show/hide hidden face groups, permanent *"Not This Person"* negative constraints, `Ctrl+Z` undo, and isolated **Pets Re-ID**. |
| **Darkroom Editor, OKLab Film Looks, Auto Enhance & Multi-Provider AI** | Non-destructive Loupe editor (`e`) with 32³ **OKLab procedural Film Looks** (8 skin-protected, gamut-projected looks + `.cube` 3D LUTs), highlight-rolloff exposure, endpoint-anchored contrast, gamut-safe saturation, live **64-bin Luminance Histogram**, zero-LLM closed-loop local **Auto Enhance**, press-and-hold Original peek, HDR/depth-safe **Replace Original**, local CPU **Selective Masks**, `<5 ms` pure NumPy **Personal Taste** (`Apply My Style`), Lightroom/Darktable/DxO `.xmp` export, concurrent **Multi-Provider Cloud AI Routing** (e.g. OpenAI-compatible Qwen VL for bulk tagging + **4K Nano Banana 3** for distraction cleanup / Best Take with Before/After slider & optional Replace Original), configurable model pickers, and **GPU Thermal Guard**. |
| **Photo Books & Print Lab Presets** | Print-ready Photo Book Builder (`g b`) with Narrative Arc composer, 6 physical mm templates, live Color Harmony palette strips, `<240 DPI` print alerts, Print Lab preflight presets (**Blurb**, **Saal Digital**, **WhiteWall**, **Artifact Uprising**), ReportLab PDF & 300-DPI spread JPEG export, and pseudonymized opt-in cloud curation (`Person_A`). |
| **Resilience & Omarchy Native Feel** | Live `watchdog` theme sync from `~/.local/state/omarchy/current/theme/colors.toml` over SSE (Tokyo Night dark fallback off-Omarchy), `Super+Space` `.desktop` launcher, multi-tab atomic SQLite **Settings Screen** (`,`), online `VACUUM INTO` + `zstd` backups, integrity verification, dead-letter queue retry/cancel, dynamic worker scaling with viewer-aware Loupe throttling, and battery/thermal auto-pause governance. |

---

## Hybrid AI & Privacy Model

Mirrormere is engineered to coexist cleanly with an 8 GiB VRAM local `llama-server` (`--models-max 1 --parallel 1`) — every local vision, face, pet, OCR, speech, masking, and taste-prediction pipeline runs strictly on CPU (`0 MiB VRAM`), local GPU VLM tagging is protected by a configurable **GPU Thermal Guard**, and strict 5-layer guardrails block any silent cloud traffic.

| Workload | Execution Target | VRAM Usage | Network / Privacy Policy |
| :--- | :--- | :---: | :--- |
| **Metadata, EXIF, GeoNames, R-Tree Map & Proxies** | Local CPU (`exiftool`, `libvips`, `ffmpeg`, SQLite R-Tree) | `0 MiB` | **100% Offline** (optional locally cached Esri/OSM map tile proxy) |
| **Visual Embeddings, Aesthetics & Clutter** | Local CPU ONNX (`Qdrant/clip-ViT-B-32`, 512-d via `fastembed`) | `0 MiB` | **100% Offline** (zero-shot search, *Find Similar*, visual GPS match) |
| **Semantic Text Embeddings** | Local CPU ONNX (`BAAI/bge-small-en-v1.5`, 384-d via `fastembed`) | `0 MiB` | **100% Offline** (never evicts `llama-server`) |
| **Faces, Blink / Eye-Sharpness Culling & Pets Re-ID** | Local CPU ONNX (`InsightFace SCRFD + ArcFace 512-d`, EAR blink/eye metrics & Pet Re-ID) | `0 MiB` | **100% Offline** (strictly non-LLM) |
| **Document & Screenshot OCR** | Local CPU ONNX (`RapidOCR PP-OCRv4`, `det/cls/rec` CPU-pinned) | `0 MiB` | **100% Offline** (synced directly into `FTS5`) |
| **Video Keyframes & Speech Transcription** | Local CPU (`ffmpeg` scene keyframes + CLIP + opt-in `faster-whisper` `large-v3-turbo`) | `0 MiB` | **100% Offline** (timestamped transcript search) |
| **Selective Masks & Personal Taste Predictor** | Local CPU (OpenCV / optional CPU ONNX BiRefNet & Depth Anything V2 + `<5 ms` NumPy style transfer) | `0 MiB` | **100% Offline** (learns exclusively from your local edits) |
| **Local Scene / Quality Tagging** | Local `llama-server` (`prefer_loaded_vision`, strict GBNF JSON schema) | Managed by `llama-server` | **100% Local Loopback** (polite `/slots` yield, circuit breaker & configurable **GPU Thermal Guard**) |
| **Parallel Cloud Tagging, Critique, GPS Clues & Ask** | Opt-in **OpenAI-Compatible** (e.g. `qwen3-vl-plus` / `qwen3.5-omni-flash`) & **Gemini** models with **Per-Task Routing** | `0 MiB` | **5-Layer Guardrail:** Global Offline Mode toggle, write-only OS keyring, pre-flight USD/token confirmation, immutable `ai_approvals`, EXIF-stripped proxies, append-only `ai_usage_ledger` |
| **4K Likeness Cleanup & Best Take Synthesis** | Opt-in **Nano Banana 3** (`gemini-nano-banana-3`, 4K default) | `0 MiB` | **Explicit per-job approval** — creates non-destructive variant by default with Before/After slider and optional safe Replace Original |

---

## Quickstart

### Prerequisites

- **Python 3.12** (managed automatically via [`uv`](https://docs.astral.sh/uv/))
- **Node.js 20+ & `pnpm`** (only required to build the frontend bundle)
- **System media tools:** `libvips`, `exiftool`, `ffmpeg`
  - **Omarchy / Arch:** `sudo pacman -S libvips perl-image-exiftool ffmpeg`
  - **macOS (Homebrew):** `brew install vips exiftool ffmpeg`
  - **Debian / Ubuntu:** `sudo apt install libvips42 libimage-exiftool-perl ffmpeg`

### Desktop Setup & Launch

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

Once open, press `,` to open **Settings → Libraries & Storage** and add your main photo folder(s) and optional Phone Inbox folder(s).

---

## Native Android Companion (`android/`)

Mirrormere ships a first-party **Kotlin + Jetpack Compose** Android app targeting Android 9+ (API 28–35) with encrypted credential storage (`EncryptedSharedPreferences`), Media3 ExoPlayer video playback, interactive Web Mercator tile maps, and strictly **opt-in** (OFF by default) WorkManager background camera-roll sync.

```bash
# Build & run unit tests (requires JDK 17 and Android SDK 35)
cd android
./gradlew testDebugUnitTest assembleDebug --no-daemon

# Signed minified R8 release APK (~9 MB) using an untracked local keystore.properties
./gradlew testDebugUnitTest assembleRelease --no-daemon
```

> Release signing expects a gitignored `android/keystore.properties` (`storeFile`, `storePassword`, `keyAlias`, `keyPassword`) pointing to a keystore outside the repo. GitHub Actions automatically verifies unit tests and builds a debug APK on every push touching `android/` (`.github/workflows/android-build.yml`).

---

## Remote Access & Hybrid Edge (`deploy/oci/`)

Access your home catalog securely from your phone, laptop, or tablet anywhere without uploading your original photo library to the cloud:

1. **Enable Remote Auth on your home server:** Launch with `mirrormere serve --host 0.0.0.0 --allow-remote --public-hosts your-domain.example` and configure an account with **Passkeys (WebAuthn)** or **Password + TOTP MFA** in **Settings → Remote & Security**. Generate per-device **Bearer Tokens (`mmt_*`)** for the native Android app.
2. **Deploy the Hybrid Edge Stack (`deploy/oci/`):** Copy `deploy/oci/.env.example` to `.env` on an inexpensive VPS (e.g., Oracle Cloud Always Free ARM) joined to your Tailscale tailnet and run `deploy/oci/deploy.sh`.
   - **Zero public ports:** Traffic enters via Cloudflare Tunnel → Nginx Edge → Tailscale WireGuard directly to your home PC.
   - **Automatic Read-Only Standby Failover:** Periodically sync only a safe online `catalog.db` snapshot + lightweight WebP proxies (`deploy/oci/sync-standby.sh`) so browsing, search, map, and sharing keep working seamlessly in read-only mode even when your home PC is asleep — while your full-resolution originals stay 100% at home.
   - **Direct OCI Public Share Galleries (`/s/*`) & Public Homepage (`/about`):** Configure `MIRRORMERE_PUBLIC_ORIGIN=https://your-domain.example`, `MIRRORMERE_OCI_HOST=ubuntu@<oci-tailscale-ip>`, and `MIRRORMERE_OCI_SHARES_DIR=/opt/mirrormere-edge/shares` on your homelab/desktop server. Creating a Share Link automatically pre-renders tiered WebP (`640w` / `1280w` / `2560w`), `1200×630` OpenGraph cover, faststart MP4 videos, and download JPEGs into an immutable bundle and pushes it straight to `/opt/mirrormere-edge/shares/` on OCI. Nginx routes `/s/*`, `/about`, `/home`, and `/site/*` directly to OCI with `Cache-Control: public, max-age=31536000, immutable` on versioned gallery media for Cloudflare CDN edge delivery (while routing interactive **Guest Favorites** and view beacons to your homelab). Unauthenticated visitors landing on `/` see the public Mirrormere homepage with a **Sign In** link to `/app`, while signed-in owners go straight into their library. Revoking a link immediately purges OCI media and returns `410 Gone`.

---

## Vim Keyboard Shortcuts

Bare-key shortcuts are automatically disabled while typing in any input, textarea, or filter box. Press `?` anytime for the in-app overlay.

| Scope | Key | Action |
| :--- | :--- | :--- |
| **Navigation** | `g t` / `g l` / `g i` / `g f` / `g c` / `g r` / `g m` / `g b` / `g o` / `g d` | Switch to **Timeline** / **Folders** / **Inbox** / **People** / **Collections** / **Trips** / **Photo Map** / **Photo Books** / **On This Day** / **Duplicates** |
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
mirrormere serve --bind-tailscale            # Auto-detect Tailscale IPv4 + enable bearer auth
mirrormere serve --host 0.0.0.0 --allow-remote --public-hosts example.app  # Remote auth mode (Passkeys/MFA/Tokens)
mirrormere token [--rotate] [--json]         # Display or rotate the static companion bearer token
mirrormere worker                            # Run isolated background ingestion/AI worker
mirrormere scan /path/to/photos --sync       # Register library and reconcile
mirrormere status --json                     # Machine-readable catalog & pipeline telemetry
mirrormere search "golden hour" --json       # Headless hybrid/keyword/semantic/people search
mirrormere people --json                     # Machine-readable named people, pets & unnamed clusters
mirrormere export-xmp <ids...> [--mode export_bundle|sidecar_tree] [--json]  # Export XMP sidecars non-destructively
mirrormere export-book <book_id> [--format pdf|spread_jpegs] [--output <path>] [--json]  # Export print-ready PDF or 300-DPI spread JPEGs
mirrormere export-gallery <collection_id> [--password <pw>] [--output <dir>] [--json]    # Export self-contained static web gallery (optional AES-256-GCM)
mirrormere backup [--output <dir>] [--json]  # Online SQLite VACUUM INTO + zstd catalog backup with retention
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
| **M1–M5: Local-First Core, Search, People, Darkroom & Photo Books** | Immutable ingestion, EXIF + offline GeoNames, multi-tier `pyvips`/`ffmpeg` proxies, 60fps 6K virtualized grid, live Omarchy theme, `<25 ms` RRF hybrid search, 0-VRAM CPU InsightFace people clustering, non-destructive Loupe editor + XMP export, Photo Book Builder + Print Lab PDF/JPEG export, backups & integrity verification | **Complete** |
| **v2: Visual Search, Video Intel, Film Looks, Masks & Personal Taste** | 512-d CPU CLIP (*Find Similar*, clutter/aesthetics), EAR blink/eye-sharpness culling, RapidOCR FTS5, video keyframes + hover sprites + `faster-whisper` transcripts, `.cube` 3D Film Looks, local CPU Selective Masks, `<5 ms` NumPy Personal Taste (`Apply My Style`), Pets Re-ID, **Ask Mirrormere**, Darkroom Briefing, encrypted Static Web Galleries | **Complete** |
| **v3: Phone Inbox, AI GPS Studio, Multi-Provider AI & Hybrid Edge** | Folder Tree Browser, superimposed star badges, Phone Inbox + Smart AI Filing + visual Library Folder Picker, Multi-Channel Sharing Suite, Compare Selected & Pick Best Shot review modal, AI GPS Tagging Studio + locally cached Esri/OSM maps + Loupe Mini-Map + Saved Places + Capture Date Editor + batched background ExifTool writes, dual-provider Cloud AI routing (Qwen VL + 4K Nano Banana 3) + GPU Thermal Guard, Passkey/TOTP MFA/Device Token auth + OCI Hybrid Edge with automatic read-only standby failover | **Complete** |
| **v4: Native Android App (`android/` `0.2.x`)** | Signed ~9 MB R8 Kotlin + Jetpack Compose app: Month/Year Timeline + fast Year scrubber + multi-select bulk actions, Media3 ExoPlayer video, interactive tile map + tap-to-pin GPS, swipe-to-dismiss Loupe + Save to Gallery + Capture Date editing, native Ask AI + in-app 4K Nano Banana edits with Before/After slider, 6-tab Explore hub, tappable Phone Inbox batch groups + full Folder Picker, Share Sheet upload, Biometric lock, and strictly opt-in background camera sync | **Complete** |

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

# Frontend typecheck, Vitest unit suite & production build
cd frontend && pnpm typecheck && pnpm test && pnpm build

# Native Android unit tests & APK build
cd android && ./gradlew testDebugUnitTest assembleDebug --no-daemon
```

## Acknowledgments

Many darkroom, archival, and curation improvements in Mirrormere — including the 32³ OKLab procedural film LUT engine with skin-tone protection and gamut projection, closed-loop local Auto Enhance, highlight-rolloff exposure & endpoint-anchored contrast, archival scan date parsing & batch date shifting, unified Clean Up triage, and Loupe/comparison ergonomics — were inspired by [LVLY](https://github.com/christianreber/LVLY) ([lvly.christianreber.com](https://lvly.christianreber.com)) by [Christian Reber](https://github.com/christianreber) (MIT). Thank you, Christian, for sharing such thoughtful photo-engineering work!

## License

MIT — see [LICENSE](LICENSE). Offline GeoNames reference data is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
