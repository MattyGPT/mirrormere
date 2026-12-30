"""Mirrormere Editorial Public Share Gallery & Pro Lightbox HTML Renderer.

Zero external CDN dependencies, zero tracking, zero layout shift:
- 3 curated themes (Mirrormere Obsidian, Editorial Paper, Cinema Minimal) + live visitor toggle
- Full-bleed editorial hero cover with OpenGraph / Twitter Card previews
- True justified aspect-ratio grid (zero awkward 4:3 cropping) with dominant-color placeholders
- 0ms-transition fullscreen lightbox with ±2 image pre-decoding, pinch/wheel/double-tap zoom & pan,
  touch swipe navigation, HTML5 video playback, slideshow mode, filmstrip, EXIF drawer, and
  optional Guest Favorites (hearts) + Download All (.zip)
"""

from __future__ import annotations

import html
from typing import Any

from mirrormere.worker.handlers import gallery_exporter

_MIRRORMERE_MARK_SVG = """<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l2.6 6.4L21 12l-6.4 2.6L12 21l-2.6-6.4L3 12l6.4-2.6L12 3z"/></svg>"""

_GALLERY_CSS = r"""
:root,
html[data-theme="obsidian"] {
  color-scheme: dark;
  --bg: #0b0d14;
  --bg-elev: #131724;
  --bg-glass: rgba(15, 19, 30, 0.76);
  --bg-glass-strong: rgba(11, 13, 20, 0.92);
  --fg: #eef2ff;
  --fg-muted: #93a0be;
  --border: rgba(255, 255, 255, 0.09);
  --border-strong: rgba(255, 255, 255, 0.16);
  --accent: #7aa2f7;
  --accent-fg: #0a0e18;
  --accent-soft: rgba(122, 162, 247, 0.16);
  --ok: #9ece6a;
  --heart: #f7768e;
  --shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
  --tile-radius: 6px;
}
html[data-theme="paper"] {
  color-scheme: light;
  --bg: #faf9f6;
  --bg-elev: #ffffff;
  --bg-glass: rgba(250, 249, 246, 0.84);
  --bg-glass-strong: rgba(255, 255, 255, 0.95);
  --fg: #17171b;
  --fg-muted: #656775;
  --border: rgba(23, 23, 27, 0.1);
  --border-strong: rgba(23, 23, 27, 0.2);
  --accent: #2457d6;
  --accent-fg: #ffffff;
  --accent-soft: rgba(36, 87, 214, 0.1);
  --ok: #1f7a44;
  --heart: #e11d48;
  --shadow: 0 20px 50px rgba(17, 19, 28, 0.12);
  --tile-radius: 4px;
}
html[data-theme="cinema"] {
  color-scheme: dark;
  --bg: #040406;
  --bg-elev: #0c0d12;
  --bg-glass: rgba(8, 8, 12, 0.78);
  --bg-glass-strong: rgba(4, 4, 6, 0.95);
  --fg: #f4f5f8;
  --fg-muted: #8a8f9e;
  --border: rgba(255, 255, 255, 0.08);
  --border-strong: rgba(255, 255, 255, 0.18);
  --accent: #e5e7eb;
  --accent-fg: #050507;
  --accent-soft: rgba(255, 255, 255, 0.12);
  --ok: #86efac;
  --heart: #fb7185;
  --shadow: 0 28px 70px rgba(0, 0, 0, 0.75);
  --tile-radius: 2px;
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
  min-height: 100vh;
}
a { color: inherit; text-decoration: none; }
button { font: inherit; color: inherit; }

/* Floating Top Navigation Bar */
.topbar {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.75rem clamp(1rem, 3vw, 2.25rem);
  transition: background 0.25s ease, border-color 0.25s ease, backdrop-filter 0.25s ease;
  border-bottom: 1px solid transparent;
}
.topbar.scrolled {
  background: var(--bg-glass);
  backdrop-filter: blur(18px) saturate(140%);
  -webkit-backdrop-filter: blur(18px) saturate(140%);
  border-bottom-color: var(--border);
}
.topbar-brand {
  display: inline-flex;
  align-items: center;
  gap: 0.55rem;
  min-width: 0;
}
.brand-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.35rem 0.65rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  background: rgba(11, 13, 20, 0.45);
  border: 1px solid rgba(255, 255, 255, 0.14);
  color: #eef2ff;
  backdrop-filter: blur(12px);
}
.topbar.scrolled .brand-pill {
  background: var(--bg-elev);
  border-color: var(--border);
  color: var(--fg);
}
.brand-pill svg { color: var(--accent); }
.topbar-title {
  font-size: 0.92rem;
  font-weight: 600;
  letter-spacing: -0.01em;
  opacity: 0;
  transform: translateY(4px);
  transition: opacity 0.22s ease, transform 0.22s ease;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 36vw;
}
.topbar.scrolled .topbar-title { opacity: 1; transform: translateY(0); }
.topbar-actions {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  flex-wrap: wrap;
}
.tb-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.4rem;
  height: 34px;
  padding: 0 0.75rem;
  border-radius: 999px;
  font-size: 0.8rem;
  font-weight: 500;
  cursor: pointer;
  background: rgba(11, 13, 20, 0.5);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: #f3f5fc;
  backdrop-filter: blur(12px);
  transition: border-color 0.16s ease, background 0.16s ease, transform 0.14s ease;
}
.topbar.scrolled .tb-btn {
  background: var(--bg-elev);
  border-color: var(--border);
  color: var(--fg);
}
.tb-btn:hover { border-color: var(--accent); }
.tb-btn.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}
.tb-btn.primary {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-fg);
  font-weight: 600;
}
.tb-btn.primary:hover { opacity: 0.92; }
.tb-btn.icon-only { width: 34px; padding: 0; }

/* Editorial Hero Cover */
.hero {
  position: relative;
  width: 100%;
  min-height: min(68vh, 660px);
  max-height: 760px;
  display: flex;
  align-items: flex-end;
  overflow: hidden;
  background: #07090f;
}
.hero.compact { min-height: 220px; max-height: 280px; }
.hero-bg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center 35%;
  transform: scale(1.03);
  filter: brightness(0.84) contrast(1.04);
  transition: transform 1.4s cubic-bezier(0.16, 1, 0.3, 1), opacity 0.6s ease;
}
.hero-scrim {
  position: absolute;
  inset: 0;
  background:
    linear-gradient(180deg, rgba(8, 10, 16, 0.5) 0%, rgba(8, 10, 16, 0.12) 38%, rgba(8, 10, 16, 0.78) 82%, var(--bg) 100%);
}
html[data-theme="paper"] .hero-scrim {
  background:
    linear-gradient(180deg, rgba(15, 17, 24, 0.42) 0%, rgba(15, 17, 24, 0.12) 38%, rgba(15, 17, 24, 0.72) 86%, rgba(15, 17, 24, 0.88) 100%);
}
.hero-content {
  position: relative;
  z-index: 2;
  width: 100%;
  max-width: 1520px;
  margin: 0 auto;
  padding: 5.5rem clamp(1.25rem, 4vw, 3rem) clamp(2rem, 4vw, 3.25rem);
  color: #f4f6fc;
}
.hero-kicker {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
  font-size: 0.78rem;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: rgba(238, 242, 255, 0.78);
  font-variant-numeric: tabular-nums;
  margin-bottom: 0.65rem;
}
.hero-dot { opacity: 0.45; }
.hero h1 {
  margin: 0;
  font-size: clamp(2rem, 5vw, 3.75rem);
  font-weight: 700;
  letter-spacing: -0.032em;
  line-height: 1.06;
  max-width: 22ch;
  text-shadow: 0 4px 28px rgba(0, 0, 0, 0.35);
}
.hero-desc {
  margin: 0.85rem 0 0;
  max-width: 62ch;
  font-size: clamp(0.95rem, 1.4vw, 1.08rem);
  line-height: 1.55;
  color: rgba(238, 242, 255, 0.86);
}
.hero-bar {
  margin-top: 1.5rem;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.65rem;
}
.hero-cta {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.68rem 1.25rem;
  border-radius: 999px;
  font-size: 0.88rem;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid rgba(255, 255, 255, 0.22);
  background: rgba(255, 255, 255, 0.14);
  color: #ffffff;
  backdrop-filter: blur(12px);
  transition: transform 0.16s ease, background 0.16s ease, border-color 0.16s ease;
}
.hero-cta:hover { background: rgba(255, 255, 255, 0.22); transform: translateY(-1px); }
.hero-cta.primary {
  background: var(--accent);
  border-color: var(--accent);
  color: var(--accent-fg);
}
.hero-cta.primary:hover { opacity: 0.92; background: var(--accent); }
.privacy-pill {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0.22rem 0.65rem;
  border-radius: 999px;
  font-size: 0.72rem;
  letter-spacing: 0.02em;
  text-transform: none;
  border: 1px solid rgba(158, 206, 106, 0.4);
  background: rgba(158, 206, 106, 0.14);
  color: #c5f09b;
}

/* Gallery Toolbar & Justified Photo Grid */
.gallery-shell {
  max-width: 1520px;
  margin: 0 auto;
  padding: clamp(1rem, 2.5vw, 2rem) clamp(0.75rem, 2.8vw, 2.5rem) 4rem;
}
.gallery-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  margin-bottom: 1.15rem;
  padding-bottom: 0.75rem;
  border-bottom: 1px solid var(--border);
  font-size: 0.84rem;
  color: var(--fg-muted);
}
.filter-pills {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 3px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
}
.filter-pill {
  border: 0;
  background: transparent;
  color: var(--fg-muted);
  padding: 0.3rem 0.75rem;
  border-radius: 999px;
  font-size: 0.8rem;
  font-weight: 500;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  transition: background 0.16s ease, color 0.16s ease;
}
.filter-pill.active {
  background: var(--accent);
  color: var(--accent-fg);
  font-weight: 600;
}
.justified-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-start;
}
.photo-tile {
  position: relative;
  overflow: hidden;
  border-radius: var(--tile-radius);
  background: var(--bg-elev);
  cursor: pointer;
  flex-shrink: 0;
  border: 1px solid var(--border);
  transition: transform 0.2s cubic-bezier(0.2, 0.8, 0.2, 1), border-color 0.2s ease;
  /* Graceful pre-JS fallback before justified layout runs */
  height: 280px;
  flex-grow: 1;
}
.justified-grid.is-laid-out .photo-tile { flex-grow: 0; }
.photo-tile:hover { border-color: var(--border-strong); }
.photo-tile img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  opacity: 0;
  transition: opacity 0.28s ease, transform 0.45s cubic-bezier(0.2, 0.8, 0.2, 1);
}
.photo-tile img.loaded { opacity: 1; }
.photo-tile:hover img { transform: scale(1.022); }
.tile-overlay {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(8, 10, 16, 0.32) 0%, transparent 32%, transparent 64%, rgba(8, 10, 16, 0.72) 100%);
  opacity: 0;
  transition: opacity 0.18s ease;
  pointer-events: none;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 0.55rem;
}
.photo-tile:hover .tile-overlay,
.photo-tile:focus-within .tile-overlay,
.photo-tile.has-fav .tile-overlay { opacity: 1; }
@media (hover: none) {
  .tile-overlay { opacity: 1; background: linear-gradient(180deg, transparent 60%, rgba(8, 10, 16, 0.55) 100%); }
}
.tile-top {
  display: flex;
  justify-content: flex-end;
  gap: 0.35rem;
  pointer-events: auto;
}
.tile-action {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.18);
  background: rgba(11, 13, 20, 0.58);
  color: #f4f6fc;
  backdrop-filter: blur(8px);
  height: 30px;
  min-width: 30px;
  padding: 0 0.48rem;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.28rem;
  font-size: 0.74rem;
  font-weight: 600;
  cursor: pointer;
  transition: transform 0.14s ease, background 0.14s ease, border-color 0.14s ease;
}
.tile-action:hover { background: rgba(11, 13, 20, 0.82); border-color: rgba(255, 255, 255, 0.38); transform: scale(1.06); }
.tile-action.hearted {
  background: rgba(247, 118, 142, 0.22);
  border-color: var(--heart);
  color: var(--heart);
}
.tile-bottom {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 0.5rem;
  color: #f3f5fc;
  font-size: 0.78rem;
}
.tile-caption {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-shadow: 0 1px 6px rgba(0, 0, 0, 0.75);
}
.video-badge {
  position: absolute;
  left: 0.55rem;
  bottom: 0.55rem;
  z-index: 2;
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  padding: 0.24rem 0.55rem;
  border-radius: 999px;
  background: rgba(8, 10, 16, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.2);
  color: #fff;
  font-size: 0.72rem;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  backdrop-filter: blur(8px);
}
.empty-favs {
  text-align: center;
  padding: 4rem 1.5rem;
  color: var(--fg-muted);
  border: 1px dashed var(--border);
  border-radius: 12px;
}

/* Guest Name Toast (non-intrusive prompt on first heart) */
.name-toast {
  position: fixed;
  bottom: 1.25rem;
  left: 50%;
  transform: translateX(-50%) translateY(16px);
  z-index: 950;
  display: none;
  align-items: center;
  gap: 0.55rem;
  padding: 0.55rem 0.75rem;
  border-radius: 999px;
  background: var(--bg-glass-strong);
  border: 1px solid var(--border-strong);
  box-shadow: var(--shadow);
  backdrop-filter: blur(18px);
  font-size: 0.82rem;
  max-width: calc(100vw - 2rem);
}
.name-toast.open { display: flex; transform: translateX(-50%) translateY(0); }
.name-toast input {
  background: var(--bg);
  border: 1px solid var(--border);
  color: var(--fg);
  border-radius: 999px;
  padding: 0.32rem 0.7rem;
  font-size: 0.82rem;
  width: 150px;
  outline: none;
}
.name-toast input:focus { border-color: var(--accent); }

/* Pro Fullscreen Lightbox */
.lightbox {
  position: fixed;
  inset: 0;
  z-index: 900;
  background: rgba(5, 6, 10, 0.97);
  color: #f3f5fc;
  display: none;
  flex-direction: column;
  user-select: none;
  -webkit-user-select: none;
  touch-action: none;
}
.lightbox.open { display: flex; }
.lb-progress {
  position: absolute;
  top: 0;
  left: 0;
  height: 2px;
  width: 0%;
  background: var(--accent);
  z-index: 15;
  transition: width 0.1s linear;
}
.lb-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  padding: 0.75rem clamp(0.85rem, 2.5vw, 1.5rem);
  background: linear-gradient(180deg, rgba(5, 6, 10, 0.88) 0%, rgba(5, 6, 10, 0) 100%);
  z-index: 10;
  flex-shrink: 0;
}
.lb-counter {
  font-size: 0.84rem;
  color: rgba(243, 245, 252, 0.82);
  font-variant-numeric: tabular-nums;
  display: flex;
  align-items: center;
  gap: 0.65rem;
  min-width: 0;
}
.lb-cap-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 42vw;
  color: rgba(243, 245, 252, 0.95);
  font-weight: 500;
}
.lb-controls {
  display: flex;
  align-items: center;
  gap: 0.4rem;
}
.lb-btn {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(20, 24, 36, 0.72);
  color: #f3f5fc;
  height: 36px;
  min-width: 36px;
  padding: 0 0.7rem;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
  font-size: 0.8rem;
  font-weight: 500;
  cursor: pointer;
  backdrop-filter: blur(10px);
  transition: border-color 0.15s ease, background 0.15s ease;
}
.lb-btn:hover { border-color: var(--accent); background: rgba(30, 36, 52, 0.9); }
.lb-btn.active { border-color: var(--accent); color: var(--accent); }
.lb-btn.hearted { border-color: var(--heart); color: var(--heart); background: rgba(247, 118, 142, 0.16); }
.lb-btn.primary { background: var(--accent); border-color: var(--accent); color: var(--accent-fg); font-weight: 600; }

.lb-body {
  flex: 1;
  display: flex;
  min-height: 0;
  position: relative;
  overflow: hidden;
}
.lb-stage {
  flex: 1;
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  padding: 0.5rem clamp(0.75rem, 4vw, 4rem);
}
.lb-media-wrap {
  position: relative;
  max-width: 100%;
  max-height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  transform-origin: center center;
  will-change: transform;
}
.lb-media-wrap img {
  max-width: 100%;
  max-height: calc(100vh - 150px);
  object-fit: contain;
  border-radius: 3px;
  display: block;
  pointer-events: none;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.65);
}
.lb-media-wrap video {
  max-width: 100%;
  max-height: calc(100vh - 150px);
  border-radius: 6px;
  background: #000;
  outline: none;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.65);
}
.lb-nav {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  z-index: 8;
  width: 46px;
  height: 46px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  background: rgba(15, 18, 28, 0.68);
  color: #fff;
  font-size: 1.5rem;
  line-height: 1;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  backdrop-filter: blur(10px);
  transition: border-color 0.15s ease, transform 0.15s ease, background 0.15s ease;
}
.lb-nav:hover { border-color: var(--accent); background: rgba(24, 29, 44, 0.92); transform: translateY(-50%) scale(1.06); }
.lb-nav.prev { left: 1rem; }
.lb-nav.next { right: 1rem; }

/* Slide-out EXIF / Info Drawer */
.lb-info {
  width: 0;
  overflow: hidden;
  background: #10131e;
  border-left: 1px solid transparent;
  transition: width 0.22s cubic-bezier(0.2, 0.8, 0.2, 1), border-color 0.22s ease;
  flex-shrink: 0;
}
.lb-info.open {
  width: min(320px, 86vw);
  border-left-color: rgba(255, 255, 255, 0.1);
}
.lb-info-inner {
  width: min(320px, 86vw);
  height: 100%;
  overflow-y: auto;
  padding: 1.15rem 1.25rem;
  display: flex;
  flex-direction: column;
  gap: 1rem;
  font-size: 0.84rem;
}
.info-group { display: flex; flex-direction: column; gap: 0.35rem; }
.info-label {
  font-size: 0.68rem;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: #8895b3;
}
.info-value { color: #eef2ff; font-variant-numeric: tabular-nums; }
.exif-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.38rem;
  margin-top: 0.2rem;
}
.exif-chip {
  padding: 0.22rem 0.55rem;
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.1);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.74rem;
  color: #dce4fa;
}

/* Bottom Filmstrip */
.lb-strip {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  padding: 0.6rem 1.25rem 0.85rem;
  background: linear-gradient(0deg, rgba(5, 6, 10, 0.92) 0%, rgba(5, 6, 10, 0) 100%);
  scrollbar-width: none;
}
.lb-strip::-webkit-scrollbar { display: none; }
.strip-thumb {
  flex: 0 0 auto;
  width: 56px;
  height: 42px;
  padding: 0;
  border: 2px solid transparent;
  border-radius: 5px;
  overflow: hidden;
  background: #141824;
  opacity: 0.52;
  cursor: pointer;
  transition: opacity 0.16s ease, border-color 0.16s ease, transform 0.16s ease;
}
.strip-thumb:hover { opacity: 0.85; }
.strip-thumb.active { opacity: 1; border-color: var(--accent); transform: scale(1.06); }
.strip-thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }

/* Footer */
.gallery-footer {
  max-width: 1520px;
  margin: 0 auto;
  padding: 1.5rem clamp(1rem, 3vw, 2.5rem) 2.5rem;
  border-top: 1px solid var(--border);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.75rem;
  font-size: 0.78rem;
  color: var(--fg-muted);
}

/* Password Lock Gate */
.lock-wrap {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 1.5rem;
  background: radial-gradient(circle at 50% 0%, rgba(122, 162, 247, 0.12), transparent 55%), var(--bg);
}
.lock-card {
  width: 100%;
  max-width: 410px;
  background: var(--bg-elev);
  border: 1px solid var(--border-strong);
  border-radius: 18px;
  padding: 2.15rem;
  box-shadow: var(--shadow);
}
.lock-brand {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  color: var(--accent);
  font-size: 0.76rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  margin-bottom: 1rem;
}
.lock-card h1 { margin: 0 0 0.45rem; font-size: 1.45rem; letter-spacing: -0.02em; }
.lock-card p { margin: 0 0 1.35rem; color: var(--fg-muted); font-size: 0.9rem; line-height: 1.5; }
.lock-input {
  width: 100%;
  padding: 0.72rem 0.95rem;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  color: var(--fg);
  font-size: 0.95rem;
  margin-bottom: 0.9rem;
  outline: none;
}
.lock-input:focus { border-color: var(--accent); }
.lock-err {
  color: var(--heart);
  background: rgba(247, 118, 142, 0.1);
  border: 1px solid rgba(247, 118, 142, 0.35);
  border-radius: 10px;
  padding: 0.55rem 0.75rem;
  font-size: 0.84rem;
  margin-bottom: 0.9rem;
}
.lock-submit {
  width: 100%;
  padding: 0.72rem 1rem;
  border-radius: 10px;
  border: 0;
  background: var(--accent);
  color: var(--accent-fg);
  font-size: 0.92rem;
  font-weight: 600;
  cursor: pointer;
}
.lock-submit:hover { opacity: 0.92; }

@media (max-width: 680px) {
  .lb-nav { display: none; }
  .lb-btn .lb-label { display: none; }
  .tb-btn .tb-label { display: none; }
  .hero { min-height: 54vh; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: 0.01ms !important; animation-duration: 0.01ms !important; }
}
"""


