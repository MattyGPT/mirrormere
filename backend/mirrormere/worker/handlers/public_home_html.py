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
  aspect-ratio: 16 / 10;
  background: #0b0d14;
  overflow: hidden;
  cursor: zoom-in;
}
.app-stage img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center;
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
  text-align: left;
  width: 100%;
  cursor: pointer;
  position: relative;
  overflow: hidden;
  transition: border-color 0.18s ease, transform 0.18s ease, box-shadow 0.18s ease, background 0.18s ease;
}
.card:hover,
.card:focus-visible {
  border-color: var(--accent);
  transform: translateY(-3px);
  box-shadow: 0 18px 42px rgba(0, 0, 0, 0.28);
  outline: none;
}
.card-thumb {
  width: 100%;
  aspect-ratio: 16 / 10;
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid var(--border);
  background: #0b0d14;
  margin-bottom: 0.2rem;
}
.card-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  transition: transform 0.35s ease;
}
.card:hover .card-thumb img { transform: scale(1.03); }
.card-head {
  display: flex;
  align-items: center;
  gap: 0.65rem;
}
.card-ico {
  width: 34px;
  height: 34px;
  flex-shrink: 0;
  border-radius: 9px;
  background: var(--accent-soft);
  border: 1px solid rgba(122, 162, 247, 0.28);
  color: var(--accent);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.98rem;
}
.card h3 {
  margin: 0;
  font-size: 1.04rem;
  font-weight: 700;
  letter-spacing: -0.015em;
}
.card p {
  margin: 0;
  font-size: 0.87rem;
  color: var(--fg-muted);
  line-height: 1.55;
}
.card-tags {
  margin-top: auto;
  padding-top: 0.45rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}
.card-cta {
  margin-top: 0.35rem;
  padding-top: 0.7rem;
  border-top: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 0.8rem;
  font-weight: 600;
  color: var(--accent);
}
.card-cta .arrow { transition: transform 0.16s ease; }
.card:hover .card-cta .arrow { transform: translateX(4px); }

