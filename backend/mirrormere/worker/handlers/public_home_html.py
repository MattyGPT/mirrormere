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
    """Render the CSP-strict Mirrormere public product homepage HTML shell."""
    origin = public_origin.rstrip("/")
    safe_github = html.escape(github_url, quote=True)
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
  <title>Mirrormere — Local-First Photo Library, Darkroom &amp; Edge Galleries</title>
  <meta name="description" content="Open-source, local-first, AI-assisted photo library manager, OKLab non-destructive darkroom, native Android companion, and Cloudflare-cached share galleries.">
  <meta property="og:title" content="Mirrormere — Local-First Photo Library &amp; Edge Galleries">
  <meta property="og:description" content="Originals stay read-only on your own disk. Edit in OKLab, search with 0-VRAM local AI, and share editorial galleries at edge speed.">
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
        <a href="#open-source">Quickstart</a>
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
          <span>Open Source &middot; Local-First &middot; Zero Subscriptions</span>
        </div>
        <h1>
          Your photo library, perfected locally &mdash;
          <span class="grad-text">shared at edge speed.</span>
        </h1>
        <p class="hero-sub">
          Mirrormere is a privacy-first photo library manager, non-destructive OKLab darkroom,
          native Android companion, and instant gallery publisher. Browse 130,000+ shots at 60fps
          while your full-resolution originals stay read-only on your own hardware &mdash; forever.
        </p>
        <div class="hero-ctas">
          <a href="{safe_github}" target="_blank" rel="noopener noreferrer" class="btn primary lg">
            {_GITHUB_SVG}
            <span>View on GitHub</span>
          </a>
          <a href="#showcase" class="btn lg">Explore Features &darr;</a>
          <a href="/app" class="btn lg">Open Library &rarr;</a>
        </div>

        <div class="metrics">
          <div class="metric-card">
            <div class="metric-val mono">130,000+</div>
            <div class="metric-lbl">Photos at 60fps with &lt;1 ms keyset scroll pagination</div>
          </div>
          <div class="metric-card">
            <div class="metric-val mono">0 MiB VRAM</div>
            <div class="metric-lbl">Local CPU ONNX CLIP, InsightFace, OCR &amp; selective masks</div>
          </div>
          <div class="metric-card">
            <div class="metric-val mono">O_RDONLY</div>
            <div class="metric-lbl">Originals strictly untouched by default; zero lock-in</div>
          </div>
          <div class="metric-card">
            <div class="metric-val mono">&lt;50 ms</div>
            <div class="metric-lbl">Cloudflare-cached editorial shared albums directly on OCI</div>
          </div>
        </div>
      </div>

      <div id="showcase" class="showcase-wrap">
        <div class="showcase-tabs" role="tablist" aria-label="Mirrormere product screenshots">
          <button class="showcase-tab active" type="button" role="tab" aria-selected="true" data-slide="0">6K Timeline</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="1">Public Share Galleries</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="2">Share Sheet &amp; QR</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="3">OKLab Darkroom</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="4">Hybrid AI Search</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="5">Interactive Map</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="6">Photo Books</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="7">Mobile Experience</button>
        </div>

        <div class="app-window">
          <div class="app-chrome">
            <div class="traffic-dots"><span></span><span></span><span></span></div>
            <div id="showcase-url" class="mono">mirrormere &mdash; Timeline Grid (6K HiDPI)</div>
            <div class="mono">SQLite WAL + libvips</div>
          </div>
          <div class="app-stage" id="showcase-stage" title="Click to inspect full feature details">
            <img class="active" src="/site/screenshots/01-timeline-grid.png?v=2" alt="Mirrormere 6K virtualized timeline grid with 24 travel photos" decoding="async" fetchpriority="high">
            <img src="/site/screenshots/05-share-gallery.png?v=2" alt="Mirrormere OCI Edge Public Share Gallery with scrolling hero cover reel and justified grid" loading="lazy" decoding="async">
            <img src="/site/screenshots/06-share-sheet-lightbox.png?v=2" alt="Mirrormere Share Gallery fullscreen lightbox with in-page Share Sheet and scannable QR code" loading="lazy" decoding="async">
            <img src="/site/screenshots/02-loupe-editor.png?v=2" alt="Mirrormere Loupe OKLab darkroom editor with 64-bin luminance histogram and film looks" loading="lazy" decoding="async">
            <img src="/site/screenshots/07-hybrid-search.png?v=2" alt="Mirrormere Hybrid AI Search command bar with tags, EXIF filters, and sub-2ms RRF results" loading="lazy" decoding="async">
            <img src="/site/screenshots/03-world-map.png?v=2" alt="Mirrormere interactive world map with clustered photo pins across continents" loading="lazy" decoding="async">
            <img src="/site/screenshots/04-photobook-builder.png?v=2" alt="Mirrormere print-ready photo book spread composer with Blurb Print Lab preset" loading="lazy" decoding="async">
            <img src="/site/screenshots/08-mobile-companion.png?v=2" alt="Mirrormere mobile experience across mobile library, editorial share gallery, and QR share sheet" loading="lazy" decoding="async">
          </div>
          <div class="app-caption">
            <span id="showcase-caption">Virtualized 60fps timeline with golden star badges, folder browser, Year/Month date scrubber, Compare Selected, and unified Clean Up hub.</span>
            <span class="mono app-caption-hint">Click any feature card below for full screenshots &amp; details</span>
          </div>
        </div>
      </div>
    </div>
  </header>

  <section id="features" class="section">
    <div class="container">
      <div class="section-head">
        <div class="section-kicker">Capabilities</div>
        <h2>Everything you wish Google Photos &amp; Lightroom did &mdash; without owning your files.</h2>
        <p>Zero database daemons, zero mandatory cloud uploads, and obsessive attention to visual craft. Click any card below to inspect live screenshots and technical details.</p>
      </div>

      <div class="bento">
        <button type="button" class="card feature-card" data-feature="sharing">
          <div class="card-thumb">
            <img src="/site/screenshots/05-share-gallery.png?v=2" alt="Editorial Public Share Gallery preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#9889;</div>
            <h3>Editorial Public Share Galleries</h3>
          </div>
          <p>Publish stunning, zero-crop justified &amp; magazine-stream albums with scrolling hero reels, 0ms pre-decoded lightbox, QR &amp; native share sheets, Range-streamed video, Guest Favorites, and 1-click ZIP downloads.</p>
          <div class="card-tags">
            <span class="tag">OCI + Cloudflare CDN</span>
            <span class="tag">Custom /s/ Slugs</span>
            <span class="tag">QR Share Sheet</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="darkroom">
          <div class="card-thumb">
            <img src="/site/screenshots/02-loupe-editor.png?v=2" alt="OKLab Darkroom editor preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#127912;</div>
            <h3>Non-Destructive OKLab Darkroom</h3>
          </div>
          <p>Develop RAW &amp; JPEG non-destructively with skin-protected 32&sup3; OKLab film looks, .cube LUTs, 64-bin luminance histogram, zero-LLM Auto Enhance, local CPU selective masks, and opt-in 4K Nano Banana 3 cleanup.</p>
          <div class="card-tags">
            <span class="tag">OKLab Film Looks</span>
            <span class="tag">64-Bin Histogram</span>
            <span class="tag">XMP Sidecars</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="ai-search">
          <div class="card-thumb">
            <img src="/site/screenshots/07-hybrid-search.png?v=2" alt="Hybrid AI Search command bar preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128269;</div>
            <h3>0-VRAM Private AI Search &amp; People</h3>
          </div>
          <p>Reciprocal Rank Fusion combines FTS5 keywords, 384-d text, 512-d CLIP visual embeddings (Find Similar), RapidOCR, Whisper video transcripts, and InsightFace people &amp; pets clustering strictly on local CPU.</p>
          <div class="card-tags">
            <span class="tag">CLIP + bge-small</span>
            <span class="tag">Sub-2ms RRF</span>
            <span class="tag">100% Offline</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="maps">
          <div class="card-thumb">
            <img src="/site/screenshots/03-world-map.png?v=2" alt="Interactive World Photo Map preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#127758;</div>
            <h3>AI GPS Studio &amp; Offline Maps</h3>
          </div>
          <p>Explore geotagged memories on key-free locally cached Dark, Streets, Satellite, and Terrain maps with R-Tree clustering, Phone Time-Sync, CLIP visual GPS clues, and batched ExifTool metadata writing.</p>
          <div class="card-tags">
            <span class="tag">SQLite R-Tree</span>
            <span class="tag">Offline GeoNames</span>
            <span class="tag">ExifTool</span>
          </div>
          <div class="card-cta">
            <span>View screenshot &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="mobile">
          <div class="card-thumb">
            <img src="/site/screenshots/08-mobile-companion.png?v=2" alt="Mobile Responsive PWA and Native Android preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128241;</div>
            <h3>Mobile PWA &amp; Native Android App</h3>
          </div>
          <p>Browse your private library and shared albums seamlessly on phones with our ~9 MB Kotlin + Compose Android app (ExoPlayer, offline maps, Phone Inbox, opt-in sync) and responsive Passkey-protected mobile web UI.</p>
          <div class="card-tags">
            <span class="tag">Android 9&ndash;15</span>
            <span class="tag">Passkeys + MFA</span>
            <span class="tag">Touch Lightbox</span>
          </div>
          <div class="card-cta">
            <span>View 2 screenshots &amp; details</span>
            <span class="arrow" aria-hidden="true">&rarr;</span>
          </div>
        </button>

        <button type="button" class="card feature-card" data-feature="books">
          <div class="card-thumb">
            <img src="/site/screenshots/04-photobook-builder.png?v=2" alt="Print-Ready Photo Book Builder preview" loading="lazy" decoding="async">
          </div>
          <div class="card-head">
            <div class="card-ico">&#128214;</div>
            <h3>Print-Ready Photo Books &amp; Clean Up</h3>
          </div>
          <p>Compose coffee-table books with 6 physical mm spread templates, Color Harmony palettes, &lt;240 DPI warnings, and Print Lab presets (Blurb, Saal Digital, WhiteWall), alongside a unified blur &amp; duplicate triage hub.</p>
          <div class="card-tags">
            <span class="tag">300-DPI PDF/JPEG</span>
            <span class="tag">Blurb / Saal / WhiteWall</span>
            <span class="tag">Clean Up Hub</span>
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
        <div class="section-kicker">Hybrid Edge Architecture</div>
        <h2>Your originals never leave home. Your shared albums load globally in milliseconds.</h2>
        <p>Zero open firewall ports. Passkeys &amp; TOTP MFA protect your private library while pre-rendered WebP bundles serve public galleries directly at the edge.</p>
      </div>

      <div class="arch-grid">
        <div class="arch-step">
          <div class="arch-num mono">01 &middot; Home Vault</div>
          <h3>Homelab / Desktop Engine</h3>
          <p>Single SQLite WAL catalog + libvips/ffmpeg + local CPU ONNX pipelines. Your photo folders stay read-only on your own drives with zero vendor cloud lock-in.</p>
        </div>
        <div class="arch-step">
          <div class="arch-num mono">02 &middot; Zero-Port Mesh</div>
          <h3>Tailscale + Cloudflare Tunnel</h3>
          <p>Private remote access routes over encrypted WireGuard &amp; Cloudflare Tunnel protected by FIDO2 Passkeys, TOTP MFA, and revocable per-device Bearer tokens.</p>
        </div>
        <div class="arch-step">
          <div class="arch-num mono">03 &middot; Global Edge</div>
          <h3>OCI Edge + Cloudflare CDN</h3>
          <p>Shared albums push tiered WebP, faststart MP4, OpenGraph cards, and ZIPs directly to OCI with immutable CDN caching &mdash; 24/7 uptime and instant 410 revocation.</p>
        </div>
      </div>
    </div>
  </section>

  <section id="compare" class="section">
    <div class="container">
      <div class="section-head">
        <div class="section-kicker">Why Mirrormere</div>
        <h2>Built for photographers and families who care about quality and privacy.</h2>
      </div>

      <div class="compare-wrap">
        <table class="compare">
          <thead>
            <tr>
              <th>Capability</th>
              <th class="mm-col">Mirrormere</th>
              <th>Google Photos</th>
              <th>SmugMug / Pixieset</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>Originals stay 100% on your own disk</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Strict O_RDONLY local-first</td>
              <td>Cloud-first storage lock-in</td>
              <td>Cloud upload required</td>
            </tr>
            <tr>
              <td>Zero account walls or sign-in nags for guests</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Clean instant URL + optional password</td>
              <td>Prompts Google login constantly</td>
              <td>Varies by tier</td>
            </tr>
            <tr>
              <td>Image quality &amp; delivery speed</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Tiered 2560w WebP + Original/4K JPEG on CDN</td>
              <td>Aggressive recompression</td>
              <td>Good, paid bandwidth tiers</td>
            </tr>
            <tr>
              <td>GPS &amp; camera EXIF privacy toggle per share</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Default GPS/EXIF strip ON</td>
              <td>Limited per-album control</td>
              <td>Basic metadata toggle</td>
            </tr>
            <tr>
              <td>Guest Favorites, QR share sheet &amp; 1-click ZIP</td>
              <td class="mm-col"><span class="chk">&#10003;</span> Built-in, zero subscription</td>
              <td>No guest favorites download</td>
              <td>Paid Pro plans ($15&ndash;$40/mo)</td>
            </tr>
            <tr>
              <td>Open source &amp; self-hostable</td>
              <td class="mm-col"><span class="chk">&#10003;</span> MIT License</td>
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
          <h2>Self-host Mirrormere in under two minutes.</h2>
          <p>Runs natively on Omarchy / Arch Linux, Ubuntu, macOS, and Windows with Python 3.12, SQLite WAL, and zero external database containers.</p>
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
            <span class="mono">bash &mdash; quickstart</span>
            <button id="copy-cmd" class="term-copy" type="button">Copy</button>
          </div>
          <pre id="quickstart-cmd" class="term-body mono"><span class="p">$ </span>git clone {safe_github}.git
<span class="p">$ </span>cd mirrormere &amp;&amp; uv sync --python 3.12
<span class="p">$ </span>cd frontend &amp;&amp; pnpm install &amp;&amp; pnpm build &amp;&amp; cd ..
<span class="p">$ </span>uv run mirrormere open</pre>
        </div>
      </div>
    </div>
  </section>

  <footer class="footer">
    <div class="container footer-inner">
      <div class="footer-brand">
        {_OFFICIAL_LOGO_SVG}
        <span><strong>Mirrormere</strong> &middot; Local-first photo library &amp; edge galleries &middot; MIT License</span>
      </div>
      <div class="footer-links">
        <a href="{safe_github}" target="_blank" rel="noopener noreferrer">GitHub</a>
        <a href="#features">Features</a>
        <a href="#architecture">Hybrid Edge</a>
        <a href="/app">Owner Sign In</a>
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
        <span id="fmodal-counter" class="mono fmodal-counter">1 / 6</span>
        <button id="fmodal-next" type="button" class="btn">Next Feature &rarr;</button>
      </div>
    </div>
  </div>

  <script type="application/json" id="mm-home-config">{safe_home_cfg}</script>
  <script defer src="{safe_static}/public-home.js"></script>
</body>
</html>
"""