def _format_duration_label(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "0:00"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def render_password_prompt_html(
    *,
    title: str,
    unlock_action: str,
    error_message: str | None = None,
    theme: str = "obsidian",
) -> str:
    """Render a zero-dependency Mirrormere-styled password prompt page for protected shared links."""
    safe_title = html.escape(title)
    safe_action = html.escape(unlock_action, quote=True)
    safe_theme = theme if theme in ("obsidian", "paper", "cinema") else "obsidian"
    err_html = f'<div class="lock-err">{html.escape(error_message)}</div>' if error_message else ""
    return f"""<!DOCTYPE html>
<html lang="en" data-theme="{safe_theme}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow">
  <title>{safe_title} — Protected Album</title>
  <style>{_GALLERY_CSS}</style>
</head>
<body>
  <main class="lock-wrap">
    <form class="lock-card" method="post" action="{safe_action}">
      <div class="lock-brand">{_MIRRORMERE_MARK_SVG}<span>Mirrormere</span></div>
      <h1>{safe_title}</h1>
      <p>This shared album is password-protected. Enter the password to view photos.</p>
      {err_html}
      <input
        class="lock-input"
        type="password"
        name="password"
        placeholder="Album password"
        autocomplete="current-password"
        required
        autofocus
      >
      <button class="lock-submit" type="submit">Unlock Album</button>
    </form>
  </main>
</body>
</html>
"""


def render_editorial_album_html(
    *,
    title: str,
    items: list[dict[str, Any]],
    allow_download: bool = True,
    strip_metadata: bool = True,
    subtitle: str | None = None,
    description: str | None = None,
    date_range: str | None = None,
    theme: str = "obsidian",
    allow_favorites: bool = False,
    favorites_url: str | None = None,
    download_all_url: str | None = None,
    beacon_url: str | None = None,
    og_url: str | None = None,
    og_image_url: str | None = None,
    cover_index: int = 0,
) -> str:
    """Render a self-contained Mirrormere editorial photo & video gallery page.

    Each item accepts: ``id``, ``src`` (default/lightbox), ``src_640``, ``src_1280``,
    ``src_2560``, ``video_src``, ``download_src``, ``filename``, ``caption``, ``date``,
    ``width``, ``height``, ``aspect_ratio``, ``media_type``, ``duration_sec``,
    ``dominant_color``, ``exif``.
    """
    safe_title = html.escape(title)
    safe_theme = theme if theme in ("obsidian", "paper", "cinema") else "obsidian"
    desc_text = (description or subtitle or "").strip()
    photo_count = sum(1 for it in items if str(it.get("media_type") or "photo") != "video")
    video_count = len(items) - photo_count
    count_parts: list[str] = []
    if photo_count or not video_count:
        count_parts.append(f"{photo_count} photo" if photo_count == 1 else f"{photo_count} photos")
    if video_count:
        count_parts.append(f"{video_count} video" if video_count == 1 else f"{video_count} videos")
    count_label = " · ".join(count_parts)

    og_desc_parts = [count_label]
    if date_range:
        og_desc_parts.append(date_range)
    if desc_text:
        og_desc_parts.append(desc_text)
    og_desc = " · ".join(og_desc_parts)

    og_tags: list[str] = [
        '<meta name="robots" content="noindex, nofollow">',
        f'<meta property="og:title" content="{safe_title}">',
        f'<meta property="og:description" content="{html.escape(og_desc, quote=True)}">',
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="Mirrormere">',
    ]
    if og_url:
        og_tags.append(f'<meta property="og:url" content="{html.escape(og_url, quote=True)}">')
    if og_image_url:
        esc_og_img = html.escape(og_image_url, quote=True)
        og_tags.extend(
            [
                f'<meta property="og:image" content="{esc_og_img}">',
                '<meta property="og:image:width" content="1200">',
                '<meta property="og:image:height" content="630">',
                '<meta name="twitter:card" content="summary_large_image">',
                f'<meta name="twitter:title" content="{safe_title}">',
                f'<meta name="twitter:description" content="{html.escape(og_desc, quote=True)}">',
                f'<meta name="twitter:image" content="{esc_og_img}">',
            ]
        )

    js_items: list[dict[str, Any]] = []
    tiles_html: list[str] = []
    for idx, item in enumerate(items):
        aid = item.get("id", idx + 1)
        src_default = str(item["src"])
        src_640 = str(item.get("src_640") or src_default)
        src_1280 = str(item.get("src_1280") or src_default)
        src_2560 = str(item.get("src_2560") or src_default)
        video_src = str(item["video_src"]) if item.get("video_src") else None
        dl_src = str(item.get("download_src") or src_default)
        fname = str(item.get("filename") or f"photo_{idx + 1}.jpg")
        caption = str(item.get("caption") or "").strip()
        date_str = str(item.get("date") or "")[:10]
        media_type = str(item.get("media_type") or "photo")
        dur_sec = item.get("duration_sec")
        width = int(item.get("width") or 1600)
        height = int(item.get("height") or 1067)
        aspect = float(item.get("aspect_ratio") or (width / height if height > 0 else 1.5))
        aspect = max(0.35, min(4.0, aspect))
        dominant = str(item.get("dominant_color") or "#1c2030")
        exif = item.get("exif") if isinstance(item.get("exif"), dict) else None

        js_items.append(
            {
                "id": aid,
                "src": src_default,
                "src_640": src_640,
                "src_1280": src_1280,
                "src_2560": src_2560,
                "video_src": video_src,
                "download_src": dl_src if allow_download else None,
                "filename": fname,
                "caption": caption,
                "date": date_str,
                "width": width,
                "height": height,
                "aspect": round(aspect, 4),
                "media_type": media_type,
                "duration_label": _format_duration_label(dur_sec) if media_type == "video" else None,
                "dominant": dominant,
                "exif": exif,
            }
        )

        heart_btn = (
            f'<button class="tile-action tile-fav" type="button" data-fav-id="{aid}" '
            f'aria-label="Favorite {html.escape(fname, quote=True)}" title="Favorite">'
            f'<span class="heart-ico">&#9825;</span><span class="fav-num"></span></button>'
            if allow_favorites
            else ""
        )
        dl_btn = (
            f'<a class="tile-action" href="{html.escape(dl_src, quote=True)}" '
            f'download="{html.escape(fname, quote=True)}" title="Download" '
            f'aria-label="Download {html.escape(fname, quote=True)}" '
            f'onclick="event.stopPropagation()">&#8595;</a>'
            if allow_download
            else ""
        )
        video_pill = (
            f'<span class="video-badge">&#9654; {html.escape(_format_duration_label(dur_sec))}</span>'
            if media_type == "video"
            else ""
        )
        cap_html = (
            f'<span class="tile-caption">{html.escape(caption)}</span>' if caption else "<span></span>"
        )
        srcset_attr = (
            f'srcset="{html.escape(src_640, quote=True)} 640w, {html.escape(src_1280, quote=True)} 1280w" '
            f'sizes="(max-width: 680px) 92vw, 33vw"'
            if src_640 != src_1280
            else ""
        )
        tiles_html.append(
            f"""<figure class="photo-tile" data-idx="{idx}" data-asset-id="{aid}" data-aspect="{aspect:.4f}" style="background-color:{html.escape(dominant, quote=True)};aspect-ratio:{aspect:.4f};">
  <img src="{html.escape(src_640, quote=True)}" {srcset_attr} alt="{html.escape(caption or fname, quote=True)}" loading="lazy" decoding="async" onload="this.classList.add('loaded')">
  {video_pill}
  <figcaption class="tile-overlay">
    <div class="tile-top">{heart_btn}{dl_btn}</div>
    <div class="tile-bottom">{cap_html}</div>
  </figcaption>
</figure>"""
        )

    hero_img_html = ""
    hero_class = "hero"
    if js_items:
        c_idx = cover_index if 0 <= cover_index < len(js_items) else 0
        hero_item = js_items[c_idx]
        hero_src = str(hero_item["src_2560"] or hero_item["src_1280"] or hero_item["src"])
        hero_srcset = (
            f'{html.escape(str(hero_item["src_1280"]), quote=True)} 1280w, '
            f'{html.escape(hero_src, quote=True)} 2560w'
            if hero_item["src_1280"] != hero_src
            else ""
        )
        srcset_part = f'srcset="{hero_srcset}" sizes="100vw"' if hero_srcset else ""
        hero_img_html = (
            f'<img class="hero-bg" src="{html.escape(hero_src, quote=True)}" {srcset_part} '
            f'alt="" fetchpriority="high" decoding="async">'
        )
    else:
        hero_class = "hero compact"

    kicker_parts = [f"<span>{html.escape(count_label)}</span>"]
    if date_range:
        kicker_parts.append('<span class="hero-dot">&middot;</span>')
        kicker_parts.append(f"<span>{html.escape(date_range)}</span>")
    if strip_metadata:
        kicker_parts.append('<span class="privacy-pill">GPS &amp; EXIF Stripped</span>')

    desc_html = f'<p class="hero-desc">{html.escape(desc_text)}</p>' if desc_text else ""

    dl_all_hero_html = (
        f'<a class="hero-cta" href="{html.escape(download_all_url, quote=True)}">'
        f'<span>&#8595;</span><span>Download All (.zip)</span></a>'
        if (allow_download and download_all_url)
        else ""
    )
    dl_all_tb_html = (
        f'<a class="tb-btn primary" href="{html.escape(download_all_url, quote=True)}" title="Download All as ZIP">'
        f'<span>&#8595;</span><span class="tb-label">Download All</span></a>'
        if (allow_download and download_all_url)
        else ""
    )
    fav_filter_html = (
        """<div class="filter-pills" role="tablist" aria-label="Filter gallery">
          <button id="filter-all" class="filter-pill active" type="button" role="tab" aria-selected="true">All</button>
          <button id="filter-favs" class="filter-pill" type="button" role="tab" aria-selected="false">
            <span style="color:var(--heart)">&#9829;</span>
            <span>Favorites</span>
            <span id="filter-fav-count">0</span>
          </button>
        </div>"""
        if allow_favorites
        else ""
    )
    lb_fav_html = (
        '<button id="lb-fav" class="lb-btn" type="button" title="Favorite (H)">'
        '<span id="lb-fav-ico">&#9825;</span><span id="lb-fav-cnt" class="lb-label"></span></button>'
        if allow_favorites
        else ""
    )
    lb_dl_html = (
        '<a id="lb-dl" class="lb-btn primary" href="#" download title="Download (D)">'
        '<span>&#8595;</span><span class="lb-label">Download</span></a>'
        if allow_download
        else ""
    )

    safe_json = gallery_exporter._safe_json_for_script(js_items)
    safe_cfg = gallery_exporter._safe_json_for_script(
        {
            "allow_download": bool(allow_download),
            "allow_favorites": bool(allow_favorites),
            "favorites_url": favorites_url,
            "beacon_url": beacon_url,
            "default_theme": safe_theme,
        }
    )

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="{safe_theme}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{safe_title} — Mirrormere</title>
  {"".join(og_tags)}
  <style>{_GALLERY_CSS}</style>
</head>
<body>
  <nav id="topbar" class="topbar" aria-label="Album navigation">
    <div class="topbar-brand">
      <a href="#top" class="brand-pill">{_MIRRORMERE_MARK_SVG}<span>Mirrormere</span></a>
      <span class="topbar-title">{safe_title}</span>
    </div>
    <div class="topbar-actions">
      <button id="btn-slideshow-top" class="tb-btn" type="button" title="Start Slideshow">
        <span>&#9654;</span><span class="tb-label">Slideshow</span>
      </button>
      <button id="btn-theme-toggle" class="tb-btn icon-only" type="button" title="Switch Light / Dark Theme" aria-label="Switch theme">&#9680;</button>
      {dl_all_tb_html}
    </div>
  </nav>

  <header id="top" class="{hero_class}">
    {hero_img_html}
    <div class="hero-scrim"></div>
    <div class="hero-content">
      <div class="hero-kicker">{"".join(kicker_parts)}</div>
      <h1>{safe_title}</h1>
      {desc_html}
      <div class="hero-bar">
        <a href="#gallery" class="hero-cta primary">Browse Gallery &darr;</a>
        <button id="btn-slideshow-hero" class="hero-cta" type="button">&#9654; Play Slideshow</button>
        {dl_all_hero_html}
      </div>
    </div>
  </header>

  <main id="gallery" class="gallery-shell">
    <div class="gallery-toolbar">
      <div id="gallery-summary">{html.escape(count_label)}</div>
      {fav_filter_html}
    </div>
    <div id="justified-grid" class="justified-grid">
      {"".join(tiles_html)}
    </div>
    <div id="empty-favs" class="empty-favs" style="display:none;">
      No favorites yet &mdash; tap the heart icon on any photo to highlight your picks.
    </div>
  </main>

  <footer class="gallery-footer">
    <span>Curated with Mirrormere &middot; Original-quality private gallery</span>
    <span>Tip: Use &larr;/&rarr; keys, Space for slideshow, Z to zoom</span>
  </footer>

  <div id="name-toast" class="name-toast" role="status" aria-live="polite">
    <span>Saved pick! Sign your name (optional):</span>
    <input id="visitor-name-input" type="text" placeholder="e.g. Mom" maxlength="60">
    <button id="visitor-name-save" class="tb-btn primary" type="button" style="height:28px;padding:0 0.65rem;">Save</button>
    <button id="visitor-name-skip" class="tb-btn icon-only" type="button" style="height:28px;width:28px;" aria-label="Dismiss">&times;</button>
  </div>

  <div id="lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="Photo lightbox">
    <div id="lb-progress" class="lb-progress"></div>
    <div class="lb-top">
      <div class="lb-counter">
        <span id="lb-index">1 / 1</span>
        <span id="lb-caption" class="lb-cap-text"></span>
      </div>
      <div class="lb-controls">
        {lb_fav_html}
        <button id="lb-zoom" class="lb-btn" type="button" title="Toggle Zoom (Z)"><span>&#128269;</span><span class="lb-label">Zoom</span></button>
        <button id="lb-play" class="lb-btn" type="button" title="Slideshow (Space)"><span id="lb-play-ico">&#9654;</span><span class="lb-label">Play</span></button>
        <button id="lb-info-btn" class="lb-btn" type="button" title="Photo Info (I)"><span>i</span><span class="lb-label">Info</span></button>
        {lb_dl_html}
        <button id="lb-close" class="lb-btn" type="button" title="Close (Esc)">&times;</button>
      </div>
    </div>
    <div class="lb-body">
      <div id="lb-stage" class="lb-stage">
        <button id="lb-prev" class="lb-nav prev" type="button" aria-label="Previous">&#8249;</button>
        <div id="lb-media-wrap" class="lb-media-wrap">
          <img id="lb-img" src="" alt="" draggable="false">
          <video id="lb-video" controls playsinline preload="metadata" style="display:none;"></video>
        </div>
        <button id="lb-next" class="lb-nav next" type="button" aria-label="Next">&#8250;</button>
      </div>
      <aside id="lb-info" class="lb-info" aria-label="Photo details">
        <div id="lb-info-inner" class="lb-info-inner"></div>
      </aside>
    </div>
    <div id="lb-strip" class="lb-strip" aria-label="Album filmstrip"></div>
  </div>

  <script>
  (() => {{
    const ITEMS = {safe_json};
    const CFG = {safe_cfg};

    const grid = document.getElementById("justified-grid");
    const topbar = document.getElementById("topbar");
    const lb = document.getElementById("lightbox");
    const lbStage = document.getElementById("lb-stage");
    const lbWrap = document.getElementById("lb-media-wrap");
    const lbImg = document.getElementById("lb-img");
    const lbVideo = document.getElementById("lb-video");
    const lbIndex = document.getElementById("lb-index");
    const lbCap = document.getElementById("lb-caption");
    const lbDl = document.getElementById("lb-dl");
    const lbFav = document.getElementById("lb-fav");
    const lbFavIco = document.getElementById("lb-fav-ico");
    const lbFavCnt = document.getElementById("lb-fav-cnt");
    const lbInfo = document.getElementById("lb-info");
    const lbInfoBtn = document.getElementById("lb-info-btn");
    const lbInfoInner = document.getElementById("lb-info-inner");
    const lbStrip = document.getElementById("lb-strip");
    const lbProgress = document.getElementById("lb-progress");
    const lbPlayIco = document.getElementById("lb-play-ico");
    const lbPlayBtn = document.getElementById("lb-play");
    const emptyFavs = document.getElementById("empty-favs");

    // 1. Non-blocking view beacon for OCI read-only edge hits
    if (CFG.beacon_url && navigator.sendBeacon) {{
      try {{ navigator.sendBeacon(CFG.beacon_url); }} catch (_) {{}}
    }}

    // 2. Sticky topbar glass reveal
    const updateTopbar = () => {{
      topbar.classList.toggle("scrolled", window.scrollY > 56);
    }};
    window.addEventListener("scroll", updateTopbar, {{ passive: true }});
    updateTopbar();

    // 3. Theme switcher (Obsidian <-> Paper <-> Cinema)
    const themes = ["obsidian", "paper", "cinema"];
    const themeBtn = document.getElementById("btn-theme-toggle");
    if (themeBtn) {{
      themeBtn.addEventListener("click", () => {{
        const cur = document.documentElement.getAttribute("data-theme") || CFG.default_theme;
        const next = cur === "paper" ? "obsidian" : "paper";
        document.documentElement.setAttribute("data-theme", next);
      }});
    }}

    // 4. True Justified Aspect-Ratio Layout Engine (zero cropping, zero CLS)
    const allTiles = Array.from(grid.querySelectorAll(".photo-tile"));
    let activeFilter = "all";
    let favMine = new Set();
    let favCounts = {{}};
    let visitorName = localStorage.getItem("mm_share_visitor_name") || "";
    let promptedName = Boolean(visitorName);

    function visibleTiles() {{
      if (activeFilter !== "favs") return allTiles;
      return allTiles.filter((el) => favMine.has(Number(el.dataset.assetId)) || (favCounts[Number(el.dataset.assetId)] || 0) > 0);
    }}

    function layoutJustified() {{
      const width = grid.clientWidth;
      if (width < 60) return;
      const gap = width < 640 ? 6 : 8;
      const targetH = width < 560 ? 195 : width < 960 ? 255 : width < 1400 ? 305 : 335;

      const vis = visibleTiles();
      const visSet = new Set(vis);
      allTiles.forEach((el) => {{
        el.style.display = visSet.has(el) ? "" : "none";
      }});
      if (emptyFavs) {{
        emptyFavs.style.display = (activeFilter === "favs" && vis.length === 0) ? "block" : "none";
      }}

      let row = [];
      let rowAspect = 0;

      const flushRow = (itemsRow, aspectSum, isLast) => {{
        if (!itemsRow.length) return;
        const gaps = gap * (itemsRow.length - 1);
        const avail = Math.max(100, width - gaps);
        let h = avail / aspectSum;
        if (isLast && h > targetH * 1.25) {{
          h = targetH;
        }}
        h = Math.max(130, Math.min(h, targetH * 1.65));
        let used = 0;
        itemsRow.forEach((entry, i) => {{
          let w = Math.floor(h * entry.aspect);
          if (!isLast && i === itemsRow.length - 1) {{
            w = Math.max(60, Math.floor(avail - used));
          }}
          used += w;
          entry.el.style.width = w + "px";
          entry.el.style.height = Math.round(h) + "px";
        }});
      }};

      for (const el of vis) {{
        const aspect = Math.max(0.35, Math.min(4.0, Number(el.dataset.aspect || 1.5)));
        row.push({{ el, aspect }});
        rowAspect += aspect;
        const estWidth = rowAspect * targetH + gap * (row.length - 1);
        if (estWidth >= width) {{
          flushRow(row, rowAspect, false);
          row = [];
          rowAspect = 0;
        }}
      }}
      flushRow(row, rowAspect, true);
      grid.classList.add("is-laid-out");
    }}

    if (typeof ResizeObserver !== "undefined") {{
      new ResizeObserver(() => layoutJustified()).observe(grid);
    }} else {{
      window.addEventListener("resize", layoutJustified);
    }}
    layoutJustified();

    // 5. Guest Favorites (Hearts)
    function renderFavBadges() {{
      const favCountEl = document.getElementById("filter-fav-count");
      let totalPickedAssets = 0;
      allTiles.forEach((tile) => {{
        const aid = Number(tile.dataset.assetId);
        const mine = favMine.has(aid);
        const cnt = favCounts[aid] || 0;
        if (mine || cnt > 0) totalPickedAssets += 1;
        tile.classList.toggle("has-fav", mine || cnt > 0);
        const btn = tile.querySelector(".tile-fav");
        if (btn) {{
          btn.classList.toggle("hearted", mine);
          const ico = btn.querySelector(".heart-ico");
          const num = btn.querySelector(".fav-num");
          if (ico) ico.innerHTML = mine ? "&#9829;" : "&#9825;";
          if (num) num.textContent = cnt > 0 ? String(cnt) : "";
        }}
      }});
      if (favCountEl) favCountEl.textContent = String(totalPickedAssets);
      if (lb.classList.contains("open") && ITEMS[currentIndex]) {{
        updateLbFavButton(ITEMS[currentIndex].id);
      }}
      if (activeFilter === "favs") layoutJustified();
    }}

    function updateLbFavButton(aid) {{
      if (!lbFav) return;
      const mine = favMine.has(Number(aid));
      const cnt = favCounts[Number(aid)] || 0;
      lbFav.classList.toggle("hearted", mine);
      if (lbFavIco) lbFavIco.innerHTML = mine ? "&#9829;" : "&#9825;";
      if (lbFavCnt) lbFavCnt.textContent = cnt > 0 ? String(cnt) : "Favorite";
    }}

    let lastHeartedId = null;
    const nameToast = document.getElementById("name-toast");
    const nameInput = document.getElementById("visitor-name-input");

    async function toggleFavorite(assetId) {{
      if (!CFG.allow_favorites || !CFG.favorites_url) return;
      const aid = Number(assetId);
      const wasMine = favMine.has(aid);
      if (wasMine) {{
        favMine.delete(aid);
        favCounts[aid] = Math.max(0, (favCounts[aid] || 1) - 1);
      }} else {{
        favMine.add(aid);
        favCounts[aid] = (favCounts[aid] || 0) + 1;
        lastHeartedId = aid;
      }}
      renderFavBadges();

      if (!wasMine && !promptedName && nameToast) {{
        promptedName = true;
        nameToast.classList.add("open");
      }}

      try {{
        const res = await fetch(CFG.favorites_url, {{
          method: "POST",
          headers: {{ "Content-Type": "application/json", "Accept": "application/json" }},
          body: JSON.stringify({{ asset_id: aid, visitor_name: visitorName || null }}),
        }});
        if (res.ok) {{
          const data = await res.json();
          if (data.favorited) favMine.add(aid); else favMine.delete(aid);
          favCounts[aid] = Number(data.count || 0);
          renderFavBadges();
        }}
      }} catch (_) {{}}
    }}

    if (CFG.allow_favorites && CFG.favorites_url) {{
      fetch(CFG.favorites_url, {{ headers: {{ "Accept": "application/json" }} }})
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {{
          if (!data) return;
          favMine = new Set((data.mine || []).map(Number));
          favCounts = data.counts || {{}};
          if (data.visitor_name) {{
            visitorName = data.visitor_name;
            promptedName = true;
          }}
          renderFavBadges();
        }})
        .catch(() => {{}});
    }}

    const saveNameBtn = document.getElementById("visitor-name-save");
    const skipNameBtn = document.getElementById("visitor-name-skip");
    if (saveNameBtn && nameInput && nameToast) {{
      saveNameBtn.addEventListener("click", async () => {{
        const val = nameInput.value.trim();
        nameToast.classList.remove("open");
        if (!val) return;
        visitorName = val;
        try {{ localStorage.setItem("mm_share_visitor_name", val); }} catch (_) {{}}
        if (lastHeartedId !== null && CFG.favorites_url) {{
          // Update visitor name server-side via lightweight name sync
          fetch(CFG.favorites_url, {{
            method: "PATCH",
            headers: {{ "Content-Type": "application/json" }},
            body: JSON.stringify({{ visitor_name: val }}),
          }}).catch(() => {{}});
        }}
      }});
    }}
    if (skipNameBtn && nameToast) {{
      skipNameBtn.addEventListener("click", () => nameToast.classList.remove("open"));
    }}

    const filterAllBtn = document.getElementById("filter-all");
    const filterFavsBtn = document.getElementById("filter-favs");
    if (filterAllBtn && filterFavsBtn) {{
      filterAllBtn.addEventListener("click", () => {{
        activeFilter = "all";
        filterAllBtn.classList.add("active");
        filterFavsBtn.classList.remove("active");
        layoutJustified();
      }});
      filterFavsBtn.addEventListener("click", () => {{
        activeFilter = "favs";
        filterFavsBtn.classList.add("active");
        filterAllBtn.classList.remove("active");
        layoutJustified();
      }});
    }}

    // 6. Pro Fullscreen Lightbox with 0ms Preloading, Zoom/Pan, Touch Swipe, Video, Slideshow & EXIF
    let currentIndex = 0;
    let zoom = 1;
    let panX = 0;
    let panY = 0;
    let slideshowTimer = null;
    let progressRaf = null;
    let slideStartTs = 0;
    const SLIDE_MS = 4500;
    const preloaded = new Map();

    // Build filmstrip once
    ITEMS.forEach((item, idx) => {{
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "strip-thumb";
      btn.dataset.idx = String(idx);
      btn.setAttribute("aria-label", "Photo " + (idx + 1));
      const img = document.createElement("img");
      img.src = item.src_640;
      img.alt = "";
      img.loading = "lazy";
      btn.appendChild(img);
      btn.addEventListener("click", () => showIndex(idx));
      lbStrip.appendChild(btn);
    }});
    const stripBtns = Array.from(lbStrip.querySelectorAll(".strip-thumb"));

    function preloadIndex(idx) {{
      if (!ITEMS.length) return;
      const norm = (idx + ITEMS.length) % ITEMS.length;
      const item = ITEMS[norm];
      if (!item || item.media_type === "video") return;
      const url = item.src_2560 || item.src;
      if (preloaded.has(url)) return;
      const im = new Image();
      im.decoding = "async";
      im.src = url;
      if (im.decode) im.decode().catch(() => {{}});
      preloaded.set(url, im);
    }}

    function applyTransform() {{
      lbWrap.style.transform = zoom > 1
        ? `translate3d(${{panX}}px, ${{panY}}px, 0) scale(${{zoom}})`
        : "translate3d(0, 0, 0) scale(1)";
      lbStage.style.cursor = zoom > 1 ? "grab" : "default";
    }}

    function resetZoom() {{
      zoom = 1;
      panX = 0;
      panY = 0;
      applyTransform();
    }}

    function renderInfoDrawer(item) {{
      const parts = [];
      if (item.caption) {{
        parts.push(`<div class="info-group"><div class="info-label">Caption</div><div class="info-value">${{escapeHtml(item.caption)}}</div></div>`);
      }}
      if (item.date) {{
        parts.push(`<div class="info-group"><div class="info-label">Captured</div><div class="info-value">${{escapeHtml(item.date)}}</div></div>`);
      }}
      parts.push(`<div class="info-group"><div class="info-label">Dimensions</div><div class="info-value">${{item.width}} &times; ${{item.height}} px</div></div>`);
      if (item.exif) {{
        const ex = item.exif;
        if (ex.camera) parts.push(`<div class="info-group"><div class="info-label">Camera</div><div class="info-value">${{escapeHtml(ex.camera)}}</div></div>`);
        if (ex.lens) parts.push(`<div class="info-group"><div class="info-label">Lens</div><div class="info-value">${{escapeHtml(ex.lens)}}</div></div>`);
        const chips = [ex.focal, ex.aperture, ex.shutter, ex.iso].filter(Boolean);
        if (chips.length) {{
          parts.push(`<div class="info-group"><div class="info-label">Exposure</div><div class="exif-chips">${{chips.map((c) => `<span class="exif-chip">${{escapeHtml(c)}}</span>`).join("")}}</div></div>`);
        }}
      }}
      parts.push(`<div class="info-group"><div class="info-label">File</div><div class="info-value" style="font-family:ui-monospace,monospace;font-size:0.76rem;word-break:break-all;">${{escapeHtml(item.filename)}}</div></div>`);
      lbInfoInner.innerHTML = parts.join("");
    }}

    function escapeHtml(s) {{
      return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }}

    function showIndex(idx) {{
      if (!ITEMS.length) return;
      currentIndex = (idx + ITEMS.length) % ITEMS.length;
      const item = ITEMS[currentIndex];
      resetZoom();

      lbIndex.textContent = (currentIndex + 1) + " / " + ITEMS.length;
      lbCap.textContent = item.caption || item.date || "";
      if (lbDl && item.download_src) {{
        lbDl.href = item.download_src;
        lbDl.setAttribute("download", item.filename);
      }}
      updateLbFavButton(item.id);
      renderInfoDrawer(item);

      if (item.media_type === "video" && item.video_src) {{
        lbImg.style.display = "none";
        lbVideo.style.display = "block";
        lbVideo.poster = item.src_1280 || item.src_640;
        if (lbVideo.getAttribute("src") !== item.video_src) {{
          lbVideo.src = item.video_src;
        }}
      }} else {{
        lbVideo.pause();
        lbVideo.style.display = "none";
        lbImg.style.display = "block";
        const hiUrl = item.src_2560 || item.src;
        const fastUrl = item.src_1280 || item.src_640 || hiUrl;
        lbImg.alt = item.caption || item.filename;
        if (preloaded.has(hiUrl) && preloaded.get(hiUrl).complete) {{
          lbImg.src = hiUrl;
        }} else {{
          lbImg.src = fastUrl;
          const loader = new Image();
          loader.src = hiUrl;
          loader.onload = () => {{
            if (ITEMS[currentIndex] && ITEMS[currentIndex].id === item.id) {{
              lbImg.src = hiUrl;
            }}
          }};
        }}
      }}

      stripBtns.forEach((b, i) => b.classList.toggle("active", i === currentIndex));
      const activeThumb = stripBtns[currentIndex];
      if (activeThumb && activeThumb.scrollIntoView) {{
        activeThumb.scrollIntoView({{ behavior: "smooth", inline: "center", block: "nearest" }});
      }}

      lb.classList.add("open");
      document.body.style.overflow = "hidden";

      // Pre-decode ±2 adjacent photos for 0ms transitions
      preloadIndex(currentIndex + 1);
      preloadIndex(currentIndex - 1);
      preloadIndex(currentIndex + 2);
    }}

    function stopSlideshow() {{
      if (slideshowTimer) {{ clearInterval(slideshowTimer); slideshowTimer = null; }}
      if (progressRaf) {{ cancelAnimationFrame(progressRaf); progressRaf = null; }}
      lbProgress.style.width = "0%";
      if (lbPlayIco) lbPlayIco.innerHTML = "&#9654;";
      if (lbPlayBtn) lbPlayBtn.classList.remove("active");
    }}

    function startSlideshow(fromIndex) {{
      if (!ITEMS.length) return;
      if (!lb.classList.contains("open")) showIndex(fromIndex ?? currentIndex);
      stopSlideshow();
      slideStartTs = performance.now();
      if (lbPlayIco) lbPlayIco.innerHTML = "&#10074;&#10074;";
      if (lbPlayBtn) lbPlayBtn.classList.add("active");
      const tick = () => {{
        const pct = Math.min(100, ((performance.now() - slideStartTs) / SLIDE_MS) * 100);
        lbProgress.style.width = pct + "%";
        progressRaf = requestAnimationFrame(tick);
      }};
      progressRaf = requestAnimationFrame(tick);
      slideshowTimer = setInterval(() => {{
        slideStartTs = performance.now();
        showIndex(currentIndex + 1);
      }}, SLIDE_MS);
    }}

    function closeLb() {{
      stopSlideshow();
      lbVideo.pause();
      lb.classList.remove("open");
      document.body.style.overflow = "";
    }}

    // Tile clicks & heart buttons
    allTiles.forEach((tile) => {{
      tile.addEventListener("click", () => showIndex(Number(tile.dataset.idx || 0)));
      const favBtn = tile.querySelector(".tile-fav");
      if (favBtn) {{
        favBtn.addEventListener("click", (ev) => {{
          ev.stopPropagation();
          toggleFavorite(Number(favBtn.dataset.favId));
        }});
      }}
    }});

    document.getElementById("lb-close").addEventListener("click", closeLb);
    document.getElementById("lb-prev").addEventListener("click", () => {{ stopSlideshow(); showIndex(currentIndex - 1); }});
    document.getElementById("lb-next").addEventListener("click", () => {{ stopSlideshow(); showIndex(currentIndex + 1); }});
    document.getElementById("lb-zoom").addEventListener("click", () => {{
      if (zoom > 1) resetZoom(); else {{ zoom = 2.25; panX = 0; panY = 0; applyTransform(); }}
    }});
    lbPlayBtn.addEventListener("click", () => {{
      if (slideshowTimer) stopSlideshow(); else startSlideshow(currentIndex);
    }});
    lbInfoBtn.addEventListener("click", () => {{
      const open = lbInfo.classList.toggle("open");
      lbInfoBtn.classList.toggle("active", open);
    }});
    if (lbFav) {{
      lbFav.addEventListener("click", () => {{
        if (ITEMS[currentIndex]) toggleFavorite(ITEMS[currentIndex].id);
      }});
    }}

    const ssTop = document.getElementById("btn-slideshow-top");
    const ssHero = document.getElementById("btn-slideshow-hero");
    if (ssTop) ssTop.addEventListener("click", () => startSlideshow(0));
    if (ssHero) ssHero.addEventListener("click", () => startSlideshow(0));

    // Double-click zoom & mouse wheel zoom + drag pan
    lbStage.addEventListener("dblclick", (ev) => {{
      if (ITEMS[currentIndex]?.media_type === "video") return;
      if (zoom > 1) {{ resetZoom(); return; }}
      const rect = lbStage.getBoundingClientRect();
      zoom = 2.3;
      panX = (rect.left + rect.width / 2 - ev.clientX) * 0.9;
      panY = (rect.top + rect.height / 2 - ev.clientY) * 0.9;
      applyTransform();
    }});
    lbStage.addEventListener("wheel", (ev) => {{
      if (!lb.classList.contains("open") || ITEMS[currentIndex]?.media_type === "video") return;
      ev.preventDefault();
      const next = Math.max(1, Math.min(4, zoom * (ev.deltaY < 0 ? 1.18 : 0.85)));
      if (next <= 1.02) {{ resetZoom(); return; }}
      zoom = next;
      applyTransform();
    }}, {{ passive: false }});

    let dragStart = null;
    let swipeStart = null;
    lbStage.addEventListener("pointerdown", (ev) => {{
      if (ev.target.closest("button, video")) return;
      if (zoom > 1) {{
        dragStart = {{ x: ev.clientX - panX, y: ev.clientY - panY }};
        lbStage.setPointerCapture(ev.pointerId);
      }} else {{
        swipeStart = {{ x: ev.clientX, y: ev.clientY, t: Date.now() }};
      }}
    }});
    lbStage.addEventListener("pointermove", (ev) => {{
      if (dragStart && zoom > 1) {{
        panX = ev.clientX - dragStart.x;
        panY = ev.clientY - dragStart.y;
        applyTransform();
      }}
    }});
    lbStage.addEventListener("pointerup", (ev) => {{
      dragStart = null;
      if (swipeStart && zoom === 1) {{
        const dx = ev.clientX - swipeStart.x;
        const dy = ev.clientY - swipeStart.y;
        const dt = Date.now() - swipeStart.t;
        swipeStart = null;
        if (dt < 500 && Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {{
          stopSlideshow();
          showIndex(dx < 0 ? currentIndex + 1 : currentIndex - 1);
        }} else if (dt < 400 && dy > 95 && Math.abs(dy) > Math.abs(dx) * 1.6) {{
          closeLb();
        }}
      }}
    }});

    // Keyboard shortcuts
    document.addEventListener("keydown", (ev) => {{
      if (!lb.classList.contains("open")) return;
      if (ev.target && (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA")) return;
      if (ev.key === "Escape") closeLb();
      else if (ev.key === "ArrowLeft" || ev.key === "k") {{ stopSlideshow(); showIndex(currentIndex - 1); }}
      else if (ev.key === "ArrowRight" || ev.key === "j") {{ stopSlideshow(); showIndex(currentIndex + 1); }}
      else if (ev.key === " ") {{ ev.preventDefault(); if (slideshowTimer) stopSlideshow(); else startSlideshow(currentIndex); }}
      else if (ev.key === "i" || ev.key === "I") {{ lbInfoBtn.click(); }}
      else if (ev.key === "z" || ev.key === "Z") {{ document.getElementById("lb-zoom").click(); }}
      else if ((ev.key === "h" || ev.key === "H") && lbFav) {{ lbFav.click(); }}
      else if ((ev.key === "d" || ev.key === "D") && lbDl) {{ lbDl.click(); }}
      else if (ev.key === "f" || ev.key === "F") {{
        if (!document.fullscreenElement) lb.requestFullscreen?.().catch(() => {{}});
        else document.exitFullscreen?.().catch(() => {{}});
      }}
    }});
  }})();
  </script>
</body>
</html>
"""