/* Feature Detail & Screenshot Showcase Modal */
.fmodal {
  position: fixed;
  inset: 0;
  z-index: 120;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: clamp(0.75rem, 2.5vw, 1.75rem);
  background: rgba(6, 8, 14, 0.82);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.2s ease;
}
.fmodal.open { opacity: 1; pointer-events: auto; }
.fmodal-card {
  width: 100%;
  max-width: 1120px;
  max-height: 92vh;
  overflow-y: auto;
  border-radius: 20px;
  border: 1px solid var(--border-strong);
  background: var(--bg-surface);
  box-shadow: 0 36px 96px rgba(0, 0, 0, 0.65);
  display: flex;
  flex-direction: column;
}
.fmodal-top {
  padding: 1rem 1.35rem;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--bg-surface);
}
.fmodal-title-wrap {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  min-width: 0;
}
.fmodal-kicker {
  font-size: 0.7rem;
  font-weight: 700;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  color: var(--accent);
}
.fmodal-title {
  margin: 0.1rem 0 0;
  font-size: clamp(1.05rem, 2vw, 1.32rem);
  font-weight: 750;
  letter-spacing: -0.02em;
}
.fmodal-body {
  padding: 1.35rem;
  display: grid;
  grid-template-columns: minmax(0, 1.65fr) minmax(260px, 1fr);
  gap: 1.4rem;
  align-items: start;
}
.fmodal-visual {
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
}
.fmodal-shot-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.fmodal-shot-tab {
  border: 1px solid var(--border);
  background: var(--bg-card);
  color: var(--fg-muted);
  padding: 0.34rem 0.78rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
}
.fmodal-shot-tab.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}
.fmodal-img-frame {
  border-radius: 14px;
  overflow: hidden;
  border: 1px solid var(--border-strong);
  background: #0b0d14;
  aspect-ratio: 16 / 10;
}
.fmodal-img-frame img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.fmodal-shot-cap {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.82rem;
  color: var(--fg-muted);
}
.fmodal-shot-cap a {
  color: var(--accent);
  font-weight: 600;
}
.fmodal-shot-cap a:hover { text-decoration: underline; }
.fmodal-details {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
}
.fmodal-lead {
  margin: 0;
  font-size: 0.92rem;
  color: var(--fg-soft);
  line-height: 1.6;
}
.fmodal-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
}
.fmodal-list li {
  display: flex;
  align-items: flex-start;
  gap: 0.55rem;
  font-size: 0.86rem;
  color: var(--fg-soft);
  line-height: 1.48;
}
.fmodal-list li::before {
  content: "\2713";
  color: var(--ok);
  font-weight: 700;
  flex-shrink: 0;
  margin-top: 0.02rem;
}
.fmodal-foot {
  padding: 0.9rem 1.35rem;
  border-top: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  background: var(--bg-card);
}
@media (max-width: 900px) {
  .fmodal-body { grid-template-columns: 1fr; }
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
    safe_og_img = html.escape(f"{origin}/site/screenshots/01-timeline-grid.png?v=2", quote=True)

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
            <span class="mono" style="font-size:0.76rem;color:var(--fg-muted);">Click any feature card below for full screenshots &amp; details</span>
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
          <div id="fmodal-tags" class="card-tags" style="margin-top:0.25rem;padding-top:0;"></div>
        </div>
      </div>
      <div class="fmodal-foot">
        <button id="fmodal-prev" type="button" class="btn">&larr; Previous Feature</button>
        <span id="fmodal-counter" class="mono" style="font-size:0.78rem;color:var(--fg-muted);">1 / 6</span>
        <button id="fmodal-next" type="button" class="btn">Next Feature &rarr;</button>
      </div>
    </div>
  </div>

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

    // Interactive product screenshot tabs (8 full-frame HiDPI showcase captures)
    const tabs = Array.from(document.querySelectorAll(".showcase-tab"));
    const imgs = Array.from(document.querySelectorAll(".app-stage img"));
    const urlEl = document.getElementById("showcase-url");
    const capEl = document.getElementById("showcase-caption");
    const META = [
      {{
        url: "mirrormere — Timeline Grid (6K HiDPI)",
        cap: "Virtualized 60fps timeline with golden star badges, folder browser, Year/Month date scrubber, Compare Selected, and unified Clean Up hub.",
        feature: "ai-search"
      }},
      {{
        url: "mirrormere.app/s/autumn-horizons — OCI Edge Share Gallery",
        cap: "Scrolling Ken Burns hero cover reel, zero-crop justified grid & Editorial Magazine Stream toggle, Guest Favorites, and 1-click ZIP downloads.",
        feature: "sharing"
      }},
      {{
        url: "mirrormere.app/s/autumn-horizons#photo — Lightbox & Share Sheet",
        cap: "0ms pre-decoded fullscreen lightbox with ambient color glow, filmstrip, #photo deep links, native share, and instant scannable QR codes.",
        feature: "sharing"
      }},
      {{
        url: "mirrormere — OKLab Darkroom & Selective Masks",
        cap: "Non-destructive OKLab procedural film looks, 64-bin luminance histogram, zero-LLM Auto Enhance, local CPU masks, and 4K Nano Banana 3 edits.",
        feature: "darkroom"
      }},
      {{
        url: "mirrormere — Hybrid AI Search Command Bar (/)",
        cap: "Sub-2ms Reciprocal Rank Fusion uniting FTS5 keywords, 384-d text & 512-d CLIP visual search, EXIF filters, quality gates, and Smart Collections.",
        feature: "ai-search"
      }},
      {{
        url: "mirrormere — Interactive World Photo Map",
        cap: "Key-free locally cached Dark, Streets, Satellite, and Terrain maps powered by SQLite R-Tree clustering and the AI GPS Tagging Studio.",
        feature: "maps"
      }},
      {{
        url: "mirrormere — Print-Ready Photo Book Builder",
        cap: "Coffee-table spread templates with live Color Harmony palettes, <240 DPI print warnings, and Blurb / Saal Digital / WhiteWall presets.",
        feature: "books"
      }},
      {{
        url: "mirrormere — Mobile PWA & Native Android Companion",
        cap: "Touch-first mobile library, responsive editorial public share galleries, and instant QR & native OS share sheets — zero app required for guests.",
        feature: "mobile"
      }}
    ];
    let currentSlide = 0;
    tabs.forEach((tab) => {{
      tab.addEventListener("click", () => {{
        const idx = Number(tab.dataset.slide || 0);
        currentSlide = idx;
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

    // Feature Detail & Screenshot Showcase Modal
    const FEATURES = [
      {{
        id: "sharing",
        ico: "⚡",
        kicker: "Direct OCI Edge + Cloudflare CDN",
        title: "Editorial Public Share Galleries",
        lead: "Publish magazine-grade photo & video albums straight to your own OCI edge server with zero guest sign-in nags, zero aggressive recompression, and instant 410 revocation.",
        bullets: [
          "Scrolling Ken Burns hero cover reel with play/pause & indicator pills, plus custom hero cover selection and 3 editorial themes (Obsidian, Editorial Paper, Cinema).",
          "Zero-crop Justified Aspect-Ratio Grid & Editorial Magazine Stream toggle, paired with a 0ms pre-decoded fullscreen lightbox, ambient color glow, and Range-streamed faststart MP4 video.",
          "In-page Share Sheet on every album and photo with #photo=ID deep links, scannable inline SVG QR codes, native Web Share / file share, SMS, WhatsApp, and Email.",
          "Guest Favorites (hearts) with optional voter names plus 1-click Download All (.zip) and Download My Favorites (.zip) — with GPS & EXIF stripped by default."
        ],
        tags: ["OCI Edge", "Cloudflare CDN", "Tiered 2560w WebP", "QR Share Sheet", "Guest Favorites", "Instant Revoke"],
        shots: [
          {{
            label: "Gallery & Scrolling Hero Reel",
            src: "/site/screenshots/05-share-gallery.png?v=2",
            cap: "Scrolling hero cover reel, Grid / Editorial toggle, Guest Favorites filter, and zero-crop justified masonry."
          }},
          {{
            label: "Lightbox & QR Share Sheet",
            src: "/site/screenshots/06-share-sheet-lightbox.png?v=2",
            cap: "Ambient-glow lightbox with filmstrip and in-page Share Sheet offering deep links, SMS/WhatsApp/Email, and instant QR scan."
          }}
        ]
      }},
      {{
        id: "darkroom",
        ico: "🎨",
        kicker: "Non-Destructive Parametric Engine",
        title: "Non-Destructive OKLab Darkroom",
        lead: "Develop RAW and JPEG photos with film-grade color science while your original files remain strictly untouched (O_RDONLY) on disk.",
        bullets: [
          "8 skin-protected 32\u00B3 OKLab procedural Film Looks with gamut projection, plus custom .cube 3D LUT import and highlight-rolloff tone curves.",
          "Live 64-bin Luminance Histogram, zero-LLM closed-loop Auto Enhance, and locally learned 'Apply My Style' with per-slider locks.",
          "On-demand 0-VRAM local CPU Selective Masks (Subject, Sky, Background) and opt-in 4K Nano Banana 3 distraction cleanup with interactive Before / After split slider.",
          "Full lossless edit history stored in SQLite + optional XMP sidecar export, safe Replace Original (HDR/depth-safe), and press-and-hold Original peek."
        ],
        tags: ["32\u00B3 OKLab LUTs", "64-Bin Histogram", "0-VRAM Masks", "XMP Sidecars", "Before / After"],
        shots: [
          {{
            label: "OKLab Darkroom & Histogram",
            src: "/site/screenshots/02-loupe-editor.png?v=2",
            cap: "Loupe view with Edit drawer open: 64-bin Luminance Histogram, OKLab Film Looks, tone sliders, and Auto Enhance."
          }},
          {{
            label: "6K Virtualized Culling Grid",
            src: "/site/screenshots/01-timeline-grid.png?v=2",
            cap: "Instant 60fps culling with golden star badges, green Pick flags, Year/Month scrubbing, and Compare Selected (1\u00D7\u20138\u00D7 synced zoom)."
          }}
        ]
      }},
      {{
        id: "ai-search",
        ico: "🔍",
        kicker: "100% Local CPU ONNX Pipeline",
        title: "0-VRAM Private AI Search & People",
        lead: "Search 130,000+ photos by natural language, visual similarity, faces, pets, or text inside images — entirely on local CPU with zero cloud uploads.",
        bullets: [
          "Sub-2ms Reciprocal Rank Fusion blending SQLite FTS5 keywords, 384-d bge-small text vectors, and 512-d CLIP visual embeddings (Find Similar).",
          "Instant faceted filtering by Country, City, Camera, Lens, Year Range, Media Type, Star Rating, Sharpness/Exposure quality gates, and auto-extracted tags.",
          "InsightFace people clustering with Eye Aspect Ratio (EAR) blink detection, Pets Re-ID, RapidOCR image text indexing, and faster-whisper video transcripts.",
          "Save any search query as a live auto-updating Smart Collection or open Ask Mirrormere conversational discovery."
        ],
        tags: ["CLIP + bge-small", "SQLite FTS5 + vec", "InsightFace + Blink", "RapidOCR", "0 MiB VRAM"],
        shots: [
          {{
            label: "Hybrid Search Command Bar",
            src: "/site/screenshots/07-hybrid-search.png?v=2",
            cap: "Smart / Keywords / Meaning modes with EXIF facets, quality gates, 96 live tags, and 1.7 ms Smart Search results."
          }},
          {{
            label: "6K Timeline & Smart Curation",
            src: "/site/screenshots/01-timeline-grid.png?v=2",
            cap: "Jump straight from Search or Smart Collections into the 60fps virtualized 6K timeline."
          }}
        ]
      }},
      {{
        id: "maps",
        ico: "🌎",
        kicker: "Geospatial Indexing & Tagging",
        title: "AI GPS Studio & Offline Maps",
        lead: "Explore decades of travel across continents on key-free locally cached tile maps, and rescue untagged camera photos with AI-assisted GPS workflows.",
        bullets: [
          "5 key-free locally proxied and cached map styles (Dark, Streets, Satellite, Terrain, and fully Offline vector/GeoNames fallback) with SQLite R-Tree clustering.",
          "Instant bounding-box viewport queries and Select Area lasso filtering across tens of thousands of geotagged photos.",
          "Dedicated Needs GPS studio combining Phone Time-Sync interpolation, CLIP visual location clues, Saved Places, and Capture Date timezone fixes.",
          "Safe batched background ExifTool writing so corrected coordinates and dates persist directly in standard EXIF/XMP metadata."
        ],
        tags: ["SQLite R-Tree", "5 Map Styles", "Offline GeoNames", "CLIP GPS Clues", "Batched ExifTool"],
        shots: [
          {{
            label: "Interactive World Photo Map",
            src: "/site/screenshots/03-world-map.png?v=2",
            cap: "Dark world map with R-Tree circular photo clusters spanning North America, Patagonia, Europe, Morocco, and Japan."
          }}
        ]
      }},
      {{
        id: "mobile",
        ico: "📱",
        kicker: "Anywhere Access & Android Companion",
        title: "Mobile PWA & Native Android App",
        lead: "Take your entire library and editorial share galleries everywhere — via our lightweight ~9 MB native Kotlin + Compose Android app or responsive mobile web.",
        bullets: [
          "Native Android 9\u201315 companion with Media3 ExoPlayer video, interactive tile maps, Ask Mirrormere AI, 4K Nano Banana edits, and biometric lock.",
          "Strictly opt-in background camera upload into the dedicated Phone Inbox with event grouping and AI-suggested folder filing.",
          "Passkey (WebAuthn) and TOTP MFA remote access over Tailscale WireGuard + Cloudflare Tunnel with zero open home firewall ports.",
          "Public Share Galleries feel native on iOS and Android browsers: swipe lightbox, pinch-zoom, QR codes, and one-tap OS Share Sheet."
        ],
        tags: ["Kotlin + Compose", "~9 MB APK", "Passkeys + TOTP", "Phone Inbox", "Touch Swipe"],
        shots: [
          {{
            label: "Mobile Library, Gallery & QR Sheet",
            src: "/site/screenshots/08-mobile-companion.png?v=2",
            cap: "Side-by-side mobile views: Touch Timeline, Editorial Public Share Gallery, and Mobile In-Page Share Sheet with QR."
          }},
          {{
            label: "Desktop & Tablet Share Gallery",
            src: "/site/screenshots/05-share-gallery.png?v=2",
            cap: "Responsive editorial gallery layout scales seamlessly from phones to 6K displays."
          }}
        ]
      }},
      {{
        id: "books",
        ico: "📖",
        kicker: "Physical Print Craft & Library Hygiene",
        title: "Print-Ready Photo Books & Clean Up",
        lead: "Turn your favorite trips into archival coffee-table books with real millimeter bleed geometry, while keeping your catalog spotless with unified blur & duplicate triage.",
        bullets: [
          "6 physical-millimeter spread templates (Cover, 1-Photo Full Bleed, 2-Photo Asymmetric, 2-Photo Split, 4-Photo Grid, Editorial Essay) with Narrative Arc outlining.",
          "Automatic Color Harmony Palette extraction per spread and live <240 DPI resolution preflight warnings before export.",
          "One-click Print Lab Presets for Blurb, Saal Digital, WhiteWall, and Artifact Uprising exporting print-ready 300-DPI PDF and spread JPEGs.",
          "Unified Clean Up & Duplicates hub catches exact/perceptual duplicates, blurry or overexposed frames, and screenshots with safe desktop Trash."
        ],
        tags: ["300-DPI PDF/JPEG", "Blurb / Saal / WhiteWall", "Color Harmony", "DPI Preflight", "Clean Up Hub"],
        shots: [
          {{
            label: "Photo Book Spread Composer",
            src: "/site/screenshots/04-photobook-builder.png?v=2",
            cap: "Multi-photo spread composer with Narrative Arc, live Color Harmony Palette, and Blurb Print Lab preset."
          }},
          {{
            label: "Fast Culling & Star Ratings",
            src: "/site/screenshots/01-timeline-grid.png?v=2",
            cap: "Rapidly pick and 5-star candidate frames before pulling them straight into a Photo Book."
          }}
        ]
      }}
    ];

    const modal = document.getElementById("feature-modal");
    const mIco = document.getElementById("fmodal-ico");
    const mKicker = document.getElementById("fmodal-kicker");
    const mTitle = document.getElementById("fmodal-title");
    const mTabs = document.getElementById("fmodal-shot-tabs");
    const mImg = document.getElementById("fmodal-img");
    const mCap = document.getElementById("fmodal-shot-caption");
    const mRaw = document.getElementById("fmodal-raw-link");
    const mLead = document.getElementById("fmodal-lead");
    const mList = document.getElementById("fmodal-list");
    const mTags = document.getElementById("fmodal-tags");
    const mCounter = document.getElementById("fmodal-counter");
    const mClose = document.getElementById("fmodal-close");
    const mPrev = document.getElementById("fmodal-prev");
    const mNext = document.getElementById("fmodal-next");

    let activeFeatIdx = 0;

    function renderShot(feat, shotIdx) {{
      const s = feat.shots[shotIdx] || feat.shots[0];
      if (!s) return;
      mImg.src = s.src;
      mImg.alt = feat.title + " — " + s.label;
      mCap.textContent = s.cap;
      mRaw.href = s.src;
      Array.from(mTabs.children).forEach((btn, i) => {{
        btn.classList.toggle("active", i === shotIdx);
        btn.setAttribute("aria-selected", String(i === shotIdx));
      }});
    }}

    function openFeature(idx, shotIdx = 0) {{
      activeFeatIdx = (idx + FEATURES.length) % FEATURES.length;
      const feat = FEATURES[activeFeatIdx];
      mIco.textContent = feat.ico;
      mKicker.textContent = feat.kicker;
      mTitle.textContent = feat.title;
      mLead.textContent = feat.lead;
      mCounter.textContent = (activeFeatIdx + 1) + " / " + FEATURES.length;

      mList.innerHTML = "";
      feat.bullets.forEach((b) => {{
        const li = document.createElement("li");
        li.textContent = b;
        mList.appendChild(li);
      }});

      mTags.innerHTML = "";
      feat.tags.forEach((t) => {{
        const sp = document.createElement("span");
        sp.className = "tag";
        sp.textContent = t;
        mTags.appendChild(sp);
      }});

      mTabs.innerHTML = "";
      if (feat.shots.length > 1) {{
        mTabs.style.display = "flex";
        feat.shots.forEach((s, si) => {{
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "fmodal-shot-tab" + (si === shotIdx ? " active" : "");
          btn.setAttribute("role", "tab");
          btn.setAttribute("aria-selected", String(si === shotIdx));
          btn.textContent = s.label;
          btn.addEventListener("click", () => renderShot(feat, si));
          mTabs.appendChild(btn);
        }});
      }} else {{
        mTabs.style.display = "none";
      }}

      renderShot(feat, shotIdx);
      modal.classList.add("open");
      modal.setAttribute("aria-hidden", "false");
      document.body.style.overflow = "hidden";
    }}

    function closeFeature() {{
      modal.classList.remove("open");
      modal.setAttribute("aria-hidden", "true");
      document.body.style.overflow = "";
    }}

    document.querySelectorAll(".feature-card").forEach((card) => {{
      card.addEventListener("click", () => {{
        const id = card.getAttribute("data-feature");
        const idx = FEATURES.findIndex((f) => f.id === id);
        if (idx >= 0) openFeature(idx, 0);
      }});
    }});

    const stage = document.getElementById("showcase-stage");
    if (stage) {{
      stage.addEventListener("click", () => {{
        const meta = META[currentSlide];
        const idx = meta ? FEATURES.findIndex((f) => f.id === meta.feature) : 0;
        const shotIdx = currentSlide === 2 ? 1 : 0;
        openFeature(idx >= 0 ? idx : 0, shotIdx);
      }});
    }}

    if (mClose) mClose.addEventListener("click", closeFeature);
    if (mPrev) mPrev.addEventListener("click", () => openFeature(activeFeatIdx - 1, 0));
    if (mNext) mNext.addEventListener("click", () => openFeature(activeFeatIdx + 1, 0));
    if (modal) {{
      modal.addEventListener("click", (e) => {{
        if (e.target === modal) closeFeature();
      }});
    }}
    document.addEventListener("keydown", (e) => {{
      if (!modal || !modal.classList.contains("open")) return;
      if (e.key === "Escape") closeFeature();
      else if (e.key === "ArrowLeft") openFeature(activeFeatIdx - 1, 0);
      else if (e.key === "ArrowRight") openFeature(activeFeatIdx + 1, 0);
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
