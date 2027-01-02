"""Mirrormere Editorial Public Share Gallery & Pro Lightbox HTML Shell Renderer.

Emits minimal, CSP-strict HTML shells with zero inline executable JavaScript:
- External Vite-built CSS & JS bundles served from /s/static/ (or ./static/ in static exports)
- Server data passed safely via <script type="application/json" id="mm-share-config">
- Zero inline onclick/onload handlers (100% compatible with script-src 'self')
- 3 curated themes (Mirrormere Obsidian, Editorial Paper, Cinema Minimal) + live visitor toggle
- Scrolling Hero Cover reel, In-Page Share Sheet + QR, Justified Grid + Editorial Stream,
  0ms pre-decoded fullscreen lightbox, Guest Favorites, Guest Proofing Notes & Pick Goal
"""

from __future__ import annotations

import html
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_MIRRORMERE_MARK_SVG = """<svg viewBox="0 0 128 128" width="18" height="18" fill="none" aria-hidden="true"><circle cx="64" cy="64" r="46" stroke="currentColor" stroke-width="9"/><circle cx="64" cy="64" r="26" stroke="currentColor" stroke-width="5" stroke-opacity="0.75"/><path d="M28 76 C44 66, 84 66, 100 76" stroke="currentColor" stroke-width="6" stroke-linecap="round"/><circle cx="50" cy="48" r="7" fill="currentColor"/></svg>"""

SHARE_STATIC_ASSET_MIME_TYPES: dict[str, str] = {
    "share-gallery.js": "application/javascript; charset=utf-8",
    "share-gallery.css": "text/css; charset=utf-8",
    "public-home.js": "application/javascript; charset=utf-8",
    "public-home.css": "text/css; charset=utf-8",
    "offline-gallery.js": "application/javascript; charset=utf-8",
    "offline-gallery.css": "text/css; charset=utf-8",
}


def get_share_static_dir() -> Path:
    """Return the resolved path to the committed Vite-built static share bundles."""
    return (Path(__file__).resolve().parents[2] / "static" / "share").resolve()


@lru_cache(maxsize=16)
def read_share_static_asset(asset_name: str) -> str:
    """Read an allowlisted Vite-built static share bundle as UTF-8 text."""
    if asset_name not in SHARE_STATIC_ASSET_MIME_TYPES:
        raise ValueError(f"Unsupported static share asset: {asset_name!r}")
    static_dir = get_share_static_dir()
    candidate = (static_dir / asset_name).resolve()
    if not candidate.is_relative_to(static_dir) or not candidate.is_file():
        raise FileNotFoundError(f"Missing built share static asset: {candidate}")
    return candidate.read_text(encoding="utf-8")


def safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for <script type="application/json"> embedding without breakout."""
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _normalize_static_base(static_base_url: str) -> str:
    cleaned = (static_base_url or "/s/static").strip().rstrip("/")
    return cleaned or "/s/static"


def _format_duration_label(seconds: float | None) -> str:
    if seconds is None or seconds <= 0:
        return "0:00"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def _select_hero_slide_indices(
    js_items: list[dict[str, Any]],
    cover_index: int,
    max_slides: int = 6,
) -> list[int]:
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
    static_base_url: str = "/s/static",
) -> str:
    """Render a CSP-strict Mirrormere password prompt page for protected shared links."""
    safe_title = html.escape(title)
    safe_action = html.escape(unlock_action, quote=True)
    safe_home = html.escape(home_url, quote=True)
    safe_theme = theme if theme in ("obsidian", "paper", "cinema") else "obsidian"
    safe_static = html.escape(_normalize_static_base(static_base_url), quote=True)
    err_html = f'<div class="lock-err">{html.escape(error_message)}</div>' if error_message else ""
    return f"""<!DOCTYPE html>
