"""Public Mirrormere product homepage HTML shell renderer (zero CDN, strict CSP).

Linked from every public shared album (/s/*) and served at /about, /home, and unauthenticated
remote root (https://mirrormere.app/) directly from OCI Edge.
All styles and interactivity live in external Vite-built bundles under /s/static/public-home.{css,js}.
"""

from __future__ import annotations

import html

from mirrormere.worker.handlers.share_gallery_html import (
    _normalize_static_base,
    safe_json_for_script,
)

GITHUB_REPO_URL = "https://github.com/MattyGPT/mirrormere"
AUTHOR_EMAIL = "mgarland@gmail.com"

_OFFICIAL_LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128" width="28" height="28" fill="none" aria-hidden="true">
  <rect x="8" y="8" width="112" height="112" rx="24" fill="#1a1b26" stroke="#2f3549" stroke-width="4"/>
  <circle cx="64" cy="64" r="36" stroke="#7aa2f7" stroke-width="5"/>
  <circle cx="64" cy="64" r="22" stroke="#c0caf5" stroke-width="2.5" stroke-opacity="0.85"/>
  <path d="M36 74 C48 66, 80 66, 92 74" stroke="#7aa2f7" stroke-width="3" stroke-linecap="round"/>
  <path d="M44 83 C54 78, 74 78, 84 83" stroke="#565f89" stroke-width="2.5" stroke-linecap="round"/>
  <circle cx="53" cy="52" r="5" fill="#7aa2f7" fill-opacity="0.9"/>
  <circle cx="64" cy="64" r="6" fill="#1a1b26" stroke="#7aa2f7" stroke-width="2.5"/>
</svg>"""

_GITHUB_SVG = """<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor" aria-hidden="true"><path d="M12 .5C5.65.5.5 5.65.5 12c0 5.08 3.29 9.39 7.86 10.91.57.11.78-.25.78-.55v-2.16c-3.2.7-3.87-1.36-3.87-1.36-.52-1.33-1.28-1.68-1.28-1.68-1.05-.72.08-.7.08-.7 1.16.08 1.77 1.19 1.77 1.19 1.03 1.76 2.7 1.25 3.36.96.1-.75.4-1.25.73-1.54-2.55-.29-5.24-1.28-5.24-5.68 0-1.26.45-2.29 1.19-3.09-.12-.29-.52-1.46.11-3.05 0 0 .97-.31 3.18 1.18a11.1 11.1 0 0 1 5.79 0c2.2-1.49 3.17-1.18 3.17-1.18.63 1.59.23 2.76.11 3.05.74.8 1.19 1.83 1.19 3.09 0 4.41-2.69 5.38-5.26 5.67.41.36.78 1.06.78 2.14v3.17c0 .31.21.67.79.55A11.51 11.51 0 0 0 23.5 12C23.5 5.65 18.35.5 12 .5z"/></svg>"""


def render_public_home_html(
    *,
    public_origin: str = "https://mirrormere.app",
    github_url: str = GITHUB_REPO_URL,
    static_base_url: str = "/s/static",
) -> str:
    """Render the CSP-strict Mirrormere v5 public product homepage HTML shell."""
    origin = public_origin.rstrip("/")
    safe_github = html.escape(github_url, quote=True)
    safe_email = html.escape(AUTHOR_EMAIL, quote=True)
    safe_og_url = html.escape(origin, quote=True)
    safe_og_img = html.escape(f"{origin}/site/screenshots/01-timeline-grid.png?v=2", quote=True)
    safe_static = html.escape(_normalize_static_base(static_base_url), quote=True)
    safe_home_cfg = safe_json_for_script(
        {
            "github_url": github_url,
            "public_origin": origin,
        }
    )

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>Mirrormere v5 &mdash; Local-First Photo Library, WebGL2 Darkroom, Print Studio &amp; Edge Galleries</title>
  <meta name="description" content="Open-source, local-first photo library manager with a 120fps WebGL2 32-bit linear darkroom, DeepPRIME-class RAW AI Denoise, Print Studio books &amp; calendars, strict-CSP share galleries, local MCP server, and offline-capable Android companion.">
  <meta property="og:title" content="Mirrormere v5 &mdash; Local-First Photo Library, WebGL2 Darkroom &amp; Edge Galleries">
  <meta property="og:description" content="Originals stay read-only on your own disk. Edit at 120fps in WebGL2 linear light, denoise RAWs locally, design books &amp; calendars, and share proofing galleries at edge speed.">
  <meta property="og:type" content="website">
  <meta property="og:url" content="{safe_og_url}">
  <meta property="og:image" content="{safe_og_img}">
  <meta name="twitter:card" content="summary_large_image">
  <link rel="icon" type="image/svg+xml" href="/site/logo.svg">
  <link rel="stylesheet" href="{safe_static}/public-home.css">
