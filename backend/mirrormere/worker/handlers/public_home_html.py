"""Best-in-class public Mirrormere product homepage (zero CDN, desktop & mobile responsive).

Linked from every public shared album (/s/*) and served at /about, /home, and unauthenticated
remote root (https://mirrormere.app/) directly from OCI Edge.
"""

from __future__ import annotations

import html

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

_HOME_CSS = r"""
:root,
html[data-theme="dark"] {
  color-scheme: dark;
  --bg: #080a10;
  --bg-surface: #0f131e;
  --bg-card: rgba(18, 22, 34, 0.78);
  --bg-glass: rgba(8, 10, 16, 0.78);
  --fg: #eef2ff;
  --fg-soft: #c7d0e8;
  --fg-muted: #8b96b4;
  --border: rgba(255, 255, 255, 0.09);
  --border-strong: rgba(255, 255, 255, 0.17);
  --accent: #7aa2f7;
  --accent-2: #7dcfff;
  --accent-fg: #080b14;
  --accent-soft: rgba(122, 162, 247, 0.14);
  --ok: #9ece6a;
  --warn: #e0af68;
  --heart: #f7768e;
  --shadow: 0 30px 80px rgba(0, 0, 0, 0.55);
  --glow: radial-gradient(ellipse 70% 48% at 50% 0%, rgba(122, 162, 247, 0.2), rgba(125, 207, 255, 0.06) 45%, transparent 75%);
}
html[data-theme="light"] {
  color-scheme: light;
  --bg: #f8f7f4;
  --bg-surface: #ffffff;
  --bg-card: rgba(255, 255, 255, 0.9);
  --bg-glass: rgba(248, 247, 244, 0.85);
  --fg: #14161f;
  --fg-soft: #313647;
  --fg-muted: #61687c;
  --border: rgba(20, 22, 31, 0.1);
  --border-strong: rgba(20, 22, 31, 0.18);
  --accent: #2457d6;
  --accent-2: #0284c7;
  --accent-fg: #ffffff;
  --accent-soft: rgba(36, 87, 214, 0.1);
  --ok: #15803d;
  --warn: #b45309;
  --heart: #e11d48;
  --shadow: 0 24px 64px rgba(17, 20, 32, 0.1);
  --glow: radial-gradient(ellipse 70% 48% at 50% 0%, rgba(36, 87, 214, 0.12), rgba(2, 132, 199, 0.04) 45%, transparent 75%);
}
*, *::before, *::after { box-sizing: border-box; }
html { scroll-behavior: smooth; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--fg);
  font-family: "Inter", "SF Pro Display", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
  line-height: 1.55;
}
a { color: inherit; text-decoration: none; }
button { font: inherit; color: inherit; }

.mono {
  font-family: "JetBrains Mono", "Fira Code", ui-monospace, SFMono-Regular, Menlo, monospace;
  font-variant-numeric: tabular-nums;
}
.container {
  width: 100%;
  max-width: 1220px;
  margin: 0 auto;
  padding: 0 clamp(1.1rem, 3.5vw, 2.25rem);
}

/* Top Navigation */
.nav {
  position: sticky;
  top: 0;
  z-index: 50;
  background: var(--bg-glass);
  backdrop-filter: blur(20px) saturate(150%);
  -webkit-backdrop-filter: blur(20px) saturate(150%);
  border-bottom: 1px solid var(--border);
}
.nav-inner {
  height: 64px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
}
.nav-brand {
  display: inline-flex;
  align-items: center;
  gap: 0.65rem;
  font-weight: 700;
  font-size: 1.02rem;
  letter-spacing: -0.02em;
}
.nav-links {
  display: flex;
  align-items: center;
  gap: 1.5rem;
  font-size: 0.88rem;
  color: var(--fg-muted);
}
.nav-links a:hover { color: var(--fg); }
.nav-actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.45rem;
  height: 36px;
  padding: 0 0.95rem;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  color: var(--fg);
  font-size: 0.84rem;
  font-weight: 600;
  cursor: pointer;
  transition: transform 0.14s ease, border-color 0.15s ease, background 0.15s ease, opacity 0.15s ease;
}
.btn:hover { border-color: var(--accent); transform: translateY(-1px); }
.btn.primary {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-fg);
}
.btn.primary:hover { opacity: 0.92; }
.btn.lg {
  height: 44px;
  padding: 0 1.35rem;
  font-size: 0.94rem;
}
.btn.icon-only { width: 36px; padding: 0; }

/* Hero */
.hero {
  position: relative;
  overflow: hidden;
  padding: clamp(3.5rem, 8vw, 6.25rem) 0 clamp(2.5rem, 6vw, 4.5rem);
  background: var(--glow);
}
.hero-center {
  text-align: center;
  max-width: 860px;
  margin: 0 auto;
}
.eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.32rem 0.85rem;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--bg-card);
  font-size: 0.76rem;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--fg-soft);
  margin-bottom: 1.35rem;
}
.eyebrow-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: var(--ok);
  box-shadow: 0 0 10px var(--ok);
}
.hero h1 {
  margin: 0;
  font-size: clamp(2.25rem, 5.8vw, 4.45rem);
  font-weight: 800;
  letter-spacing: -0.04em;
  line-height: 1.05;
}
.grad-text {
  background: linear-gradient(110deg, var(--accent) 0%, var(--accent-2) 60%, #bb9af7 100%);
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
}
.hero-sub {
  margin: 1.3rem auto 0;
  max-width: 64ch;
  font-size: clamp(1rem, 1.65vw, 1.18rem);
  color: var(--fg-muted);
  line-height: 1.6;
}
.hero-ctas {
  margin-top: 2rem;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 0.75rem;
}

/* Proof Metrics Ribbon */
.metrics {
  margin: clamp(2.25rem, 5vw, 3.25rem) auto 0;
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0.75rem;
}
.metric-card {
  padding: 1rem 1.1rem;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  text-align: left;
}
.metric-val {
  font-size: clamp(1.15rem, 2.2vw, 1.45rem);
  font-weight: 700;
  color: var(--fg);
  letter-spacing: -0.02em;
}
.metric-lbl {
  margin-top: 0.2rem;
  font-size: 0.78rem;
  color: var(--fg-muted);
  line-height: 1.35;
}

/* Interactive Screenshot Showcase Frame */
.showcase-wrap {
  margin-top: clamp(2.25rem, 5vw, 3.5rem);
}
.showcase-tabs {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 0.45rem;
  margin-bottom: 1.15rem;
}
.showcase-tab {
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--fg-muted);
  padding: 0.48rem 0.95rem;
  border-radius: 999px;
  font-size: 0.82rem;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.16s ease, background 0.16s ease, color 0.16s ease;
}
.showcase-tab:hover { border-color: var(--border-strong); color: var(--fg); }
.showcase-tab.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}
.app-window {
  border-radius: 18px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.app-chrome {
  height: 38px;
  padding: 0 1rem;
  display: flex;
  align-items: center;
  justify-content: space-between;
  border-bottom: 1px solid var(--border);
  background: var(--bg-card);
  font-size: 0.76rem;
  color: var(--fg-muted);
}
.traffic-dots {
  display: inline-flex;
  gap: 6px;
}
.traffic-dots span {
  width: 10px;
  height: 10px;
  border-radius: 999px;
  background: var(--border-strong);
}
.app-stage {
  position: relative;
  aspect-ratio: 16 / 9;
  background: #0b0d14;
  overflow: hidden;
}
.app-stage img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: top center;
  opacity: 0;
  transition: opacity 0.35s ease;
}
.app-stage img.active { opacity: 1; }
.app-caption {
  padding: 0.85rem 1.25rem;
  border-top: 1px solid var(--border);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.86rem;
  color: var(--fg-soft);
}

/* Sections */
.section {
  padding: clamp(3.25rem, 7vw, 5.5rem) 0;
  border-top: 1px solid var(--border);
}
.section-head {
  max-width: 680px;
  margin-bottom: clamp(1.75rem, 4vw, 2.75rem);
}
.section-kicker {
  font-size: 0.74rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.1em;
  color: var(--accent);
  margin-bottom: 0.5rem;
}
.section-head h2 {
  margin: 0;
  font-size: clamp(1.65rem, 3.6vw, 2.55rem);
  font-weight: 750;
  letter-spacing: -0.03em;
  line-height: 1.12;
}
.section-head p {
  margin: 0.75rem 0 0;
  color: var(--fg-muted);
  font-size: 1rem;
}

/* Feature Bento Grid */
.bento {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1rem;
}
.card {
  padding: 1.45rem;
  border-radius: 16px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  gap: 0.65rem;
  transition: border-color 0.18s ease, transform 0.18s ease;
}
.card:hover { border-color: var(--accent); transform: translateY(-2px); }
.card-ico {
  width: 38px;
  height: 38px;
  border-radius: 10px;
  background: var(--accent-soft);
  border: 1px solid rgba(122, 162, 247, 0.28);
  color: var(--accent);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 1.05rem;
}
.card h3 {
  margin: 0.15rem 0 0;
  font-size: 1.06rem;
  font-weight: 700;
  letter-spacing: -0.015em;
}
.card p {
  margin: 0;
  font-size: 0.89rem;
  color: var(--fg-muted);
  line-height: 1.55;
}
.card-tags {
  margin-top: auto;
  padding-top: 0.5rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}
.tag {
  font-size: 0.72rem;
  padding: 0.16rem 0.52rem;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--fg-muted);
}

/* Architecture Flow */
.arch-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1rem;
}
.arch-step {
  padding: 1.45rem;
  border-radius: 16px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  position: relative;
}
.arch-num {
  font-size: 0.74rem;
  font-weight: 700;
  color: var(--accent);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  margin-bottom: 0.45rem;
}
.arch-step h3 { margin: 0 0 0.45rem; font-size: 1.05rem; }
.arch-step p { margin: 0; font-size: 0.88rem; color: var(--fg-muted); }

/* Comparison Table */
.compare-wrap {
  border-radius: 16px;
  border: 1px solid var(--border);
  background: var(--bg-card);
  overflow-x: auto;
}
table.compare {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.88rem;
  min-width: 600px;
}
table.compare th, table.compare td {
  padding: 0.9rem 1.15rem;
  text-align: left;
  border-bottom: 1px solid var(--border);
}
table.compare tr:last-child td { border-bottom: 0; }
table.compare th {
  font-size: 0.76rem;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--fg-muted);
}
table.compare th.mm-col, table.compare td.mm-col {
  background: var(--accent-soft);
  color: var(--fg);
  font-weight: 600;
}
.chk { color: var(--ok); font-weight: 700; }

/* Open Source Quickstart CTA */
.cta-box {
  padding: clamp(1.75rem, 4vw, 3rem);
  border-radius: 20px;
  border: 1px solid var(--border-strong);
  background: linear-gradient(135deg, var(--accent-soft) 0%, var(--bg-card) 55%);
  display: grid;
  grid-template-columns: 1.15fr 1fr;
  gap: 2rem;
  align-items: center;
}
.cta-box h2 {
  margin: 0;
  font-size: clamp(1.5rem, 3vw, 2.2rem);
  letter-spacing: -0.03em;
  line-height: 1.15;
}
.cta-box p {
  margin: 0.75rem 0 1.35rem;
  color: var(--fg-muted);
  font-size: 0.95rem;
}
.terminal {
  border-radius: 14px;
  border: 1px solid var(--border-strong);
  background: #0b0e16;
  color: #dce5ff;
  overflow: hidden;
  font-size: 0.8rem;
}
.term-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.55rem 0.9rem;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
  color: #8b96b4;
  font-size: 0.72rem;
}
.term-copy {
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(255, 255, 255, 0.06);
  color: #eef2ff;
  border-radius: 6px;
  padding: 0.2rem 0.55rem;
  font-size: 0.72rem;
  cursor: pointer;
}
.term-copy:hover { border-color: #7aa2f7; }
.term-body {
  padding: 0.95rem 1.05rem;
  overflow-x: auto;
  line-height: 1.65;
}
.term-body .p { color: #7aa2f7; user-select: none; }

/* Footer */
.footer {
  border-top: 1px solid var(--border);
  padding: 2rem 0 2.75rem;
  font-size: 0.82rem;
  color: var(--fg-muted);
}
.footer-inner {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
}
.footer-links {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 1.25rem;
}
.footer-links a:hover { color: var(--fg); }

@media (max-width: 960px) {
  .bento, .arch-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .cta-box { grid-template-columns: 1fr; }
  .nav-links { display: none; }
}
@media (max-width: 600px) {
  .bento, .arch-grid { grid-template-columns: 1fr; }
  .btn .btn-hide-sm { display: none; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: 0.01ms !important; }
}
"""


