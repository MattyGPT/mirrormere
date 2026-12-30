"""Mirrormere Editorial Public Share Gallery & Pro Lightbox HTML Renderer.

Zero external CDN dependencies, zero tracking, zero layout shift:
- 3 curated themes (Mirrormere Obsidian, Editorial Paper, Cinema Minimal) + live visitor toggle
- Scrolling Hero Cover reel (smooth crossfade + Ken Burns + dots/pause controls)
- In-Page Sharing Sheet (Copy Link, This Photo vs Album deep links, instant QR code,
  Native OS Share / file share, SMS, WhatsApp, Email)
- True Justified Aspect-Ratio Grid + Editorial Magazine Stream view toggle
- 0ms-transition fullscreen lightbox with ±2 image pre-decoding, ambient color glow,
  pinch/wheel/double-tap zoom & pan, touch swipe navigation, HTML5 video playback,
  slideshow mode, filmstrip, EXIF drawer, `?` shortcut sheet, Guest Favorites + Download My Favorites (.zip)
- Linked cleanly to the Mirrormere public homepage (/about)
"""

from __future__ import annotations

import html
from typing import Any

from mirrormere.worker.handlers import gallery_exporter

_MIRRORMERE_MARK_SVG = """<svg viewBox="0 0 128 128" width="18" height="18" fill="none" aria-hidden="true"><circle cx="64" cy="64" r="46" stroke="currentColor" stroke-width="9"/><circle cx="64" cy="64" r="26" stroke="currentColor" stroke-width="5" stroke-opacity="0.75"/><path d="M28 76 C44 66, 84 66, 100 76" stroke="currentColor" stroke-width="6" stroke-linecap="round"/><circle cx="50" cy="48" r="7" fill="currentColor"/></svg>"""