<html lang="en" data-theme="{safe_theme}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow">
  <title>{safe_title} — Protected Album</title>
  <link rel="stylesheet" href="{safe_static}/share-gallery.css">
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
    static_base_url: str = "/s/static",
    pick_goal_count: int | None = None,
) -> str:
    """Render a CSP-strict Mirrormere editorial photo & video gallery HTML shell."""
    safe_title = html.escape(title)
    safe_theme = theme if theme in ("obsidian", "paper", "cinema") else "obsidian"
    safe_home = html.escape(home_url, quote=True)
    safe_static = html.escape(_normalize_static_base(static_base_url), quote=True)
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
            f'<a class="tile-action tile-dl" href="{html.escape(dl_src, quote=True)}" '
            f'download="{html.escape(fname, quote=True)}" title="Download" '
            f'aria-label="Download {html.escape(fname, quote=True)}">&#8595;</a>'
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
  <img src="{html.escape(src_640, quote=True)}" {srcset_attr} alt="{html.escape(caption or fname, quote=True)}" loading="lazy" decoding="async">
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
    norm_pick_goal = int(pick_goal_count) if (pick_goal_count is not None and int(pick_goal_count) > 0) else None
    pick_goal_html = (
        f'<div id="pick-goal-pill" class="pick-goal-pill" aria-live="polite">'
        f'<span id="pick-goal-text">0 / {norm_pick_goal} picks</span>'
        f'<span class="pick-goal-track"><span id="pick-goal-fill" class="pick-goal-fill"></span></span>'
        f"</div>"
        if (allow_favorites and norm_pick_goal is not None)
        else ""
    )
    fav_filter_html = (
        """<div class="filter-pills" role="tablist" aria-label="Filter gallery">
          <button id="filter-all" class="filter-pill active" type="button" role="tab" aria-selected="true">All</button>
          <button id="filter-favs" class="filter-pill" type="button" role="tab" aria-selected="false">
            <span class="fav-heart-accent">&#9829;</span>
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

    safe_payload = safe_json_for_script(
        {
            "config": {
                "title": title,
                "allow_download": bool(allow_download),
                "allow_favorites": bool(allow_favorites),
                "favorites_url": favorites_url,
                "download_all_url": download_all_url,
                "beacon_url": beacon_url,
                "share_url": og_url,
                "qr_base_url": qr_base_url,
                "default_theme": safe_theme,
                "pick_goal_count": norm_pick_goal,
            },
            "items": js_items,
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
  <link rel="stylesheet" href="{safe_static}/share-gallery.css">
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
      <div class="toolbar-left">
        <div id="gallery-summary">{html.escape(count_label)}</div>
        {pick_goal_html}
      </div>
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
    <div id="empty-favs" class="empty-favs">
      No favorites yet &mdash; tap the heart icon on any photo to highlight your picks.
    </div>
  </main>

  <footer class="gallery-footer">
    <a href="{safe_home}" class="footer-brand-link">
      {_MIRRORMERE_MARK_SVG}
      <span>Powered by Mirrormere &mdash; Learn more &rarr;</span>
    </a>
    <div class="footer-meta-group">
      <span>Original-quality private gallery</span>
      <button id="btn-shortcuts-footer" class="filter-pill outlined" type="button">? Shortcuts</button>
    </div>
  </footer>

  <!-- In-Page Sharing Sheet Modal -->
  <div id="share-sheet" class="sheet-backdrop" role="dialog" aria-modal="true" aria-label="Share album or photo">
    <div class="sheet-card">
      <div class="sheet-head">
        <h2 id="sheet-title">Share Album</h2>
        <button id="sheet-close" class="sheet-close" type="button" aria-label="Close share sheet">&times;</button>
      </div>
      <div id="sheet-scope" class="sheet-scope">
        <button id="scope-photo" class="scope-btn active" type="button">This Photo</button>
        <button id="scope-album" class="scope-btn" type="button">Whole Album</button>
      </div>
      <div class="sheet-url-row">
        <input id="sheet-url-input" class="sheet-url-input" type="text" readonly aria-label="Share URL">
        <button id="sheet-copy-btn" class="sheet-copy-btn" type="button">Copy Link</button>
      </div>
      <div class="sheet-channels">
        <button id="sheet-native-btn" class="channel-btn native" type="button">&#8599; Share via Device (Messages / AirDrop / Apps)</button>
        <a id="sheet-sms" class="channel-btn" href="#">&#128172; Messages / SMS</a>
        <a id="sheet-wa" class="channel-btn" href="#" target="_blank" rel="noopener noreferrer">&#128241; WhatsApp</a>
        <a id="sheet-mail" class="channel-btn" href="#">&#9993; Email</a>
        <button id="sheet-copy-alt" class="channel-btn" type="button">&#128279; Copy Deep Link</button>
      </div>
      <div id="sheet-qr-panel" class="qr-panel">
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
    <div class="sheet-card compact">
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
    <button id="visitor-name-save" class="tb-btn tb-btn-compact primary" type="button">Save</button>
    <button id="visitor-name-skip" class="tb-btn tb-btn-compact icon-only" type="button" aria-label="Dismiss">&times;</button>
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
          <video id="lb-video" controls playsinline preload="metadata"></video>
        </div>
        <button id="lb-next" class="lb-nav next" type="button" aria-label="Next">&#8250;</button>
      </div>
      <aside id="lb-info" class="lb-info" aria-label="Photo details">
        <div id="lb-info-inner" class="lb-info-inner"></div>
      </aside>
    </div>
    <div id="lb-strip" class="lb-strip" aria-label="Album filmstrip"></div>
  </div>

  <script type="application/json" id="mm-share-config">{safe_payload}</script>
  <script defer src="{safe_static}/share-gallery.js"></script>
</body>
</html>
"""