def render_public_home_html(
    *,
    public_origin: str = "https://mirrormere.app",
    github_url: str = GITHUB_REPO_URL,
) -> str:
    """Render the self-contained Mirrormere public product homepage."""
    origin = public_origin.rstrip("/")
    safe_github = html.escape(github_url, quote=True)
    safe_og_url = html.escape(origin, quote=True)
    safe_og_img = html.escape(f"{origin}/site/screenshots/01-timeline-grid.png", quote=True)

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
  <style>{_HOME_CSS}</style>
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
          <button class="showcase-tab active" type="button" role="tab" aria-selected="true" data-slide="0">6K Timeline &amp; Culling</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="1">OKLab Darkroom &amp; AI Edits</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="2">Interactive Photo Map</button>
          <button class="showcase-tab" type="button" role="tab" aria-selected="false" data-slide="3">Print-Ready Photo Books</button>
        </div>

        <div class="app-window">
          <div class="app-chrome">
            <div class="traffic-dots"><span></span><span></span><span></span></div>
            <div id="showcase-url" class="mono">mirrormere &mdash; Timeline Grid (6K HiDPI)</div>
            <div class="mono">SQLite WAL + libvips</div>
          </div>
          <div class="app-stage">
            <img class="active" src="/site/screenshots/01-timeline-grid.png" alt="Mirrormere 6K virtualized timeline grid" decoding="async" fetchpriority="high">
            <img src="/site/screenshots/02-loupe-editor.png" alt="Mirrormere Loupe OKLab darkroom editor with selective masks" loading="lazy" decoding="async">
            <img src="/site/screenshots/03-world-map.png" alt="Mirrormere interactive world map with photo clusters" loading="lazy" decoding="async">
            <img src="/site/screenshots/04-photobook-builder.png" alt="Mirrormere print-ready photo book builder" loading="lazy" decoding="async">
          </div>
          <div class="app-caption">
            <span id="showcase-caption">Virtualized 60fps timeline with star badges, folder browser, Compare Selected (1&times;&ndash;8&times; synced zoom), and unified Clean Up hub.</span>
            <span class="mono" style="font-size:0.76rem;color:var(--fg-muted);">Built for Linux, macOS, Windows &amp; Android</span>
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
        <p>Zero database daemons, zero mandatory cloud uploads, and obsessive attention to visual craft and speed.</p>
      </div>

      <div class="bento">
        <article class="card">
          <div class="card-ico">&#9889;</div>
          <h3>Editorial Public Share Galleries</h3>
          <p>Publish stunning, zero-crop justified &amp; magazine-stream albums with scrolling hero reels, 0ms pre-decoded lightbox, QR &amp; native share sheets, Range-streamed video, Guest Favorites, and 1-click ZIP downloads.</p>
          <div class="card-tags">
            <span class="tag">OCI + Cloudflare CDN</span>
            <span class="tag">Custom /s/ Slugs</span>
            <span class="tag">Instant Revoke</span>
          </div>
        </article>

        <article class="card">
          <div class="card-ico">&#127912;</div>
          <h3>Non-Destructive OKLab Darkroom</h3>
          <p>Develop RAW &amp; JPEG non-destructively with skin-protected 32&sup3; OKLab film looks, .cube LUTs, 64-bin luminance histogram, zero-LLM Auto Enhance, local CPU selective masks, and opt-in 4K Nano Banana 3 cleanup.</p>
          <div class="card-tags">
            <span class="tag">OKLab Film Looks</span>
            <span class="tag">XMP Sidecars</span>
            <span class="tag">Before / After</span>
          </div>
        </article>

        <article class="card">
          <div class="card-ico">&#128269;</div>
          <h3>0-VRAM Private AI Search &amp; People</h3>
          <p>Reciprocal Rank Fusion combines FTS5 keywords, 384-d text, 512-d CLIP visual embeddings (Find Similar), RapidOCR, Whisper video transcripts, and InsightFace people &amp; pets clustering strictly on local CPU.</p>
          <div class="card-tags">
            <span class="tag">CLIP + bge-small</span>
            <span class="tag">Blink Culling</span>
            <span class="tag">100% Offline</span>
          </div>
        </article>

        <article class="card">
          <div class="card-ico">&#127758;</div>
          <h3>AI GPS Studio &amp; Offline Maps</h3>
          <p>Explore geotagged memories on key-free locally cached Dark, Streets, Satellite, and Terrain maps with R-Tree clustering, Phone Time-Sync, CLIP visual GPS clues, and batched ExifTool metadata writing.</p>
          <div class="card-tags">
            <span class="tag">SQLite R-Tree</span>
            <span class="tag">Offline GeoNames</span>
            <span class="tag">ExifTool</span>
          </div>
        </article>

        <article class="card">
          <div class="card-ico">&#128241;</div>
          <h3>Native Kotlin + Compose Android App</h3>
          <p>Lightweight ~9 MB signed Android companion with Media3 ExoPlayer video, interactive tile maps, Ask Mirrormere AI, 4K Nano Banana edits, Phone Inbox filing, and strictly opt-in background camera sync.</p>
          <div class="card-tags">
            <span class="tag">Android 9&ndash;15</span>
            <span class="tag">Biometric Lock</span>
            <span class="tag">Device Tokens</span>
          </div>
        </article>

        <article class="card">
          <div class="card-ico">&#128214;</div>
          <h3>Print-Ready Photo Books &amp; Clean Up</h3>
          <p>Compose coffee-table books with 6 physical mm spread templates, Color Harmony palettes, &lt;240 DPI warnings, and Print Lab presets (Blurb, Saal Digital, WhiteWall), alongside a unified blur &amp; duplicate triage hub.</p>
          <div class="card-tags">
            <span class="tag">300-DPI PDF/JPEG</span>
            <span class="tag">Clean Up Hub</span>
            <span class="tag">Vim Shortcuts</span>
          </div>
        </article>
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
          <div style="display:flex;flex-wrap:wrap;gap:0.65rem;">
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
      <div style="display:inline-flex;align-items:center;gap:0.55rem;">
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

  <script>
  (() => {{
    // Light / Dark theme toggle
    const themeBtn = document.getElementById("theme-toggle");
    const saved = localStorage.getItem("mm_home_theme");
    if (saved === "light" || saved === "dark") {{
      document.documentElement.setAttribute("data-theme", saved);
    }}
    if (themeBtn) {{
      themeBtn.addEventListener("click", () => {{
        const next = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
        document.documentElement.setAttribute("data-theme", next);
        try {{ localStorage.setItem("mm_home_theme", next); }} catch (_) {{}}
      }});
    }}

    // Interactive product screenshot tabs
    const tabs = Array.from(document.querySelectorAll(".showcase-tab"));
    const imgs = Array.from(document.querySelectorAll(".app-stage img"));
    const urlEl = document.getElementById("showcase-url");
    const capEl = document.getElementById("showcase-caption");
    const META = [
      {{
        url: "mirrormere — Timeline Grid (6K HiDPI)",
        cap: "Virtualized 60fps timeline with star badges, folder browser, Compare Selected (1×–8× synced zoom), and unified Clean Up hub."
      }},
      {{
        url: "mirrormere — OKLab Darkroom & Selective Masks",
        cap: "Non-destructive OKLab procedural film looks, 64-bin luminance histogram, zero-LLM Auto Enhance, local CPU masks, and 4K Nano Banana 3 edits."
      }},
      {{
        url: "mirrormere — Interactive World Photo Map",
        cap: "Key-free locally cached Dark, Streets, Satellite, and Terrain maps powered by SQLite R-Tree clustering and AI GPS Tagging Studio."
      }},
      {{
        url: "mirrormere — Print-Ready Photo Book Builder",
        cap: "Coffee-table spread templates with live Color Harmony palettes, <240 DPI print warnings, and Blurb / Saal Digital / WhiteWall presets."
      }}
    ];
    tabs.forEach((tab) => {{
      tab.addEventListener("click", () => {{
        const idx = Number(tab.dataset.slide || 0);
        tabs.forEach((t, i) => {{
          t.classList.toggle("active", i === idx);
          t.setAttribute("aria-selected", String(i === idx));
        }});
        imgs.forEach((im, i) => im.classList.toggle("active", i === idx));
        if (META[idx]) {{
          if (urlEl) urlEl.textContent = META[idx].url;
          if (capEl) capEl.textContent = META[idx].cap;
        }}
      }});
    }});

    // Copy quickstart command
    const copyBtn = document.getElementById("copy-cmd");
    if (copyBtn) {{
      copyBtn.addEventListener("click", async () => {{
        const cmd = [
          "git clone {github_url}.git",
          "cd mirrormere && uv sync --python 3.12",
          "cd frontend && pnpm install && pnpm build && cd ..",
          "uv run mirrormere open"
        ].join("\\n");
        try {{
          await navigator.clipboard.writeText(cmd);
          copyBtn.textContent = "Copied!";
          setTimeout(() => {{ copyBtn.textContent = "Copy"; }}, 1800);
        }} catch (_) {{}}
      }});
    }}
  }})();
  </script>
</body>
</html>
"""