</head>
<body>
  <nav class="nav" aria-label="Primary navigation">
    <div class="container nav-inner">
      <a href="/about" class="nav-brand">
        {_OFFICIAL_LOGO_SVG}
        <span>Mirrormere</span>
      </a>
      <div class="nav-links">
        <a href="#showcase">Showcase</a>
        <a href="#features">Features</a>
        <a href="#architecture">Hybrid Edge</a>
        <a href="#compare">Why Mirrormere</a>
        <a href="#open-source">Quickstart &amp; CLI</a>
      </div>
      <div class="nav-actions">
        <button id="theme-toggle" class="btn icon-only" type="button" title="Toggle Light / Dark theme" aria-label="Toggle theme">&#9680;</button>
        <a href="{safe_github}" target="_blank" rel="noopener noreferrer" class="btn">
          {_GITHUB_SVG}
          <span class="btn-hide-sm">GitHub</span>
        </a>
        <a href="/app" class="btn primary">Sign In</a>
      </div>
    </div>
  </nav>

  <header class="hero">
    <div class="container">
      <div class="hero-center">
        <div class="eyebrow">
          <span class="eyebrow-dot"></span>
          <span>Mirrormere v5 &middot; Open Source &middot; Local-First &middot; Zero Subscriptions</span>
        </div>
        <h1>
          Your photo library, perfected locally &mdash;
          <span class="grad-text">shared at edge speed.</span>
        </h1>
        <p class="hero-sub">
          Mirrormere v5 combines a 120fps WebGL2 32-bit linear darkroom, DeepPRIME-class Bayer RAW AI Denoise,
          SD Card Shoot Importer, Print Studio books &amp; calendars, strict-CSP Guest Proofing galleries,
          local stdio MCP, and an offline-capable Android app &mdash; while your originals stay read-only on your own drives forever.
        </p>
        <div class="hero-ctas">
          <a href="{safe_github}" target="_blank" rel="noopener noreferrer" class="btn primary lg">
            {_GITHUB_SVG}
            <span>View on GitHub</span>
          </a>
          <a href="#showcase" class="btn lg">Explore v5 Features &darr;</a>
          <a href="/app" class="btn lg">Open Library &rarr;</a>
        </div>

        <div class="metrics">
          <div class="metric-card">
            <div class="metric-val mono">120fps WebGL2</div>
            <div class="metric-lbl">32-bit linear darkroom, Bayer RAW AI Denoise &amp; 16-bit Linear DNG export</div>
          </div>
          <div class="metric-card">
            <div class="metric-val mono">130k+ &middot; 0 VRAM</div>
            <div class="metric-lbl">&lt;2 ms float16 hybrid CLIP, bge-small, USearch HNSW faces, OCR &amp; Whisper</div>
          </div>
          <div class="metric-card">
            <div class="metric-val mono">O_RDONLY</div>
            <div class="metric-lbl">Originals strictly untouched by default; zero cloud lock-in or subscriptions</div>
          </div>
          <div class="metric-card">
            <div class="metric-val mono">&lt;50 ms &middot; CSP</div>
            <div class="metric-lbl">Strict script-src &apos;self&apos; editorial galleries with Guest Proofing on OCI CDN</div>
          </div>
        </div>
      </div>

      <div id="showcase" class="showcase-wrap">
        <div class="showcase-tabs" role="tablist" aria-label="Mirrormere product screenshots">
          <button class="showcase-tab active" type="button" role="tab" aria-selected="true" data-slide="0">6K Grid &amp; Batch Develop</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="1">Proofing Share Galleries</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="2">Share Sheet &amp; QR</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="3">WebGL2 Darkroom &amp; Denoise</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="4">Hybrid Search &amp; Folders</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="5">GPX Bridge &amp; Story Trips</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="6">Books &amp; Calendars</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="7">Offline Android &amp; PWA</button>
        </div>

        <div class="app-window">
          <div class="app-chrome">
            <div class="traffic-dots"><span></span><span></span><span></span></div>
            <div id="showcase-url" class="mono">mirrormere v5 &mdash; 6K Timeline, SD Importer &amp; Batch Develop</div>
            <div class="mono">WebGL2 + SQLite WAL + libvips</div>
          </div>
          <div class="app-stage" id="showcase-stage" title="Click to inspect full feature details">
            <img class="active" src="/site/screenshots/01-timeline-grid.png?v=2" alt="Mirrormere 6K virtualized timeline grid with Batch Develop and star ratings" decoding="async" fetchpriority="high">
            <img src="/site/screenshots/05-share-gallery.png?v=2" alt="Mirrormere strict-CSP Public Share Gallery with scrolling hero cover reel and Guest Proofing" loading="lazy" decoding="async">
            <img src="/site/screenshots/06-share-sheet-lightbox.png?v=2" alt="Mirrormere Share Gallery fullscreen lightbox with in-page Share Sheet and scannable QR code" loading="lazy" decoding="async">
            <img src="/site/screenshots/02-loupe-editor.png?v=2" alt="Mirrormere WebGL2 32-bit linear darkroom editor with scopes, OKLab film looks, and RAW AI Denoise" loading="lazy" decoding="async">
            <img src="/site/screenshots/07-hybrid-search.png?v=2" alt="Mirrormere Hybrid AI Search command bar with structured operators and Instant Matching Folders" loading="lazy" decoding="async">
            <img src="/site/screenshots/03-world-map.png?v=2" alt="Mirrormere interactive world map with Mercator lasso, GPX Bridge, and Multi-Stop Story Trips" loading="lazy" decoding="async">
            <img src="/site/screenshots/04-photobook-builder.png?v=2" alt="Mirrormere Print Studio Photo Book and Printable Calendar composer with AI Print Curator" loading="lazy" decoding="async">
            <img src="/site/screenshots/08-mobile-companion.png?v=2" alt="Mirrormere offline-capable Android app, editorial share gallery, and mobile QR share sheet" loading="lazy" decoding="async">
          </div>
          <div class="app-caption">
            <span id="showcase-caption">Virtualized 60fps 6K timeline with V Justified/Square toggle, SD Card Shoot Importer, Eye-Locked 1:1 Burst Culler, and floating Batch Develop Bar.</span>
            <span class="mono app-caption-hint">Click any feature card below for full screenshots &amp; v5 deep dive</span>
          </div>
        </div>
      </div>
    </div>
  </header>

  <section id="features" class="section">
    <div class="container">
      <div class="section-head">
        <div class="section-kicker">Mirrormere v5 Capabilities</div>
        <h2>Everything you wish Lightroom, Google Photos &amp; Pixieset did &mdash; without owning your files.</h2>
        <p>Zero database daemons, zero mandatory cloud uploads, and studio-grade speed across desktop, print, web, MCP, and Android. Click any card for full technical details.</p>
      </div>

      <div class="bento">
        <button type="button" class="card feature-card" data-feature="darkroom">
          <div class="card-thumb">
            <img src="/site/screenshots/02-loupe-editor.png?v=2" alt="WebGL2 Linear Darkroom and RAW AI Denoise preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#127912;</div>
            <h3>WebGL2 Linear Darkroom &amp; RAW AI Denoise</h3>
          </div>
          <p>120fps 32-bit linear editing with Bradford WB, Tone Curve, 8-ch HSL, 3-Way Grading, 32&sup3; OKLab LUTs, Reference Look Transfer, Click-to-Mask, Spot Heal, Virtual Copies, DeepPRIME-class Bayer ONNX / Anscombe BM3D denoising &amp; 16-bit Linear DNG export.</p>
          <div class="card-tags">
            <span class="tag">120fps WebGL2</span>
            <span class="tag">RAW AI Denoise</span>
            <span class="tag">16-Bit DNG</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="sd-batch">
          <div class="card-thumb">
            <img src="/site/screenshots/01-timeline-grid.png?v=2" alt="SD Card Shoot Importer and Batch Develop preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128247;</div>
            <h3>SD Card Shoot Importer &amp; Batch Develop</h3>
          </div>
          <p>Auto-detect DCIM cards with pre-copy duplicate skip, date templates, House Style presets, Auto-Horizon Straighten, ISO-gated RAW AI Denoise, Eye-Locked 1:1 Focus-Peaking Burst Culler, and en-masse Batch Develop Bar.</p>
          <div class="card-tags">
            <span class="tag">DCIM Dedupe</span>
            <span class="tag">Batch Develop</span>
            <span class="tag">1:1 Eye Culler</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="folders-inbox">
          <div class="card-thumb">
            <img src="/site/screenshots/07-hybrid-search.png?v=2" alt="Smart Semantic Folders and Phone Inbox preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128194;</div>
            <h3>Smart Semantic Folders &amp; Phone Inbox</h3>
          </div>
          <p>Natural multi-token folder search (&ldquo;evie&apos;s birthday&rdquo; &rarr; &ldquo;Evie&apos;s 11th birthday&rdquo;), atomic drag-and-drop moves with 1-click Undo, and Phone Inbox with Immediate Trash toggle &amp; searchable Folder Picker staging.</p>
          <div class="card-tags">
            <span class="tag">Semantic Folders</span>
            <span class="tag">Drag &amp; Drop + Undo</span>
            <span class="tag">Smart Inbox</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="books">
          <div class="card-thumb">
            <img src="/site/screenshots/04-photobook-builder.png?v=2" alt="Print Studio Photo Books and Printable Calendars preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128214;</div>
            <h3>Print Studio: Books, Calendars &amp; AI Curator</h3>
          </div>
          <p>Prompt-driven Local &amp; Cloud AI Print Curator (&ldquo;Why this shot?&rdquo; rationales + Runner-Up swaps), physical mm spreads with bleed/trim guides, Blurb/Saal/WhiteWall presets, and Printable 12-Month Calendars with US/Liturgical &amp; auto-age family holidays.</p>
          <div class="card-tags">
            <span class="tag">AI Print Curator</span>
            <span class="tag">12-Mo Calendars</span>
            <span class="tag">300-DPI PDF</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="sharing">
          <div class="card-thumb">
            <img src="/site/screenshots/05-share-gallery.png?v=2" alt="Editorial Public Share Gallery and Guest Proofing preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#9889;</div>
            <h3>Editorial Share Galleries &amp; Guest Proofing</h3>
          </div>
          <p>Strict script-src &apos;self&apos; CSP Vite bundles with scrolling hero reels, 0ms lightbox, QR share sheet, Guest Proofing Pick Goals &amp; Notes &rarr; 1-click Create Book/Calendar from Guest Picks, and instant OCI CDN revocation.</p>
          <div class="card-tags">
            <span class="tag">Guest Proofing</span>
            <span class="tag">Strict CSP</span>
            <span class="tag">OCI + Cloudflare</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="ai-search">
          <div class="card-thumb">
            <img src="/site/screenshots/07-hybrid-search.png?v=2" alt="Hybrid AI Search and People HNSW preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128269;</div>
            <h3>0-VRAM Hybrid AI Search &amp; People</h3>
          </div>
          <p>Sub-2ms float16 BLAS + FTS5 + bge-small + CLIP + RapidOCR + Whisper search with structured tokens (person:, camera:, lens:, rating:4+, iso:, year:), Instant Matching Folders, USearch HNSW people &amp; Smart Combobox batch merge.</p>
          <div class="card-tags">
            <span class="tag">float16 + RRF</span>
            <span class="tag">USearch HNSW</span>
            <span class="tag">0 MiB VRAM</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="maps">
          <div class="card-thumb">
            <img src="/site/screenshots/03-world-map.png?v=2" alt="GPX Bridge, Story Trips and Offline Maps preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#127758;</div>
            <h3>GPX Bridge, Story Trips &amp; Offline Maps</h3>
          </div>
          <p>Camera-to-Phone GPX track syncing, automatic Multi-Stop Story Trips, 5 key-free cached map styles with SQLite R-Tree clustering, Mercator lasso + synchronized filmstrip, CLIP GPS clues, and batched ExifTool writes.</p>
          <div class="card-tags">
            <span class="tag">GPX Bridge</span>
            <span class="tag">Story Trips</span>
            <span class="tag">Mercator Lasso</span>
          </div>
          <div class="card-cta">
            <span>View screenshot &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="mobile">
          <div class="card-thumb">
            <img src="/site/screenshots/08-mobile-companion.png?v=2" alt="Native Offline Android App and Mobile PWA preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128241;</div>
            <h3>Native Offline Android App &amp; Mobile PWA</h3>
          </div>
          <p>Kotlin + Jetpack Navigation Compose app with Room + Paging 3 offline cache, resumable chunked multi-GB uploads, Motion Photos &amp; Media3 ExoPlayer video, debounced maps, Biometric lock, and opt-in camera sync.</p>
          <div class="card-tags">
            <span class="tag">Room + Paging 3</span>
            <span class="tag">Chunked Uploads</span>
            <span class="tag">Passkeys + MFA</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="mcp-cli">
          <div class="card-thumb">
            <img src="/site/screenshots/06-share-sheet-lightbox.png?v=2" alt="Local MCP Server, SHA-256 Model Manager and Headless CLI preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#9000;</div>
            <h3>Local MCP Server, Model Manager &amp; CLI</h3>
          </div>
          <p>Zero-port stdio JSON-RPC 2.0 MCP server (mirrormere mcp) for Claude Desktop, Cursor &amp; Antigravity, SHA-256 verified Local AI Model Manager, full .tar.zst backup/restore, and scriptable headless CLI workflows.</p>
          <div class="card-tags">
            <span class="tag">Local stdio MCP</span>
            <span class="tag">SHA-256 Models</span>
            <span class="tag">Offline Guardrail</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>
      </div>
    </div>
  </section>

  <section id="architecture" class="section">
    <div class="container">
      <div class="section-head">
        <div class="section-kicker">Hybrid Edge &amp; Local AI Architecture</div>
        <h2>Your originals never leave home. Your shared galleries load globally in milliseconds.</h2>
        <p>Loopback auto-admin locally, hardened Passkeys &amp; TOTP MFA remotely, zero open firewall ports, and strict-CSP Vite bundles cached at the edge.</p>
      </div>

      <div class="arch-grid">
        <div class="arch-step">
          <div class="arch-num mono">01 &middot; Home Vault &amp; MCP</div>
          <h3>Homelab / Desktop Engine</h3>
          <p>Bounded SQLite WAL pool + float16 BLAS + USearch HNSW + 120fps WebGL2 darkroom + SHA-256 local ONNX models + zero-port stdio MCP server. Originals stay O_RDONLY on your drives.</p>
        </div>
        <div class="arch-step">
          <div class="arch-num mono">02 &middot; Zero-Port Mesh</div>
          <h3>Tailscale + Cloudflare Tunnel</h3>
          <p>Remote browsers and native Android clients traverse encrypted WireGuard &amp; Cloudflare Tunnel protected by FIDO2 Passkeys, TOTP MFA, and revocable per-device Bearer tokens (mmt_*).</p>
        </div>
        <div class="arch-step">
          <div class="arch-num mono">03 &middot; Global Edge &amp; Standby</div>
          <h3>OCI Standby + Strict-CSP CDN</h3>
          <p>Shared albums publish Vite-bundled strict-CSP pages, tiered WebP, faststart MP4 &amp; ZIPs to OCI CDN with instant 410 revocation, while a WebP-only Standby stays online when your PC sleeps.</p>
        </div>
      </div>
    </div>
  </section>

  <section id="compare" class="section">
    <div class="container">
      <div class="section-head">
        <div class="section-kicker">Why Mirrormere</div>
        <h2>Built for photographers and families who demand studio craft and true privacy.</h2>
      </div>

      <div class="compare-wrap">
        <table class="compare">
          <thead>
            <tr>
              <th>Capability</th>
              <th class="mm-col">Mirrormere v5</th>
              <th>Google Photos</th>
              <th>Lightroom / Pixieset</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>Originals stay 100% on your own disk</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Strict O_RDONLY local-first</td>
              <td>Cloud-first storage lock-in</td>
              <td>Paid cloud sync / uploads</td>
            </tr>
            <tr>
              <td>WebGL2 32-bit linear darkroom &amp; local RAW AI Denoise</td>
              <td class="mm-col"><span class="chk">&#10003;</span> 120fps WebGL2 + Bayer ONNX / BM3D + 16-bit DNG</td>
              <td>Basic mobile filters only</td>
              <td>$10&ndash;$20/mo subscription</td>
            </tr>
            <tr>
              <td>Print Studio: Photo Books, Printable Calendars &amp; AI Curator</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Books + 12-mo Calendars + 300-DPI Lab PDFs</td>
              <td>Basic auto-books only</td>
              <td>Separate paid add-ons</td>
            </tr>
            <tr>
              <td>Guest Proofing galleries &rarr; 1-click Book / Calendar</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Pick Goals, Notes, QR, ZIP &amp; Strict CSP</td>
              <td>Login nags, no proofing loop</td>
              <td>Paid Pro plans ($15&ndash;$40/mo)</td>
            </tr>
            <tr>
              <td>GPS &amp; camera EXIF privacy + Global Offline Mode</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Default EXIF strip + hard Offline guardrail</td>
              <td>Cloud processing always on</td>
              <td>Basic share metadata toggle</td>
            </tr>
            <tr>
              <td>Local stdio MCP server &amp; open-source license</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Built-in mirrormere mcp &middot; MIT License</td>
              <td>Closed</td>
              <td>Closed</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </section>

  <section id="open-source" class="section">
    <div class="container">
      <div class="cta-box">
        <div>
          <div class="section-kicker">Open Source &middot; MIT License</div>
          <h2>Self-host Mirrormere v5 in under two minutes.</h2>
          <p>Runs natively on Omarchy / Arch Linux, Ubuntu, macOS, and Windows with Python 3.12, SQLite WAL, zero external database containers, a verified Local AI Model Manager, and a built-in stdio MCP server.</p>
          <div class="cta-actions">
            <a href="{safe_github}" target="_blank" rel="noopener noreferrer" class="btn primary lg">
              {_GITHUB_SVG}
              <span>Explore on GitHub</span>
            </a>
            <a href="/app" class="btn lg">Sign In to Library</a>
          </div>
        </div>

        <div class="terminal">
          <div class="term-bar">
            <span class="mono">bash &mdash; quickstart &amp; v5 cli</span>
            <button id="copy-cmd" class="term-copy" type="button">Copy</button>
          </div>
          <pre id="quickstart-cmd" class="term-body mono"><span class="p">$ </span>git clone {safe_github}.git