_GALLERY_CSS = r"""
:root,
html[data-theme="obsidian"] {
  color-scheme: dark;
  --bg: #0b0d14;
  --bg-elev: #131724;
  --bg-glass: rgba(15, 19, 30, 0.78);
  --bg-glass-strong: rgba(11, 13, 20, 0.94);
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
  --bg-glass: rgba(250, 249, 246, 0.86);
  --bg-glass-strong: rgba(255, 255, 255, 0.96);
  --fg: #17171b;
  --fg-muted: #656775;
  --border: rgba(23, 23, 27, 0.1);
  --border-strong: rgba(23, 23, 27, 0.2);
  --accent: #2457d6;
  --accent-fg: #ffffff;
  --accent-soft: rgba(36, 87, 214, 0.1);
  --ok: #1f7a44;
  --heart: #e11d48;
  --shadow: 0 20px 50px rgba(17, 19, 28, 0.14);
  --tile-radius: 4px;
}
html[data-theme="cinema"] {
  color-scheme: dark;
  --bg: #040406;
  --bg-elev: #0c0d12;
  --bg-glass: rgba(8, 8, 12, 0.8);
  --bg-glass-strong: rgba(4, 4, 6, 0.96);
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
  gap: 0.42rem;
  padding: 0.35rem 0.72rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 600;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  background: rgba(11, 13, 20, 0.48);
  border: 1px solid rgba(255, 255, 255, 0.16);
  color: #eef2ff;
  backdrop-filter: blur(12px);
  transition: border-color 0.15s ease, transform 0.14s ease;
}
.brand-pill:hover { border-color: var(--accent); transform: translateY(-1px); }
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
  max-width: 32vw;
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
  padding: 0 0.78rem;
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

/* Scrolling Editorial Hero Cover */
.hero {
  position: relative;
  width: 100%;
  min-height: min(72vh, 690px);
  max-height: 780px;
  display: flex;
  align-items: flex-end;
  overflow: hidden;
  background: #07090f;
}
.hero.compact { min-height: 220px; max-height: 280px; }
.hero-slides {
  position: absolute;
  inset: 0;
  overflow: hidden;
}
.hero-slide {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center 34%;
  opacity: 0;
  transform: scale(1.02);
  filter: brightness(0.84) contrast(1.04);
  transition: opacity 1.35s cubic-bezier(0.22, 1, 0.36, 1), transform 7.2s linear;
  will-change: opacity, transform;
}
.hero-slide.active {
  opacity: 1;
  transform: scale(1.075);
}
.hero-scrim {
  position: absolute;
  inset: 0;
  z-index: 1;
  background:
    linear-gradient(180deg, rgba(8, 10, 16, 0.52) 0%, rgba(8, 10, 16, 0.14) 38%, rgba(8, 10, 16, 0.8) 84%, var(--bg) 100%);
}
html[data-theme="paper"] .hero-scrim {
  background:
    linear-gradient(180deg, rgba(15, 17, 24, 0.44) 0%, rgba(15, 17, 24, 0.12) 38%, rgba(15, 17, 24, 0.74) 86%, rgba(15, 17, 24, 0.9) 100%);
}
.hero-content {
  position: relative;
  z-index: 2;
  width: 100%;
  max-width: 1520px;
  margin: 0 auto;
  padding: 5.5rem clamp(1.25rem, 4vw, 3rem) clamp(2rem, 4vw, 3.25rem);
  color: #f4f6fc;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 1.5rem;
}
.hero-copy { flex: 1 1 460px; min-width: 0; }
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
  gap: 0.6rem;
}
.hero-cta {
  display: inline-flex;
  align-items: center;
  gap: 0.48rem;
  padding: 0.66rem 1.2rem;
  border-radius: 999px;
  font-size: 0.86rem;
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

/* Hero Reel Controls */
.hero-reel-ctrl {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  padding: 0.38rem 0.62rem;
  border-radius: 999px;
  background: rgba(11, 13, 20, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.16);
  backdrop-filter: blur(12px);
}
.hero-reel-btn {
  appearance: none;
  border: 0;
  background: transparent;
  color: rgba(255, 255, 255, 0.85);
  width: 24px;
  height: 24px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  font-size: 0.82rem;
}
.hero-reel-btn:hover { background: rgba(255, 255, 255, 0.14); color: #fff; }
.hero-dots {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0 2px;
}
.hero-dot-btn {
  appearance: none;
  border: 0;
  padding: 0;
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.35);
  cursor: pointer;
  transition: width 0.24s ease, background 0.2s ease;
}
.hero-dot-btn.active {
  width: 20px;
  background: var(--accent);
}

/* Gallery Toolbar & Layouts */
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
.toolbar-right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.filter-pills {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  padding: 3px;
  border-radius: 999px;
  background: var(--bg-elev);
  border: 1px solid var(--border);
}
.filter-pill {
  border: 0;
  background: transparent;
  color: var(--fg-muted);
  padding: 0.3rem 0.72rem;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 500;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.32rem;
  transition: background 0.16s ease, color 0.16s ease;
}
.filter-pill.active {
  background: var(--accent);
  color: var(--accent-fg);
  font-weight: 600;
}
.fav-dl-btn {
  display: none;
  align-items: center;
  gap: 0.38rem;
  padding: 0.38rem 0.82rem;
  border-radius: 999px;
  border: 1px solid var(--heart);
  background: rgba(247, 118, 142, 0.14);
  color: var(--heart);
  font-size: 0.78rem;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s ease;
}
.fav-dl-btn:hover { background: rgba(247, 118, 142, 0.24); }
.fav-dl-btn.visible { display: inline-flex; }

/* Justified Grid Mode */
.justified-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-start;
}
.photo-tile {
  position: relative;
  margin: 0;
  overflow: hidden;
  border-radius: var(--tile-radius);
  background: var(--bg-elev);
  cursor: pointer;
  flex-shrink: 0;
  border: 1px solid var(--border);
  transition: transform 0.2s cubic-bezier(0.2, 0.8, 0.2, 1), border-color 0.2s ease;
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
.stream-meta { display: none; }

/* Editorial Magazine Stream Mode */
.justified-grid.view-stream {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: clamp(1.5rem, 3.5vw, 2.75rem);
  max-width: 960px;
  margin: 0 auto;
}
.justified-grid.view-stream .photo-tile {
  width: 100% !important;
  height: auto !important;
  aspect-ratio: auto !important;
  border-radius: 10px;
  background: var(--bg-elev);
  overflow: hidden;
}
.justified-grid.view-stream .photo-tile img {
  width: 100%;
  height: auto;
  max-height: 82vh;
  object-fit: contain;
  background: #07090f;
}
.justified-grid.view-stream .photo-tile:hover img { transform: none; }
.justified-grid.view-stream .stream-meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
  padding: 0.72rem 1rem;
  font-size: 0.82rem;
  color: var(--fg-muted);
  border-top: 1px solid var(--border);
}

.tile-overlay {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(8, 10, 16, 0.34) 0%, transparent 32%, transparent 64%, rgba(8, 10, 16, 0.72) 100%);
  opacity: 0;
  transition: opacity 0.18s ease;
  pointer-events: none;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 0.55rem;
}
.justified-grid.view-stream .tile-overlay { bottom: 44px; background: linear-gradient(180deg, rgba(8, 10, 16, 0.34) 0%, transparent 35%); }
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

/* In-Page Sharing Sheet & Shortcuts Modal */
.sheet-backdrop {
  position: fixed;
  inset: 0;
  z-index: 980;
  background: rgba(4, 6, 12, 0.72);
  backdrop-filter: blur(8px);
  display: none;
  align-items: center;
  justify-content: center;
  padding: 1rem;
}
.sheet-backdrop.open { display: flex; }
.sheet-card {
  width: 100%;
  max-width: 460px;
  border-radius: 20px;
  border: 1px solid var(--border-strong);
  background: var(--bg-elev);
  color: var(--fg);
  box-shadow: var(--shadow);
  padding: 1.4rem;
  display: flex;
  flex-direction: column;
  gap: 1.05rem;
  max-height: 92vh;
  overflow-y: auto;
}
.sheet-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
}
.sheet-head h2 {
  margin: 0;
  font-size: 1.08rem;
  font-weight: 700;
  letter-spacing: -0.015em;
}
.sheet-close {
  border: 1px solid var(--border);
  background: var(--bg);
  color: var(--fg-muted);
  width: 30px;
  height: 30px;
  border-radius: 999px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.sheet-close:hover { color: var(--fg); border-color: var(--accent); }
.sheet-scope {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px;
  padding: 3px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--bg);
}
.scope-btn {
  border: 0;
  background: transparent;
  color: var(--fg-muted);
  padding: 0.42rem 0.6rem;
  border-radius: 8px;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
}
.scope-btn.active {
  background: var(--accent);
  color: var(--accent-fg);
}
.sheet-url-row {
  display: flex;
  gap: 0.45rem;
}
.sheet-url-input {
  flex: 1;
  min-width: 0;
  height: 38px;
  padding: 0 0.75rem;
  border-radius: 10px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  color: var(--fg);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.76rem;
}
.sheet-copy-btn {
  height: 38px;
  padding: 0 0.95rem;
  border-radius: 10px;
  border: 0;
  background: var(--accent);
  color: var(--accent-fg);
  font-size: 0.82rem;
  font-weight: 600;
  cursor: pointer;
  flex-shrink: 0;
}
.sheet-channels {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.55rem;
}
.channel-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.45rem;
  height: 40px;
  padding: 0 0.75rem;
  border-radius: 11px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  color: var(--fg);
  font-size: 0.82rem;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.15s ease, transform 0.12s ease;
}
.channel-btn:hover { border-color: var(--accent); transform: translateY(-1px); }
.channel-btn.native {
  grid-column: 1 / -1;
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent);
}
.qr-panel {
  display: flex;
  align-items: center;
  gap: 1rem;
  padding: 0.9rem;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--bg);
}
.qr-frame {
  width: 104px;
  height: 104px;
  padding: 6px;
  border-radius: 10px;
  background: #ffffff;
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
}
.qr-frame img { width: 100%; height: 100%; display: block; }
.qr-copy { font-size: 0.8rem; color: var(--fg-muted); line-height: 1.45; }
.qr-copy strong { display: block; color: var(--fg); margin-bottom: 0.2rem; font-size: 0.86rem; }

/* Shortcut table inside modal */
.kbd-list { display: grid; grid-template-columns: auto 1fr; gap: 0.55rem 1rem; font-size: 0.84rem; align-items: center; }
.kbd {
  display: inline-flex;
  padding: 0.18rem 0.5rem;
  border-radius: 6px;
  border: 1px solid var(--border-strong);
  background: var(--bg);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.74rem;
  color: var(--fg);
}

/* Guest Name Toast */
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
  transition: background 0.45s ease;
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
  max-width: 36vw;
  color: rgba(243, 245, 252, 0.95);
  font-weight: 500;
}
.lb-controls {
  display: flex;
  align-items: center;
  gap: 0.38rem;
}
.lb-btn {
  appearance: none;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(20, 24, 36, 0.72);
  color: #f3f5fc;
  height: 36px;
  min-width: 36px;
  padding: 0 0.68rem;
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
  font-size: 0.8rem;
  color: var(--fg-muted);
}
.footer-brand-link {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  color: var(--fg);
  font-weight: 600;
}
.footer-brand-link:hover { color: var(--accent); }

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
  .hero { min-height: 58vh; }
  .qr-panel { flex-direction: column; text-align: center; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { transition-duration: 0.01ms !important; animation-duration: 0.01ms !important; }
  .hero-slide.active { transform: none; }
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


def _select_hero_slide_indices(js_items: list[dict[str, Any]], cover_index: int, max_slides: int = 6) -> list[int]:
    """Select up to max_slides diverse hero photo indices starting with cover_index."""
    if not js_items:
        return []
    first = cover_index if 0 <= cover_index < len(js_items) else 0
    selected = [first]
    candidates = [
        i
        for i, it in enumerate(js_items)
        if i != first and str(it.get("media_type") or "photo") != "video"
    ]
    landscapes = [i for i in candidates if float(js_items[i].get("aspect") or 1.5) >= 1.05]
    pool = landscapes if len(landscapes) >= 2 else candidates
    if pool:
        need = max_slides - 1
        if len(pool) <= need:
            selected.extend(pool)
        else:
            step = len(pool) / float(need)
            for k in range(need):
                pick = pool[min(len(pool) - 1, int(round(k * step)))]
                if pick not in selected:
                    selected.append(pick)
    return selected[:max_slides]


def render_password_prompt_html(
    *,
    title: str,
    unlock_action: str,
    error_message: str | None = None,
    theme: str = "obsidian",
    home_url: str = "/about",
) -> str:
    """Render a zero-dependency Mirrormere-styled password prompt page for protected shared links."""
    safe_title = html.escape(title)
    safe_action = html.escape(unlock_action, quote=True)
    safe_home = html.escape(home_url, quote=True)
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
      <a href="{safe_home}" class="lock-brand">{_MIRRORMERE_MARK_SVG}<span>Mirrormere</span></a>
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
    qr_base_url: str | None = None,
    home_url: str = "/about",
) -> str:
    """Render a self-contained Mirrormere editorial photo & video gallery page."""
    safe_title = html.escape(title)
    safe_theme = theme if theme in ("obsidian", "paper", "cinema") else "obsidian"
    safe_home = html.escape(home_url, quote=True)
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
        share_tile_btn = (
            f'<button class="tile-action tile-share" type="button" data-share-idx="{idx}" '
            f'aria-label="Share {html.escape(fname, quote=True)}" title="Share this photo">&#8599;</button>'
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
        stream_exif_bits: list[str] = []
        if date_str:
            stream_exif_bits.append(date_str)
        if isinstance(exif, dict):
            for k in ("camera", "focal", "aperture"):
                if exif.get(k):
                    stream_exif_bits.append(str(exif[k]))
        stream_right = " · ".join(stream_exif_bits)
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
    <div class="tile-top">{heart_btn}{share_tile_btn}{dl_btn}</div>
    <div class="tile-bottom">{cap_html}</div>
  </figcaption>
  <div class="stream-meta">
    <span>{html.escape(caption or fname)}</span>
    <span>{html.escape(stream_right)}</span>
  </div>
</figure>"""
        )

    hero_indices = _select_hero_slide_indices(js_items, cover_index, max_slides=6)
    hero_slides_html: list[str] = []
    hero_dots_html: list[str] = []
    for s_idx, item_idx in enumerate(hero_indices):
        h_item = js_items[item_idx]
        h_src = str(h_item["src_2560"] or h_item["src_1280"] or h_item["src"])
        h_srcset = (
            f'{html.escape(str(h_item["src_1280"]), quote=True)} 1280w, '
            f'{html.escape(h_src, quote=True)} 2560w'
            if h_item["src_1280"] != h_src
            else ""
        )
        srcset_part = f'srcset="{h_srcset}" sizes="100vw"' if h_srcset else ""
        active_cls = " active" if s_idx == 0 else ""
        load_attr = 'fetchpriority="high"' if s_idx == 0 else 'loading="lazy"'
        hero_slides_html.append(
            f'<img class="hero-slide{active_cls}" src="{html.escape(h_src, quote=True)}" '
            f'{srcset_part} alt="" {load_attr} decoding="async" data-hero-slide="{s_idx}">'
        )
        hero_dots_html.append(
            f'<button class="hero-dot-btn{active_cls}" type="button" data-hero-dot="{s_idx}" '
            f'aria-label="Hero slide {s_idx + 1}"></button>'
        )

    hero_class = "hero" if hero_slides_html else "hero compact"
    hero_reel_controls_html = (
        f"""<div class="hero-reel-ctrl" aria-label="Hero slideshow controls">
        <button id="hero-prev" class="hero-reel-btn" type="button" aria-label="Previous cover photo">&#8249;</button>
        <div class="hero-dots">{"".join(hero_dots_html)}</div>
        <button id="hero-next" class="hero-reel-btn" type="button" aria-label="Next cover photo">&#8250;</button>
        <button id="hero-pause" class="hero-reel-btn" type="button" aria-label="Pause hero slideshow" title="Pause / Resume cover reel">&#10074;&#10074;</button>
      </div>"""
        if len(hero_slides_html) > 1
        else ""
    )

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
    fav_dl_html = (
        '<a id="btn-download-favs" class="fav-dl-btn" href="#">'
        '<span>&#8595;</span><span id="btn-download-favs-label">Download Favorites (.zip)</span></a>'
        if (allow_favorites and allow_download and download_all_url)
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
            "title": title,
            "allow_download": bool(allow_download),
            "allow_favorites": bool(allow_favorites),
            "favorites_url": favorites_url,
            "download_all_url": download_all_url,
            "beacon_url": beacon_url,
            "share_url": og_url,
            "qr_base_url": qr_base_url,
            "default_theme": safe_theme,
        }
    )

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="{safe_theme}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>{safe_title} — Mirrormere</title>
  <link rel="icon" type="image/svg+xml" href="/site/logo.svg">
  {"".join(og_tags)}
  <style>{_GALLERY_CSS}</style>