<span class="p">$ </span>cd mirrormere &amp;&amp; uv sync --python 3.12
<span class="p">$ </span>cd frontend &amp;&amp; pnpm install --frozen-lockfile &amp;&amp; pnpm build &amp;&amp; cd ..
<span class="p">$ </span>uv run mirrormere open
<span class="c"># Optional v5 Studio CLI tools:</span>
<span class="p">$ </span>uv run mirrormere models list
<span class="p">$ </span>uv run mirrormere import-card /media/SD/DCIM --library-id 1 --house-style --ai-denoise
<span class="p">$ </span>uv run mirrormere mcp</pre>
        </div>
      </div>
    </div>
  </section>

  <footer class="footer">
    <div class="container footer-stack">
      <div class="footer-inner">
        <div class="footer-brand">
          {_OFFICIAL_LOGO_SVG}
          <span><strong>Mirrormere</strong> &middot; &copy; 2026&ndash;2027 Matt Garland &middot; MIT License</span>
        </div>
        <div class="footer-links">
          <a href="{safe_github}" target="_blank" rel="noopener noreferrer">GitHub</a>
          <a href="mailto:{safe_email}">{safe_email}</a>
          <a href="#features">Features</a>
          <a href="#architecture">Hybrid Edge</a>
          <a href="#compare">Why Mirrormere</a>
          <a href="/app">Owner Sign In</a>
        </div>
      </div>
      <div class="footer-ack">
        <strong>Acknowledgements:</strong> Inspired by
        <a href="https://github.com/christianreber/LVLY" target="_blank" rel="noopener noreferrer">LVLY</a> (Christian Reber, MIT),
        <a href="https://github.com/pch/rawmakase" target="_blank" rel="noopener noreferrer">Rawmakase</a> (MIT) &amp;
        <a href="https://github.com/trougnouf/nind-denoise" target="_blank" rel="noopener noreferrer">RawNIND UtNet2</a> (CC-BY-4.0),
        <a href="https://github.com/storytold/lightcraft" target="_blank" rel="noopener noreferrer">LightCraft</a> (MIT/Apache-2.0), and
        <a href="https://github.com/robbietilton/Compositor" target="_blank" rel="noopener noreferrer">Compositor</a> (MIT).
        Built with FastAPI, React, Vite, WebGL2, LibRaw (rawpy), libvips, SQLite / sqlite-vec, USearch, ONNX Runtime, OpenCV, ReportLab, Leaflet, Jetpack Compose, and Omarchy Linux.
      </div>
    </div>
  </footer>

  <!-- Interactive Feature Detail & Screenshot Showcase Modal -->
  <div id="feature-modal" class="fmodal" role="dialog" aria-modal="true" aria-labelledby="fmodal-title" aria-hidden="true">
    <div class="fmodal-card">
      <div class="fmodal-top">
        <div class="fmodal-title-wrap">
          <div id="fmodal-ico" class="card-ico" aria-hidden="true">&#9889;</div>
          <div>
            <div id="fmodal-kicker" class="fmodal-kicker">Feature Deep Dive</div>
            <h3 id="fmodal-title" class="fmodal-title">Feature</h3>
          </div>
        </div>
        <button id="fmodal-close" type="button" class="btn icon-only" aria-label="Close feature details">&times;</button>
      </div>
      <div class="fmodal-body">
        <div class="fmodal-visual">
          <div id="fmodal-shot-tabs" class="fmodal-shot-tabs" role="tablist" aria-label="Feature screenshots"></div>
          <div class="fmodal-img-frame">
            <img id="fmodal-img" src="/site/screenshots/01-timeline-grid.png?v=2" alt="Mirrormere feature screenshot">
          </div>
          <div class="fmodal-shot-cap">
            <span id="fmodal-shot-caption"></span>
            <a id="fmodal-raw-link" href="/site/screenshots/01-timeline-grid.png?v=2" target="_blank" rel="noopener noreferrer">Open full resolution &#8599;</a>
          </div>
        </div>
        <div class="fmodal-details">
          <p id="fmodal-lead" class="fmodal-lead"></p>
          <ul id="fmodal-list" class="fmodal-list"></ul>
          <div id="fmodal-tags" class="card-tags flush"></div>
        </div>
      </div>
      <div class="fmodal-foot">
        <button id="fmodal-prev" type="button" class="btn">&larr; Previous Feature</button>
        <span id="fmodal-counter" class="mono fmodal-counter">1 / 9</span>
        <button id="fmodal-next" type="button" class="btn">Next Feature &rarr;</button>
      </div>
    </div>
  </div>

  <script type="application/json" id="mm-home-config">{safe_home_cfg}</script>
  <script defer src="{safe_static}/public-home.js"></script>
</body>
</html>
"""