</head>
<body>
  <nav id="topbar" class="topbar" aria-label="Album navigation">
    <div class="topbar-brand">
      <a href="{safe_home}" class="brand-pill" title="About Mirrormere">{_MIRRORMERE_MARK_SVG}<span>Mirrormere</span></a>
      <span class="topbar-title">{safe_title}</span>
    </div>
    <div class="topbar-actions">
      <button id="btn-share-top" class="tb-btn" type="button" title="Share Album">
        <span>&#8599;</span><span class="tb-label">Share</span>
      </button>
      <button id="btn-slideshow-top" class="tb-btn" type="button" title="Start Slideshow">
        <span>&#9654;</span><span class="tb-label">Slideshow</span>
      </button>
      <button id="btn-theme-toggle" class="tb-btn icon-only" type="button" title="Switch Light / Dark Theme" aria-label="Switch theme">&#9680;</button>
      {dl_all_tb_html}
    </div>
  </nav>

  <header id="top" class="{hero_class}">
    <div class="hero-slides">{"".join(hero_slides_html)}</div>
    <div class="hero-scrim"></div>
    <div class="hero-content">
      <div class="hero-copy">
        <div class="hero-kicker">{"".join(kicker_parts)}</div>
        <h1>{safe_title}</h1>
        {desc_html}
        <div class="hero-bar">
          <a href="#gallery" class="hero-cta primary">Browse Gallery &darr;</a>
          <button id="btn-slideshow-hero" class="hero-cta" type="button">&#9654; Slideshow</button>
          <button id="btn-share-hero" class="hero-cta" type="button">&#8599; Share</button>
          {dl_all_hero_html}
        </div>
      </div>
      {hero_reel_controls_html}
    </div>
  </header>

  <main id="gallery" class="gallery-shell">
    <div class="gallery-toolbar">
      <div id="gallery-summary">{html.escape(count_label)}</div>
      <div class="toolbar-right">
        {fav_dl_html}
        {fav_filter_html}
        <div class="filter-pills" role="tablist" aria-label="Gallery layout">
          <button id="layout-grid" class="filter-pill active" type="button" role="tab" aria-selected="true">Grid</button>
          <button id="layout-stream" class="filter-pill" type="button" role="tab" aria-selected="false">Editorial</button>
        </div>
      </div>
    </div>
    <div id="justified-grid" class="justified-grid">
      {"".join(tiles_html)}
    </div>
    <div id="empty-favs" class="empty-favs" style="display:none;">
      No favorites yet &mdash; tap the heart icon on any photo to highlight your picks.
    </div>
  </main>

  <footer class="gallery-footer">
    <a href="{safe_home}" class="footer-brand-link">
      {_MIRRORMERE_MARK_SVG}
      <span>Powered by Mirrormere &mdash; Learn more &rarr;</span>
    </a>
    <div style="display:flex;align-items:center;gap:0.85rem;flex-wrap:wrap;">
      <span>Original-quality private gallery</span>
      <button id="btn-shortcuts-footer" class="filter-pill" type="button" style="border:1px solid var(--border);">? Shortcuts</button>
    </div>
  </footer>

  <!-- In-Page Sharing Sheet Modal -->
  <div id="share-sheet" class="sheet-backdrop" role="dialog" aria-modal="true" aria-label="Share album or photo">
    <div class="sheet-card">
      <div class="sheet-head">
        <h2 id="sheet-title">Share Album</h2>
        <button id="sheet-close" class="sheet-close" type="button" aria-label="Close share sheet">&times;</button>
      </div>
      <div id="sheet-scope" class="sheet-scope" style="display:none;">
        <button id="scope-photo" class="scope-btn active" type="button">This Photo</button>
        <button id="scope-album" class="scope-btn" type="button">Whole Album</button>
      </div>
      <div class="sheet-url-row">
        <input id="sheet-url-input" class="sheet-url-input" type="text" readonly aria-label="Share URL">
        <button id="sheet-copy-btn" class="sheet-copy-btn" type="button">Copy Link</button>
      </div>
      <div class="sheet-channels">
        <button id="sheet-native-btn" class="channel-btn native" type="button" style="display:none;">&#8599; Share via Device (Messages / AirDrop / Apps)</button>
        <a id="sheet-sms" class="channel-btn" href="#">&#128172; Messages / SMS</a>
        <a id="sheet-wa" class="channel-btn" href="#" target="_blank" rel="noopener noreferrer">&#128241; WhatsApp</a>
        <a id="sheet-mail" class="channel-btn" href="#">&#9993; Email</a>
        <button id="sheet-copy-alt" class="channel-btn" type="button">&#128279; Copy Deep Link</button>
      </div>
      <div id="sheet-qr-panel" class="qr-panel" style="display:none;">
        <div class="qr-frame"><img id="sheet-qr-img" src="" alt="QR code for this album"></div>
        <div class="qr-copy">
          <strong>Scan to open on phone</strong>
          Point any phone camera at this QR code to open this gallery instantly &mdash; no app or login required.
        </div>
      </div>
    </div>
  </div>

  <!-- Keyboard Shortcuts Modal -->
  <div id="kbd-sheet" class="sheet-backdrop" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts">
    <div class="sheet-card" style="max-width:400px;">
      <div class="sheet-head">
        <h2>Keyboard &amp; Gestures</h2>
        <button id="kbd-close" class="sheet-close" type="button" aria-label="Close shortcuts">&times;</button>
      </div>
      <div class="kbd-list">
        <span class="kbd">&larr; / &rarr;</span><span>Previous / Next photo (or j / k, swipe)</span>
        <span class="kbd">Space</span><span>Play / Pause slideshow</span>
        <span class="kbd">Z</span><span>Zoom in / out (or double-click, scroll wheel)</span>
        <span class="kbd">H</span><span>Favorite / un-favorite photo</span>
        <span class="kbd">I</span><span>Toggle photo &amp; camera info drawer</span>
        <span class="kbd">S</span><span>Open Sharing Sheet</span>
        <span class="kbd">D</span><span>Download current photo</span>
        <span class="kbd">F</span><span>Fullscreen</span>
        <span class="kbd">Esc</span><span>Close lightbox or dialog</span>
      </div>
    </div>
  </div>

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
        <button id="lb-share" class="lb-btn" type="button" title="Share Photo (S)"><span>&#8599;</span><span class="lb-label">Share</span></button>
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

    if (CFG.beacon_url && navigator.sendBeacon) {{
      try {{ navigator.sendBeacon(CFG.beacon_url); }} catch (_) {{}}
    }}

    const updateTopbar = () => {{
      topbar.classList.toggle("scrolled", window.scrollY > 56);
    }};
    window.addEventListener("scroll", updateTopbar, {{ passive: true }});
    updateTopbar();

    const themeBtn = document.getElementById("btn-theme-toggle");
    if (themeBtn) {{
      themeBtn.addEventListener("click", () => {{
        const cur = document.documentElement.getAttribute("data-theme") || CFG.default_theme;
        const next = cur === "paper" ? "obsidian" : "paper";
        document.documentElement.setAttribute("data-theme", next);
      }});
    }}

    // Scrolling Hero Cover Reel
    const heroSlides = Array.from(document.querySelectorAll(".hero-slide"));
    const heroDots = Array.from(document.querySelectorAll(".hero-dot-btn"));
    const heroPauseBtn = document.getElementById("hero-pause");
    const heroPrevBtn = document.getElementById("hero-prev");
    const heroNextBtn = document.getElementById("hero-next");
    let heroIdx = 0;
    let heroPaused = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    let heroTimer = null;

    function setHeroSlide(idx) {{
      if (heroSlides.length <= 1) return;
      heroIdx = (idx + heroSlides.length) % heroSlides.length;
      heroSlides.forEach((s, i) => s.classList.toggle("active", i === heroIdx));
      heroDots.forEach((d, i) => d.classList.toggle("active", i === heroIdx));
    }}
    function restartHeroReel() {{
      if (heroTimer) {{ clearInterval(heroTimer); heroTimer = null; }}
      if (heroSlides.length <= 1 || heroPaused) return;
      heroTimer = setInterval(() => {{
        if (!document.hidden && !lb.classList.contains("open")) {{
          setHeroSlide(heroIdx + 1);
        }}
      }}, 6500);
    }}
    if (heroSlides.length > 1) {{
      heroDots.forEach((dot) => {{
        dot.addEventListener("click", () => {{
          setHeroSlide(Number(dot.dataset.heroDot || 0));
          restartHeroReel();
        }});
      }});
      if (heroPrevBtn) heroPrevBtn.addEventListener("click", () => {{ setHeroSlide(heroIdx - 1); restartHeroReel(); }});
      if (heroNextBtn) heroNextBtn.addEventListener("click", () => {{ setHeroSlide(heroIdx + 1); restartHeroReel(); }});
      if (heroPauseBtn) {{
        const syncHeroPauseUi = () => {{
          heroPauseBtn.innerHTML = heroPaused ? "&#9654;" : "&#10074;&#10074;";
          heroPauseBtn.setAttribute("aria-label", heroPaused ? "Resume hero slideshow" : "Pause hero slideshow");
        }};
        syncHeroPauseUi();
        heroPauseBtn.addEventListener("click", () => {{
          heroPaused = !heroPaused;
          syncHeroPauseUi();
          restartHeroReel();
        }});
      }}
      restartHeroReel();
    }}

    // Justified Grid + Editorial Stream Switcher
    const allTiles = Array.from(grid.querySelectorAll(".photo-tile"));
    let activeFilter = "all";
    let layoutMode = "grid";
    let favMine = new Set();
    let favCounts = {{}};
    let visitorName = localStorage.getItem("mm_share_visitor_name") || "";
    let promptedName = Boolean(visitorName);

    function visibleTiles() {{
      if (activeFilter !== "favs") return allTiles;
      return allTiles.filter((el) => favMine.has(Number(el.dataset.assetId)) || (favCounts[Number(el.dataset.assetId)] || 0) > 0);
    }}

    function layoutJustified() {{
      const vis = visibleTiles();
      const visSet = new Set(vis);
      allTiles.forEach((el) => {{
        el.style.display = visSet.has(el) ? "" : "none";
      }});
      if (emptyFavs) {{
        emptyFavs.style.display = (activeFilter === "favs" && vis.length === 0) ? "block" : "none";
      }}
      if (layoutMode === "stream") {{
        grid.classList.add("view-stream");
        return;
      }}
      grid.classList.remove("view-stream");
      const width = grid.clientWidth;
      if (width < 60) return;
      const gap = width < 640 ? 6 : 8;
      const targetH = width < 560 ? 195 : width < 960 ? 255 : width < 1400 ? 305 : 335;

      let row = [];
      let rowAspect = 0;

      const flushRow = (itemsRow, aspectSum, isLast) => {{
        if (!itemsRow.length) return;
        const gaps = gap * (itemsRow.length - 1);
        const avail = Math.max(100, width - gaps);
        let h = avail / aspectSum;
        if (isLast && h > targetH * 1.25) h = targetH;
        h = Math.max(130, Math.min(h, targetH * 1.65));
        let used = 0;
        itemsRow.forEach((entry, i) => {{
          let w = Math.floor(h * entry.aspect);
          if (!isLast && i === itemsRow.length - 1) w = Math.max(60, Math.floor(avail - used));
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

    const layoutGridBtn = document.getElementById("layout-grid");
    const layoutStreamBtn = document.getElementById("layout-stream");
    if (layoutGridBtn && layoutStreamBtn) {{
      layoutGridBtn.addEventListener("click", () => {{
        layoutMode = "grid";
        layoutGridBtn.classList.add("active");
        layoutStreamBtn.classList.remove("active");
        layoutJustified();
      }});
      layoutStreamBtn.addEventListener("click", () => {{
        layoutMode = "stream";
        layoutStreamBtn.classList.add("active");
        layoutGridBtn.classList.remove("active");
        layoutJustified();
      }});
    }}

    // Guest Favorites + Download My Favorites (.zip)
    const favDlBtn = document.getElementById("btn-download-favs");
    const favDlLabel = document.getElementById("btn-download-favs-label");

    function renderFavBadges() {{
      const favCountEl = document.getElementById("filter-fav-count");
      let totalPickedAssets = 0;
      const favIds = [];
      allTiles.forEach((tile) => {{
        const aid = Number(tile.dataset.assetId);
        const mine = favMine.has(aid);
        const cnt = favCounts[aid] || 0;
        if (mine || cnt > 0) {{
          totalPickedAssets += 1;
          favIds.push(aid);
        }}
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
      if (favDlBtn && CFG.download_all_url) {{
        const dlIds = favMine.size > 0 ? Array.from(favMine) : favIds;
        if (dlIds.length > 0) {{
          favDlBtn.href = CFG.download_all_url + "?assets=" + dlIds.join(",");
          if (favDlLabel) {{
            favDlLabel.textContent = "Download " + dlIds.length + (dlIds.length === 1 ? " Favorite (.zip)" : " Favorites (.zip)");
          }}
          favDlBtn.classList.add("visible");
        }} else {{
          favDlBtn.classList.remove("visible");
        }}
      }}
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

    // In-Page Sharing Sheet
    const shareSheet = document.getElementById("share-sheet");
    const sheetTitle = document.getElementById("sheet-title");
    const sheetScope = document.getElementById("sheet-scope");
    const scopePhotoBtn = document.getElementById("scope-photo");
    const scopeAlbumBtn = document.getElementById("scope-album");
    const sheetUrlInput = document.getElementById("sheet-url-input");
    const sheetCopyBtn = document.getElementById("sheet-copy-btn");
    const sheetCopyAlt = document.getElementById("sheet-copy-alt");
    const sheetNativeBtn = document.getElementById("sheet-native-btn");
    const sheetSms = document.getElementById("sheet-sms");
    const sheetWa = document.getElementById("sheet-wa");
    const sheetMail = document.getElementById("sheet-mail");
    const sheetQrPanel = document.getElementById("sheet-qr-panel");
    const sheetQrImg = document.getElementById("sheet-qr-img");

    let shareTargetItem = null;
    let shareScopeMode = "album";

    function canonicalAlbumUrl() {{
      if (CFG.share_url && /^https?:\\/\\//i.test(CFG.share_url)) return CFG.share_url;
      return window.location.origin + window.location.pathname;
    }}

    function currentShareTargetUrl() {{
      const base = canonicalAlbumUrl();
      if (shareScopeMode === "photo" && shareTargetItem) {{
        return base + "#photo=" + shareTargetItem.id;
      }}
      return base;
    }}

    function refreshShareSheetUi() {{
      const url = currentShareTargetUrl();
      const label = shareScopeMode === "photo" && shareTargetItem
        ? (shareTargetItem.caption || CFG.title)
        : CFG.title;
      const msg = label + " — " + url;
      sheetTitle.textContent = shareScopeMode === "photo" ? "Share Photo" : "Share Album";
      sheetUrlInput.value = url;
      sheetCopyBtn.textContent = "Copy Link";
      sheetSms.href = "sms:?&body=" + encodeURIComponent(msg);
      sheetWa.href = "https://wa.me/?text=" + encodeURIComponent(msg);
      sheetMail.href = "mailto:?subject=" + encodeURIComponent(label) + "&body=" + encodeURIComponent("Take a look at these photos: " + url);
      if (sheetNativeBtn) {{
        sheetNativeBtn.style.display = typeof navigator.share === "function" ? "inline-flex" : "none";
      }}
      if (CFG.qr_base_url && sheetQrPanel && sheetQrImg) {{
        const qrUrl = shareScopeMode === "photo" && shareTargetItem
          ? CFG.qr_base_url + "?photo=" + encodeURIComponent(String(shareTargetItem.id))
          : CFG.qr_base_url;
        sheetQrImg.src = qrUrl;
        sheetQrPanel.style.display = "flex";
      }}
      if (scopePhotoBtn && scopeAlbumBtn) {{
        scopePhotoBtn.classList.toggle("active", shareScopeMode === "photo");
        scopeAlbumBtn.classList.toggle("active", shareScopeMode === "album");
      }}
    }}

    function openShareSheet(item) {{
      shareTargetItem = item || null;
      shareScopeMode = item ? "photo" : "album";
      if (sheetScope) sheetScope.style.display = item ? "grid" : "none";
      refreshShareSheetUi();
      shareSheet.classList.add("open");
    }}
    function closeShareSheet() {{
      shareSheet.classList.remove("open");
    }}
    async function copyShareUrl(btnEl) {{
      const url = currentShareTargetUrl();
      try {{
        await navigator.clipboard.writeText(url);
      }} catch (_) {{
        sheetUrlInput.select();
        document.execCommand("copy");
      }}
      const orig = btnEl.textContent;
      btnEl.textContent = "Copied!";
      setTimeout(() => {{ btnEl.textContent = orig; }}, 1800);
    }}

    if (scopePhotoBtn) scopePhotoBtn.addEventListener("click", () => {{ shareScopeMode = "photo"; refreshShareSheetUi(); }});
    if (scopeAlbumBtn) scopeAlbumBtn.addEventListener("click", () => {{ shareScopeMode = "album"; refreshShareSheetUi(); }});
    if (sheetCopyBtn) sheetCopyBtn.addEventListener("click", () => copyShareUrl(sheetCopyBtn));
    if (sheetCopyAlt) sheetCopyAlt.addEventListener("click", () => copyShareUrl(sheetCopyAlt));
    document.getElementById("sheet-close").addEventListener("click", closeShareSheet);
    shareSheet.addEventListener("click", (ev) => {{ if (ev.target === shareSheet) closeShareSheet(); }});

    if (sheetNativeBtn) {{
      sheetNativeBtn.addEventListener("click", async () => {{
        const url = currentShareTargetUrl();
        const titleTxt = shareScopeMode === "photo" && shareTargetItem
          ? (shareTargetItem.caption || CFG.title)
          : CFG.title;
        try {{
          if (
            shareScopeMode === "photo" &&
            shareTargetItem &&
            shareTargetItem.media_type !== "video" &&
            shareTargetItem.download_src &&
            typeof navigator.canShare === "function"
          ) {{
            try {{
              const resp = await fetch(shareTargetItem.src_1280 || shareTargetItem.download_src);
              const blob = await resp.blob();
              const file = new File([blob], shareTargetItem.filename || "photo.jpg", {{ type: blob.type || "image/jpeg" }});
              if (navigator.canShare({{ files: [file] }})) {{
                await navigator.share({{ title: titleTxt, text: url, files: [file] }});
                closeShareSheet();
                return;
              }}
            }} catch (_) {{}}
          }}
          await navigator.share({{ title: titleTxt, text: titleTxt, url }});
          closeShareSheet();
        }} catch (_) {{}}
      }});
    }}

    const btnShareTop = document.getElementById("btn-share-top");
    const btnShareHero = document.getElementById("btn-share-hero");
    if (btnShareTop) btnShareTop.addEventListener("click", () => openShareSheet(null));
    if (btnShareHero) btnShareHero.addEventListener("click", () => openShareSheet(null));

    const kbdSheet = document.getElementById("kbd-sheet");
    const openKbd = () => kbdSheet && kbdSheet.classList.add("open");
    const closeKbd = () => kbdSheet && kbdSheet.classList.remove("open");
    const kbdFooterBtn = document.getElementById("btn-shortcuts-footer");
    if (kbdFooterBtn) kbdFooterBtn.addEventListener("click", openKbd);
    document.getElementById("kbd-close").addEventListener("click", closeKbd);
    kbdSheet.addEventListener("click", (ev) => {{ if (ev.target === kbdSheet) closeKbd(); }});

    // Pro Fullscreen Lightbox
    let currentIndex = 0;
    let zoom = 1;
    let panX = 0;
    let panY = 0;
    let slideshowTimer = null;
    let progressRaf = null;
    let slideStartTs = 0;
    const SLIDE_MS = 4500;
    const preloaded = new Map();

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

    function escapeHtml(s) {{
      return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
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

    function showIndex(idx, syncHash = true) {{
      if (!ITEMS.length) return;
      currentIndex = (idx + ITEMS.length) % ITEMS.length;
      const item = ITEMS[currentIndex];
      resetZoom();

      if (item.dominant && /^#[0-9a-f]{{6}}$/i.test(item.dominant)) {{
        lb.style.background = `radial-gradient(circle at 50% 45%, ${{item.dominant}}33 0%, rgba(5, 6, 10, 0.97) 68%)`;
      }}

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
      if (syncHash && history.replaceState) {{
        history.replaceState(null, "", "#photo=" + item.id);
      }}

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
      if (location.hash.startsWith("#photo=") && history.replaceState) {{
        history.replaceState(null, "", location.pathname + location.search);
      }}
    }}

    allTiles.forEach((tile) => {{
      tile.addEventListener("click", () => showIndex(Number(tile.dataset.idx || 0)));
      const favBtn = tile.querySelector(".tile-fav");
      if (favBtn) {{
        favBtn.addEventListener("click", (ev) => {{
          ev.stopPropagation();
          toggleFavorite(Number(favBtn.dataset.favId));
        }});
      }}
      const shBtn = tile.querySelector(".tile-share");
      if (shBtn) {{
        shBtn.addEventListener("click", (ev) => {{
          ev.stopPropagation();
          const idx = Number(shBtn.dataset.shareIdx || 0);
          openShareSheet(ITEMS[idx] || null);
        }});
      }}
    }});

    document.getElementById("lb-close").addEventListener("click", closeLb);
    document.getElementById("lb-prev").addEventListener("click", () => {{ stopSlideshow(); showIndex(currentIndex - 1); }});
    document.getElementById("lb-next").addEventListener("click", () => {{ stopSlideshow(); showIndex(currentIndex + 1); }});
    document.getElementById("lb-share").addEventListener("click", () => openShareSheet(ITEMS[currentIndex] || null));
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

    document.addEventListener("keydown", (ev) => {{
      if (ev.target && (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA")) return;
      if (ev.key === "Escape") {{
        if (shareSheet.classList.contains("open")) {{ closeShareSheet(); return; }}
        if (kbdSheet.classList.contains("open")) {{ closeKbd(); return; }}
        if (lb.classList.contains("open")) closeLb();
        return;
      }}
      if (ev.key === "?") {{
        ev.preventDefault();
        if (kbdSheet.classList.contains("open")) closeKbd(); else openKbd();
        return;
      }}
      if (ev.key === "s" || ev.key === "S") {{
        if (!shareSheet.classList.contains("open")) {{
          openShareSheet(lb.classList.contains("open") ? (ITEMS[currentIndex] || null) : null);
        }}
        return;
      }}
      if (!lb.classList.contains("open")) return;
      if (ev.key === "ArrowLeft" || ev.key === "k") {{ stopSlideshow(); showIndex(currentIndex - 1); }}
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

    function checkPhotoHash() {{
      const m = /^#photo=(\\d+)$/.exec(location.hash || "");
      if (!m) return;
      const targetId = Number(m[1]);
      const foundIdx = ITEMS.findIndex((it) => Number(it.id) === targetId);
      if (foundIdx >= 0) showIndex(foundIdx, false);
    }}
    window.addEventListener("hashchange", checkPhotoHash);
    checkPhotoHash();
  }})();
  </script>
</body>
</html>
"""
