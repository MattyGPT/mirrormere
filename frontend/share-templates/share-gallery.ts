import './share-gallery.css';

interface ShareExifInfo {
  camera?: string;
  lens?: string;
  focal?: string;
  aperture?: string;
  shutter?: string;
  iso?: string;
}

interface ShareGalleryItem {
  id: number;
  src: string;
  src_640: string;
  src_1280: string;
  src_2560: string;
  video_src: string | null;
  download_src: string | null;
  filename: string;
  caption: string;
  date: string;
  width: number;
  height: number;
  aspect: number;
  media_type: string;
  duration_label: string | null;
  dominant: string;
  exif: ShareExifInfo | null;
}

interface ShareGalleryConfig {
  title: string;
  allow_download: boolean;
  allow_favorites: boolean;
  favorites_url: string | null;
  download_all_url: string | null;
  beacon_url: string | null;
  share_url: string | null;
  qr_base_url: string | null;
  default_theme: string;
  pick_goal_count?: number | null;
}

interface ShareBootstrapPayload {
  config: ShareGalleryConfig;
  items: ShareGalleryItem[];
}

interface FavoritesSummaryResponse {
  mine?: number[];
  counts?: Record<string, number>;
  visitor_name?: string | null;
}

interface FavoriteToggleResponse {
  favorited?: boolean;
  count?: number;
}

function readBootstrapPayload(): ShareBootstrapPayload | null {
  const el = document.getElementById('mm-share-config');
  if (!el || !el.textContent) return null;
  try {
    const parsed = JSON.parse(el.textContent) as Partial<ShareBootstrapPayload>;
    if (!parsed || typeof parsed !== 'object' || !parsed.config) return null;
    return {
      config: parsed.config,
      items: Array.isArray(parsed.items) ? parsed.items : [],
    };
  } catch {
    return null;
  }
}

function escapeHtml(value: string): string {
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function initShareGallery(): void {
  const payload = readBootstrapPayload();
  if (!payload) return;

  const ITEMS = payload.items;
  const CFG = payload.config;

  const grid = document.getElementById('justified-grid');
  const topbar = document.getElementById('topbar');
  const lb = document.getElementById('lightbox');
  const lbStage = document.getElementById('lb-stage');
  const lbWrap = document.getElementById('lb-media-wrap');
  const lbImg = document.getElementById('lb-img') as HTMLImageElement | null;
  const lbVideo = document.getElementById('lb-video') as HTMLVideoElement | null;
  const lbIndex = document.getElementById('lb-index');
  const lbCap = document.getElementById('lb-caption');
  const lbDl = document.getElementById('lb-dl') as HTMLAnchorElement | null;
  const lbFav = document.getElementById('lb-fav');
  const lbFavIco = document.getElementById('lb-fav-ico');
  const lbFavCnt = document.getElementById('lb-fav-cnt');
  const lbInfo = document.getElementById('lb-info');
  const lbInfoBtn = document.getElementById('lb-info-btn');
  const lbInfoInner = document.getElementById('lb-info-inner');
  const lbStrip = document.getElementById('lb-strip');
  const lbProgress = document.getElementById('lb-progress');
  const lbPlayIco = document.getElementById('lb-play-ico');
  const lbPlayBtn = document.getElementById('lb-play');
  const emptyFavs = document.getElementById('empty-favs');

  if (!grid || !topbar || !lb || !lbStage || !lbWrap || !lbImg || !lbVideo) return;

  const pageLoadStartedAt = Date.now();
  const seenLightboxAssets = new Set<number>();
  let dwellReported = false;

  function detectScreenBucket(): string {
    const w = window.innerWidth || 0;
    if (w >= 2560) return '4k+';
    if (w >= 1024) return 'desktop';
    if (w >= 640) return 'tablet';
    return 'mobile';
  }

  function readUtmParams(): Record<string, string> {
    try {
      const qs = new URLSearchParams(window.location.search);
      const out: Record<string, string> = {};
      const src = qs.get('utm_source');
      const med = qs.get('utm_medium');
      const cmp = qs.get('utm_campaign');
      if (src) out.utm_source = src.slice(0, 64);
      if (med) out.utm_medium = med.slice(0, 64);
      if (cmp) out.utm_campaign = cmp.slice(0, 80);
      return out;
    } catch {
      return {};
    }
  }

  function sendGalleryBeacon(eventType: string, extra?: Record<string, unknown>): void {
    if (!CFG.beacon_url || typeof navigator.sendBeacon !== 'function') return;
    try {
      const body = JSON.stringify({
        event_type: eventType,
        ...(extra || {}),
      });
      navigator.sendBeacon(CFG.beacon_url, new Blob([body], { type: 'application/json' }));
    } catch {
      // Ignore beacon transport failures
    }
  }

  sendGalleryBeacon('page_view', {
    referrer: document.referrer || '',
    screen_bucket: detectScreenBucket(),
    ...readUtmParams(),
  });

  const flushDwell = (): void => {
    if (dwellReported) return;
    const elapsed = Date.now() - pageLoadStartedAt;
    if (elapsed >= 1500) {
      dwellReported = true;
      sendGalleryBeacon('engagement', { duration_ms: elapsed });
    }
  };
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushDwell();
  });
  window.addEventListener('pagehide', flushDwell);

  if (lbDl) {
    lbDl.addEventListener('click', () => {
      const cur = ITEMS[currentIndex];
      if (cur) {
        sendGalleryBeacon('photo_download', {
          asset_id: cur.id,
          meta: { filename: cur.filename },
        });
      }
    });
  }
  document.getElementById('btn-download-all')?.addEventListener('click', () => {
    sendGalleryBeacon('zip_download', { meta: { favorites_only: false } });
  });
  document.getElementById('btn-download-favs')?.addEventListener('click', () => {
    sendGalleryBeacon('zip_download', { meta: { favorites_only: true } });
  });

  const updateTopbar = (): void => {
    topbar.classList.toggle('scrolled', window.scrollY > 56);
  };
  window.addEventListener('scroll', updateTopbar, { passive: true });
  updateTopbar();

  const themeBtn = document.getElementById('btn-theme-toggle');
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const cur = document.documentElement.getAttribute('data-theme') || CFG.default_theme;
      const next = cur === 'paper' ? 'obsidian' : 'paper';
      document.documentElement.setAttribute('data-theme', next);
    });
  }

  // Scrolling Hero Cover Reel
  const heroSlides = Array.from(document.querySelectorAll<HTMLElement>('.hero-slide'));
  const heroDots = Array.from(document.querySelectorAll<HTMLButtonElement>('.hero-dot-btn'));
  const heroPauseBtn = document.getElementById('hero-pause');
  const heroPrevBtn = document.getElementById('hero-prev');
  const heroNextBtn = document.getElementById('hero-next');
  let heroIdx = 0;
  let heroPaused = Boolean(
    window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches,
  );
  let heroTimer: number | null = null;

  function setHeroSlide(idx: number): void {
    if (heroSlides.length <= 1) return;
    heroIdx = (idx + heroSlides.length) % heroSlides.length;
    heroSlides.forEach((s, i) => s.classList.toggle('active', i === heroIdx));
    heroDots.forEach((d, i) => d.classList.toggle('active', i === heroIdx));
  }

  function restartHeroReel(): void {
    if (heroTimer !== null) {
      window.clearInterval(heroTimer);
      heroTimer = null;
    }
    if (heroSlides.length <= 1 || heroPaused) return;
    heroTimer = window.setInterval(() => {
      if (!document.hidden && !lb?.classList.contains('open')) {
        setHeroSlide(heroIdx + 1);
      }
    }, 6500);
  }

  if (heroSlides.length > 1) {
    heroDots.forEach((dot) => {
      dot.addEventListener('click', () => {
        setHeroSlide(Number(dot.dataset.heroDot || 0));
        restartHeroReel();
      });
    });
    if (heroPrevBtn) {
      heroPrevBtn.addEventListener('click', () => {
        setHeroSlide(heroIdx - 1);
        restartHeroReel();
      });
    }
    if (heroNextBtn) {
      heroNextBtn.addEventListener('click', () => {
        setHeroSlide(heroIdx + 1);
        restartHeroReel();
      });
    }
    if (heroPauseBtn) {
      const syncHeroPauseUi = (): void => {
        heroPauseBtn.textContent = heroPaused ? '\u25B6' : '\u275A\u275A';
        heroPauseBtn.setAttribute(
          'aria-label',
          heroPaused ? 'Resume hero slideshow' : 'Pause hero slideshow',
        );
      };
      syncHeroPauseUi();
      heroPauseBtn.addEventListener('click', () => {
        heroPaused = !heroPaused;
        syncHeroPauseUi();
        restartHeroReel();
      });
    }
    restartHeroReel();
  }

  // Smooth tile image reveal (CSP-safe replacement for inline onload)
  const allTiles = Array.from(grid.querySelectorAll<HTMLElement>('.photo-tile'));
  allTiles.forEach((tile) => {
    const img = tile.querySelector<HTMLImageElement>('img');
    if (img) {
      if (img.complete && img.naturalWidth > 0) {
        img.classList.add('loaded');
      } else {
        img.addEventListener('load', () => img.classList.add('loaded'), { once: true });
        img.addEventListener('error', () => img.classList.add('loaded'), { once: true });
      }
    }
    const dlLink = tile.querySelector<HTMLAnchorElement>('.tile-dl');
    if (dlLink) {
      dlLink.addEventListener('click', (ev) => ev.stopPropagation());
    }
  });

  // Justified Grid + Editorial Stream Switcher
  let activeFilter: 'all' | 'favs' = 'all';
  let layoutMode: 'grid' | 'stream' = 'grid';
  let favMine = new Set<number>();
  let favCounts: Record<number, number> = {};
  let visitorName = '';
  try {
    visitorName = localStorage.getItem('mm_share_visitor_name') || '';
  } catch {
    visitorName = '';
  }
  let promptedName = Boolean(visitorName);

  const notesStorageKey = `mm_share_notes:${window.location.pathname}`;
  const guestNotes = new Map<number, string>();
  try {
    const rawNotes = localStorage.getItem(notesStorageKey);
    if (rawNotes) {
      const parsed = JSON.parse(rawNotes) as Record<string, string>;
      Object.entries(parsed).forEach(([k, v]) => {
        if (typeof v === 'string' && v.trim()) {
          guestNotes.set(Number(k), v);
        }
      });
    }
  } catch {
    // Ignore storage read failures
  }

  function persistGuestNotes(): void {
    try {
      const out: Record<string, string> = {};
      guestNotes.forEach((v, k) => {
        if (v.trim()) out[String(k)] = v;
      });
      localStorage.setItem(notesStorageKey, JSON.stringify(out));
    } catch {
      // Ignore storage write failures
    }
  }

  function visibleTiles(): HTMLElement[] {
    if (activeFilter !== 'favs') return allTiles;
    return allTiles.filter((el) => {
      const aid = Number(el.dataset.assetId);
      return favMine.has(aid) || (favCounts[aid] || 0) > 0;
    });
  }

  function layoutJustified(): void {
    if (!grid) return;
    const vis = visibleTiles();
    const visSet = new Set(vis);
    allTiles.forEach((el) => {
      el.style.display = visSet.has(el) ? '' : 'none';
    });
    if (emptyFavs) {
      emptyFavs.style.display = activeFilter === 'favs' && vis.length === 0 ? 'block' : 'none';
    }
    if (layoutMode === 'stream') {
      grid.classList.add('view-stream');
      return;
    }
    grid.classList.remove('view-stream');
    const width = grid.clientWidth;
    if (width < 60) return;
    const gap = width < 640 ? 6 : 8;
    const targetH = width < 560 ? 195 : width < 960 ? 255 : width < 1400 ? 305 : 335;

    let row: Array<{ el: HTMLElement; aspect: number }> = [];
    let rowAspect = 0;

    const flushRow = (
      itemsRow: Array<{ el: HTMLElement; aspect: number }>,
      aspectSum: number,
      isLast: boolean,
    ): void => {
      if (!itemsRow.length) return;
      const gaps = gap * (itemsRow.length - 1);
      const avail = Math.max(100, width - gaps);
      let h = avail / aspectSum;
      if (isLast && h > targetH * 1.25) h = targetH;
      h = Math.max(130, Math.min(h, targetH * 1.65));
      let used = 0;
      itemsRow.forEach((entry, i) => {
        let w = Math.floor(h * entry.aspect);
        if (!isLast && i === itemsRow.length - 1) w = Math.max(60, Math.floor(avail - used));
        used += w;
        entry.el.style.width = `${w}px`;
        entry.el.style.height = `${Math.round(h)}px`;
      });
    };

    for (const el of vis) {
      const aspect = Math.max(0.35, Math.min(4.0, Number(el.dataset.aspect || 1.5)));
      row.push({ el, aspect });
      rowAspect += aspect;
      const estWidth = rowAspect * targetH + gap * (row.length - 1);
      if (estWidth >= width) {
        flushRow(row, rowAspect, false);
        row = [];
        rowAspect = 0;
      }
    }
    flushRow(row, rowAspect, true);
    grid.classList.add('is-laid-out');
  }

  if (typeof ResizeObserver !== 'undefined') {
    new ResizeObserver(() => layoutJustified()).observe(grid);
  } else {
    window.addEventListener('resize', layoutJustified);
  }
  layoutJustified();

  const layoutGridBtn = document.getElementById('layout-grid');
  const layoutStreamBtn = document.getElementById('layout-stream');
  if (layoutGridBtn && layoutStreamBtn) {
    layoutGridBtn.addEventListener('click', () => {
      layoutMode = 'grid';
      layoutGridBtn.classList.add('active');
      layoutGridBtn.setAttribute('aria-selected', 'true');
      layoutStreamBtn.classList.remove('active');
      layoutStreamBtn.setAttribute('aria-selected', 'false');
      layoutJustified();
    });
    layoutStreamBtn.addEventListener('click', () => {
      layoutMode = 'stream';
      layoutStreamBtn.classList.add('active');
      layoutStreamBtn.setAttribute('aria-selected', 'true');
      layoutGridBtn.classList.remove('active');
      layoutGridBtn.setAttribute('aria-selected', 'false');
      layoutJustified();
    });
  }

  // Guest Favorites + Pick-Goal Progress + Download My Favorites (.zip)
  const favDlBtn = document.getElementById('btn-download-favs') as HTMLAnchorElement | null;
  const favDlLabel = document.getElementById('btn-download-favs-label');
  const pickGoalPill = document.getElementById('pick-goal-pill');
  const pickGoalText = document.getElementById('pick-goal-text');
  const pickGoalFill = document.getElementById('pick-goal-fill');

  let currentIndex = 0;

  function updatePickGoalUi(): void {
    const goal = typeof CFG.pick_goal_count === 'number' ? CFG.pick_goal_count : 0;
    if (!pickGoalPill || !pickGoalText || !pickGoalFill || goal <= 0) return;
    const count = favMine.size;
    const pct = Math.min(100, Math.round((count / goal) * 100));
    pickGoalText.textContent = `${count} / ${goal} picks`;
    pickGoalFill.style.width = `${pct}%`;
    pickGoalPill.classList.toggle('goal-met', count === goal);
    pickGoalPill.classList.toggle('goal-over', count > goal);
  }

  function updateLbFavButton(aid: number): void {
    if (!lbFav) return;
    const mine = favMine.has(Number(aid));
    const cnt = favCounts[Number(aid)] || 0;
    lbFav.classList.toggle('hearted', mine);
    if (lbFavIco) lbFavIco.textContent = mine ? '\u2665' : '\u2661';
    if (lbFavCnt) lbFavCnt.textContent = cnt > 0 ? String(cnt) : 'Favorite';
  }

  function renderFavBadges(): void {
    const favCountEl = document.getElementById('filter-fav-count');
    let totalPickedAssets = 0;
    const favIds: number[] = [];
    allTiles.forEach((tile) => {
      const aid = Number(tile.dataset.assetId);
      const mine = favMine.has(aid);
      const cnt = favCounts[aid] || 0;
      if (mine || cnt > 0) {
        totalPickedAssets += 1;
        favIds.push(aid);
      }
      tile.classList.toggle('has-fav', mine || cnt > 0);
      const btn = tile.querySelector<HTMLButtonElement>('.tile-fav');
      if (btn) {
        btn.classList.toggle('hearted', mine);
        const ico = btn.querySelector('.heart-ico');
        const num = btn.querySelector('.fav-num');
        if (ico) ico.textContent = mine ? '\u2665' : '\u2661';
        if (num) num.textContent = cnt > 0 ? String(cnt) : '';
      }
    });
    if (favCountEl) favCountEl.textContent = String(totalPickedAssets);
    updatePickGoalUi();

    if (favDlBtn && CFG.download_all_url) {
      const dlIds = favMine.size > 0 ? Array.from(favMine) : favIds;
      if (dlIds.length > 0) {
        favDlBtn.href = `${CFG.download_all_url}?assets=${dlIds.join(',')}`;
        if (favDlLabel) {
          favDlLabel.textContent = `Download ${dlIds.length} ${dlIds.length === 1 ? 'Favorite' : 'Favorites'} (.zip)`;
        }
        favDlBtn.classList.add('visible');
      } else {
        favDlBtn.classList.remove('visible');
      }
    }
    const curItem = ITEMS[currentIndex];
    if (lb?.classList.contains('open') && curItem) {
      updateLbFavButton(curItem.id);
    }
    if (activeFilter === 'favs') layoutJustified();
  }

  let lastHeartedId: number | null = null;
  const nameToast = document.getElementById('name-toast');
  const nameInput = document.getElementById('visitor-name-input') as HTMLInputElement | null;

  async function toggleFavorite(assetId: number): Promise<void> {
    if (!CFG.allow_favorites || !CFG.favorites_url) return;
    const aid = Number(assetId);
    const wasMine = favMine.has(aid);
    if (wasMine) {
      favMine.delete(aid);
      favCounts[aid] = Math.max(0, (favCounts[aid] || 1) - 1);
    } else {
      favMine.add(aid);
      favCounts[aid] = (favCounts[aid] || 0) + 1;
      lastHeartedId = aid;
    }
    renderFavBadges();

    if (!wasMine && !promptedName && nameToast) {
      promptedName = true;
      nameToast.classList.add('open');
    }

    try {
      const note = guestNotes.get(aid) || null;
      const res = await fetch(CFG.favorites_url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({
          asset_id: aid,
          visitor_name: visitorName || null,
          note,
        }),
      });
      if (res.ok) {
        const data = (await res.json()) as FavoriteToggleResponse;
        if (data.favorited) favMine.add(aid);
        else favMine.delete(aid);
        favCounts[aid] = Number(data.count || 0);
        renderFavBadges();
      }
    } catch {
      // Offline / standby graceful fallback
    }
  }

  if (CFG.allow_favorites && CFG.favorites_url) {
    fetch(CFG.favorites_url, { headers: { Accept: 'application/json' } })
      .then((r) => (r.ok ? (r.json() as Promise<FavoritesSummaryResponse>) : null))
      .then((data) => {
        if (!data) return;
        favMine = new Set((data.mine || []).map(Number));
        favCounts = {};
        if (data.counts) {
          Object.entries(data.counts).forEach(([k, v]) => {
            favCounts[Number(k)] = Number(v);
          });
        }
        if (data.visitor_name) {
          visitorName = data.visitor_name;
          promptedName = true;
        }
        renderFavBadges();
      })
      .catch(() => {
        // Ignore network errors
      });
  } else {
    updatePickGoalUi();
  }

  const saveNameBtn = document.getElementById('visitor-name-save');
  const skipNameBtn = document.getElementById('visitor-name-skip');
  if (saveNameBtn && nameInput && nameToast) {
    saveNameBtn.addEventListener('click', () => {
      const val = nameInput.value.trim();
      nameToast.classList.remove('open');
      if (!val) return;
      visitorName = val;
      try {
        localStorage.setItem('mm_share_visitor_name', val);
      } catch {
        // Ignore storage write errors
      }
      if (lastHeartedId !== null && CFG.favorites_url) {
        fetch(CFG.favorites_url, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ visitor_name: val }),
        }).catch(() => {
          // Ignore network errors
        });
      }
    });
  }
  if (skipNameBtn && nameToast) {
    skipNameBtn.addEventListener('click', () => nameToast.classList.remove('open'));
  }

  const filterAllBtn = document.getElementById('filter-all');
  const filterFavsBtn = document.getElementById('filter-favs');
  if (filterAllBtn && filterFavsBtn) {
    filterAllBtn.addEventListener('click', () => {
      activeFilter = 'all';
      filterAllBtn.classList.add('active');
      filterAllBtn.setAttribute('aria-selected', 'true');
      filterFavsBtn.classList.remove('active');
      filterFavsBtn.setAttribute('aria-selected', 'false');
      layoutJustified();
    });
    filterFavsBtn.addEventListener('click', () => {
      activeFilter = 'favs';
      filterFavsBtn.classList.add('active');
      filterFavsBtn.setAttribute('aria-selected', 'true');
      filterAllBtn.classList.remove('active');
      filterAllBtn.setAttribute('aria-selected', 'false');
      layoutJustified();
    });
  }

  // In-Page Sharing Sheet
  const shareSheet = document.getElementById('share-sheet');
  const sheetTitle = document.getElementById('sheet-title');
  const sheetScope = document.getElementById('sheet-scope');
  const scopePhotoBtn = document.getElementById('scope-photo');
  const scopeAlbumBtn = document.getElementById('scope-album');
  const sheetUrlInput = document.getElementById('sheet-url-input') as HTMLInputElement | null;
  const sheetCopyBtn = document.getElementById('sheet-copy-btn');
  const sheetCopyAlt = document.getElementById('sheet-copy-alt');
  const sheetNativeBtn = document.getElementById('sheet-native-btn');
  const sheetSms = document.getElementById('sheet-sms') as HTMLAnchorElement | null;
  const sheetWa = document.getElementById('sheet-wa') as HTMLAnchorElement | null;
  const sheetMail = document.getElementById('sheet-mail') as HTMLAnchorElement | null;
  const sheetQrPanel = document.getElementById('sheet-qr-panel');
  const sheetQrImg = document.getElementById('sheet-qr-img') as HTMLImageElement | null;

  let shareTargetItem: ShareGalleryItem | null = null;
  let shareScopeMode: 'photo' | 'album' = 'album';

  function canonicalAlbumUrl(): string {
    if (CFG.share_url && /^https?:\/\//i.test(CFG.share_url)) return CFG.share_url;
    return window.location.origin + window.location.pathname;
  }

  function currentShareTargetUrl(): string {
    const base = canonicalAlbumUrl();
    if (shareScopeMode === 'photo' && shareTargetItem) {
      return `${base}#photo=${shareTargetItem.id}`;
    }
    return base;
  }

  function refreshShareSheetUi(): void {
    const url = currentShareTargetUrl();
    const label =
      shareScopeMode === 'photo' && shareTargetItem
        ? shareTargetItem.caption || CFG.title
        : CFG.title;
    const msg = `${label} \u2014 ${url}`;
    if (sheetTitle) sheetTitle.textContent = shareScopeMode === 'photo' ? 'Share Photo' : 'Share Album';
    if (sheetUrlInput) sheetUrlInput.value = url;
    if (sheetCopyBtn) sheetCopyBtn.textContent = 'Copy Link';
    if (sheetSms) sheetSms.href = `sms:?&body=${encodeURIComponent(msg)}`;
    if (sheetWa) sheetWa.href = `https://wa.me/?text=${encodeURIComponent(msg)}`;
    if (sheetMail) {
      sheetMail.href = `mailto:?subject=${encodeURIComponent(label)}&body=${encodeURIComponent(`Take a look at these photos: ${url}`)}`;
    }
    if (sheetNativeBtn) {
      sheetNativeBtn.style.display = typeof navigator.share === 'function' ? 'inline-flex' : 'none';
    }
    if (CFG.qr_base_url && sheetQrPanel && sheetQrImg) {
      const qrUrl =
        shareScopeMode === 'photo' && shareTargetItem
          ? `${CFG.qr_base_url}?photo=${encodeURIComponent(String(shareTargetItem.id))}`
          : CFG.qr_base_url;
      sheetQrImg.src = qrUrl;
      sheetQrPanel.style.display = 'flex';
    }
    if (scopePhotoBtn && scopeAlbumBtn) {
      scopePhotoBtn.classList.toggle('active', shareScopeMode === 'photo');
      scopeAlbumBtn.classList.toggle('active', shareScopeMode === 'album');
    }
  }

  function openShareSheet(item: ShareGalleryItem | null): void {
    if (!shareSheet) return;
    shareTargetItem = item;
    shareScopeMode = item ? 'photo' : 'album';
    if (sheetScope) sheetScope.style.display = item ? 'grid' : 'none';
    refreshShareSheetUi();
    shareSheet.classList.add('open');
  }

  function closeShareSheet(): void {
    shareSheet?.classList.remove('open');
  }

  async function copyShareUrl(btnEl: HTMLElement): Promise<void> {
    const url = currentShareTargetUrl();
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      if (sheetUrlInput) {
        sheetUrlInput.select();
        document.execCommand('copy');
      }
    }
    const orig = btnEl.textContent || 'Copy Link';
    btnEl.textContent = 'Copied!';
    window.setTimeout(() => {
      btnEl.textContent = orig;
    }, 1800);
  }

  if (scopePhotoBtn) {
    scopePhotoBtn.addEventListener('click', () => {
      shareScopeMode = 'photo';
      refreshShareSheetUi();
    });
  }
  if (scopeAlbumBtn) {
    scopeAlbumBtn.addEventListener('click', () => {
      shareScopeMode = 'album';
      refreshShareSheetUi();
    });
  }
  if (sheetCopyBtn) {
    sheetCopyBtn.addEventListener('click', () => {
      sendGalleryBeacon('share_click', {
        asset_id: shareScopeMode === 'photo' && shareTargetItem ? shareTargetItem.id : undefined,
        meta: { method: 'copy', scope: shareScopeMode },
      });
      void copyShareUrl(sheetCopyBtn);
    });
  }
  if (sheetCopyAlt) {
    sheetCopyAlt.addEventListener('click', () => {
      sendGalleryBeacon('share_click', {
        asset_id: shareScopeMode === 'photo' && shareTargetItem ? shareTargetItem.id : undefined,
        meta: { method: 'copy', scope: shareScopeMode },
      });
      void copyShareUrl(sheetCopyAlt);
    });
  }
  document.getElementById('sheet-close')?.addEventListener('click', closeShareSheet);
  shareSheet?.addEventListener('click', (ev) => {
    if (ev.target === shareSheet) closeShareSheet();
  });

  if (sheetNativeBtn) {
    sheetNativeBtn.addEventListener('click', async () => {
      const url = currentShareTargetUrl();
      const titleTxt =
        shareScopeMode === 'photo' && shareTargetItem
          ? shareTargetItem.caption || CFG.title
          : CFG.title;
      try {
        if (
          shareScopeMode === 'photo' &&
          shareTargetItem &&
          shareTargetItem.media_type !== 'video' &&
          shareTargetItem.download_src &&
          typeof navigator.canShare === 'function'
        ) {
          try {
            const resp = await fetch(shareTargetItem.src_1280 || shareTargetItem.download_src);
            const blob = await resp.blob();
            const file = new File([blob], shareTargetItem.filename || 'photo.jpg', {
              type: blob.type || 'image/jpeg',
            });
            if (navigator.canShare({ files: [file] })) {
              await navigator.share({ title: titleTxt, text: url, files: [file] });
              closeShareSheet();
              return;
            }
          } catch {
            // Fall through to URL share
          }
        }
        await navigator.share({ title: titleTxt, text: titleTxt, url });
        closeShareSheet();
      } catch {
        // User dismissed share sheet
      }
    });
  }

  document.getElementById('btn-share-top')?.addEventListener('click', () => openShareSheet(null));
  document.getElementById('btn-share-hero')?.addEventListener('click', () => openShareSheet(null));

  const kbdSheet = document.getElementById('kbd-sheet');
  const openKbd = (): void => {
    kbdSheet?.classList.add('open');
  };
  const closeKbd = (): void => {
    kbdSheet?.classList.remove('open');
  };
  document.getElementById('btn-shortcuts-footer')?.addEventListener('click', openKbd);
  document.getElementById('kbd-close')?.addEventListener('click', closeKbd);
  kbdSheet?.addEventListener('click', (ev) => {
    if (ev.target === kbdSheet) closeKbd();
  });

  // Pro Fullscreen Lightbox
  let zoom = 1;
  let panX = 0;
  let panY = 0;
  let slideshowTimer: number | null = null;
  let progressRaf: number | null = null;
  let slideStartTs = 0;
  const SLIDE_MS = 4500;
  const preloaded = new Map<string, HTMLImageElement>();

  const stripBtns: HTMLButtonElement[] = [];
  if (lbStrip) {
    ITEMS.forEach((item, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'strip-thumb';
      btn.dataset.idx = String(idx);
      btn.setAttribute('aria-label', `Photo ${idx + 1}`);
      const img = document.createElement('img');
      img.src = item.src_640;
      img.alt = '';
      img.loading = 'lazy';
      btn.appendChild(img);
      btn.addEventListener('click', () => showIndex(idx));
      lbStrip.appendChild(btn);
      stripBtns.push(btn);
    });
  }

  function preloadIndex(idx: number): void {
    if (!ITEMS.length) return;
    const norm = (idx + ITEMS.length) % ITEMS.length;
    const item = ITEMS[norm];
    if (!item || item.media_type === 'video') return;
    const url = item.src_2560 || item.src;
    if (preloaded.has(url)) return;
    const im = new Image();
    im.decoding = 'async';
    im.src = url;
    if (typeof im.decode === 'function') {
      im.decode().catch(() => {
        // Ignore pre-decode failures
      });
    }
    preloaded.set(url, im);
  }

  function applyTransform(): void {
    if (!lbWrap || !lbStage) return;
    lbWrap.style.transform =
      zoom > 1 ? `translate3d(${panX}px, ${panY}px, 0) scale(${zoom})` : 'translate3d(0, 0, 0) scale(1)';
    lbStage.style.cursor = zoom > 1 ? 'grab' : 'default';
  }

  function resetZoom(): void {
    zoom = 1;
    panX = 0;
    panY = 0;
    applyTransform();
  }

  function renderInfoDrawer(item: ShareGalleryItem): void {
    if (!lbInfoInner) return;
    const parts: string[] = [];
    if (item.caption) {
      parts.push(
        `<div class="info-group"><div class="info-label">Caption</div><div class="info-value">${escapeHtml(item.caption)}</div></div>`,
      );
    }
    if (item.date) {
      parts.push(
        `<div class="info-group"><div class="info-label">Captured</div><div class="info-value">${escapeHtml(item.date)}</div></div>`,
      );
    }
    parts.push(
      `<div class="info-group"><div class="info-label">Dimensions</div><div class="info-value">${item.width} &times; ${item.height} px</div></div>`,
    );
    if (item.exif) {
      const ex = item.exif;
      if (ex.camera) {
        parts.push(
          `<div class="info-group"><div class="info-label">Camera</div><div class="info-value">${escapeHtml(ex.camera)}</div></div>`,
        );
      }
      if (ex.lens) {
        parts.push(
          `<div class="info-group"><div class="info-label">Lens</div><div class="info-value">${escapeHtml(ex.lens)}</div></div>`,
        );
      }
      const chips = [ex.focal, ex.aperture, ex.shutter, ex.iso].filter(
        (c): c is string => Boolean(c),
      );
      if (chips.length) {
        parts.push(
          `<div class="info-group"><div class="info-label">Exposure</div><div class="exif-chips">${chips.map((c) => `<span class="exif-chip">${escapeHtml(c)}</span>`).join('')}</div></div>`,
        );
      }
    }
    parts.push(
      `<div class="info-group"><div class="info-label">File</div><div class="info-value info-file">${escapeHtml(item.filename)}</div></div>`,
    );
    if (CFG.allow_favorites) {
      const existingNote = guestNotes.get(item.id) || '';
      parts.push(
        `<div class="info-group proofing-note-box">
          <div class="info-label">Guest Proofing Note</div>
          <textarea id="lb-proofing-note" class="proofing-note-input" maxlength="300" placeholder="Add a print or retouch note for the photographer...">${escapeHtml(existingNote)}</textarea>
          <div class="proofing-note-row">
            <span id="lb-proofing-status" class="proofing-note-status"></span>
            <button id="lb-proofing-save" class="tb-btn tb-btn-compact primary" type="button">Save Note</button>
          </div>
        </div>`,
      );
    }
    lbInfoInner.innerHTML = parts.join('');

    if (CFG.allow_favorites) {
      const noteArea = document.getElementById('lb-proofing-note') as HTMLTextAreaElement | null;
      const saveBtn = document.getElementById('lb-proofing-save');
      const statusEl = document.getElementById('lb-proofing-status');
      if (noteArea && saveBtn) {
        saveBtn.addEventListener('click', () => {
          const text = noteArea.value.trim();
          if (text) guestNotes.set(item.id, text);
          else guestNotes.delete(item.id);
          persistGuestNotes();
          if (statusEl) {
            statusEl.textContent = text ? 'Note saved' : 'Note cleared';
            window.setTimeout(() => {
              if (statusEl.textContent) statusEl.textContent = '';
            }, 1800);
          }
          if (text && !favMine.has(item.id)) {
            void toggleFavorite(item.id);
          }
        });
      }
    }
  }

  function showIndex(idx: number, syncHash = true): void {
    if (!ITEMS.length || !lb || !lbImg || !lbVideo) return;
    currentIndex = (idx + ITEMS.length) % ITEMS.length;
    const item = ITEMS[currentIndex];
    if (!item) return;
    resetZoom();

    if (item.dominant && /^#[0-9a-f]{6}$/i.test(item.dominant)) {
      lb.style.background = `radial-gradient(circle at 50% 45%, ${item.dominant}33 0%, rgba(5, 6, 10, 0.97) 68%)`;
    }

    if (lbIndex) lbIndex.textContent = `${currentIndex + 1} / ${ITEMS.length}`;
    if (lbCap) lbCap.textContent = item.caption || item.date || '';
    if (lbDl && item.download_src) {
      lbDl.href = item.download_src;
      lbDl.setAttribute('download', item.filename);
    }
    updateLbFavButton(item.id);
    renderInfoDrawer(item);

    if (item.media_type === 'video' && item.video_src) {
      lbImg.style.display = 'none';
      lbVideo.style.display = 'block';
      lbVideo.poster = item.src_1280 || item.src_640;
      if (lbVideo.getAttribute('src') !== item.video_src) {
        lbVideo.src = item.video_src;
      }
    } else {
      lbVideo.pause();
      lbVideo.style.display = 'none';
      lbImg.style.display = 'block';
      const hiUrl = item.src_2560 || item.src;
      const fastUrl = item.src_1280 || item.src_640 || hiUrl;
      lbImg.alt = item.caption || item.filename;
      const cached = preloaded.get(hiUrl);
      if (cached && cached.complete) {
        lbImg.src = hiUrl;
      } else {
        lbImg.src = fastUrl;
        const loader = new Image();
        loader.src = hiUrl;
        loader.onload = () => {
          const active = ITEMS[currentIndex];
          if (active && active.id === item.id) {
            lbImg.src = hiUrl;
          }
        };
      }
    }

    stripBtns.forEach((b, i) => b.classList.toggle('active', i === currentIndex));
    const activeThumb = stripBtns[currentIndex];
    if (activeThumb && typeof activeThumb.scrollIntoView === 'function') {
      activeThumb.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
    }

    lb.classList.add('open');
    document.body.style.overflow = 'hidden';
    if (!seenLightboxAssets.has(item.id)) {
      seenLightboxAssets.add(item.id);
      sendGalleryBeacon('lightbox_open', {
        asset_id: item.id,
        meta: { filename: item.filename },
      });
    }
    if (syncHash && typeof history.replaceState === 'function') {
      history.replaceState(null, '', `#photo=${item.id}`);
    }

    preloadIndex(currentIndex + 1);
    preloadIndex(currentIndex - 1);
    preloadIndex(currentIndex + 2);
  }

  function stopSlideshow(): void {
    if (slideshowTimer !== null) {
      window.clearInterval(slideshowTimer);
      slideshowTimer = null;
    }
    if (progressRaf !== null) {
      cancelAnimationFrame(progressRaf);
      progressRaf = null;
    }
    if (lbProgress) lbProgress.style.width = '0%';
    if (lbPlayIco) lbPlayIco.textContent = '\u25B6';
    if (lbPlayBtn) lbPlayBtn.classList.remove('active');
  }

  function startSlideshow(fromIndex?: number): void {
    if (!ITEMS.length || !lb) return;
    if (!lb.classList.contains('open')) showIndex(fromIndex ?? currentIndex);
    stopSlideshow();
    slideStartTs = performance.now();
    if (lbPlayIco) lbPlayIco.textContent = '\u275A\u275A';
    if (lbPlayBtn) lbPlayBtn.classList.add('active');
    const tick = (): void => {
      const pct = Math.min(100, ((performance.now() - slideStartTs) / SLIDE_MS) * 100);
      if (lbProgress) lbProgress.style.width = `${pct}%`;
      progressRaf = requestAnimationFrame(tick);
    };
    progressRaf = requestAnimationFrame(tick);
    slideshowTimer = window.setInterval(() => {
      slideStartTs = performance.now();
      showIndex(currentIndex + 1);
    }, SLIDE_MS);
  }

  function closeLb(): void {
    stopSlideshow();
    lbVideo?.pause();
    lb?.classList.remove('open');
    document.body.style.overflow = '';
    if (location.hash.startsWith('#photo=') && typeof history.replaceState === 'function') {
      history.replaceState(null, '', location.pathname + location.search);
    }
  }

  allTiles.forEach((tile) => {
    tile.addEventListener('click', () => showIndex(Number(tile.dataset.idx || 0)));
    const favBtn = tile.querySelector<HTMLButtonElement>('.tile-fav');
    if (favBtn) {
      favBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        void toggleFavorite(Number(favBtn.dataset.favId));
      });
    }
    const shBtn = tile.querySelector<HTMLButtonElement>('.tile-share');
    if (shBtn) {
      shBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const idx = Number(shBtn.dataset.shareIdx || 0);
        openShareSheet(ITEMS[idx] ?? null);
      });
    }
  });

  document.getElementById('lb-close')?.addEventListener('click', closeLb);
  document.getElementById('lb-prev')?.addEventListener('click', () => {
    stopSlideshow();
    showIndex(currentIndex - 1);
  });
  document.getElementById('lb-next')?.addEventListener('click', () => {
    stopSlideshow();
    showIndex(currentIndex + 1);
  });
  document.getElementById('lb-share')?.addEventListener('click', () => {
    openShareSheet(ITEMS[currentIndex] ?? null);
  });
  const lbZoomBtn = document.getElementById('lb-zoom');
  lbZoomBtn?.addEventListener('click', () => {
    if (zoom > 1) resetZoom();
    else {
      zoom = 2.25;
      panX = 0;
      panY = 0;
      applyTransform();
    }
  });
  lbPlayBtn?.addEventListener('click', () => {
    if (slideshowTimer !== null) stopSlideshow();
    else startSlideshow(currentIndex);
  });
  lbInfoBtn?.addEventListener('click', () => {
    if (!lbInfo) return;
    const open = lbInfo.classList.toggle('open');
    lbInfoBtn.classList.toggle('active', open);
  });
  lbFav?.addEventListener('click', () => {
    const cur = ITEMS[currentIndex];
    if (cur) void toggleFavorite(cur.id);
  });

  document.getElementById('btn-slideshow-top')?.addEventListener('click', () => startSlideshow(0));
  document.getElementById('btn-slideshow-hero')?.addEventListener('click', () => startSlideshow(0));

  lbStage.addEventListener('dblclick', (ev) => {
    if (ITEMS[currentIndex]?.media_type === 'video') return;
    if (zoom > 1) {
      resetZoom();
      return;
    }
    const rect = lbStage.getBoundingClientRect();
    zoom = 2.3;
    panX = (rect.left + rect.width / 2 - ev.clientX) * 0.9;
    panY = (rect.top + rect.height / 2 - ev.clientY) * 0.9;
    applyTransform();
  });

  lbStage.addEventListener(
    'wheel',
    (ev) => {
      if (!lb.classList.contains('open') || ITEMS[currentIndex]?.media_type === 'video') return;
      ev.preventDefault();
      const next = Math.max(1, Math.min(4, zoom * (ev.deltaY < 0 ? 1.18 : 0.85)));
      if (next <= 1.02) {
        resetZoom();
        return;
      }
      zoom = next;
      applyTransform();
    },
    { passive: false },
  );

  let dragStart: { x: number; y: number } | null = null;
  let swipeStart: { x: number; y: number; t: number } | null = null;
  lbStage.addEventListener('pointerdown', (ev) => {
    const target = ev.target as HTMLElement | null;
    if (target?.closest('button, video')) return;
    if (zoom > 1) {
      dragStart = { x: ev.clientX - panX, y: ev.clientY - panY };
      lbStage.setPointerCapture(ev.pointerId);
    } else {
      swipeStart = { x: ev.clientX, y: ev.clientY, t: Date.now() };
    }
  });
  lbStage.addEventListener('pointermove', (ev) => {
    if (dragStart && zoom > 1) {
      panX = ev.clientX - dragStart.x;
      panY = ev.clientY - dragStart.y;
      applyTransform();
    }
  });
  lbStage.addEventListener('pointerup', (ev) => {
    dragStart = null;
    if (swipeStart && zoom === 1) {
      const dx = ev.clientX - swipeStart.x;
      const dy = ev.clientY - swipeStart.y;
      const dt = Date.now() - swipeStart.t;
      swipeStart = null;
      if (dt < 500 && Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy) * 1.4) {
        stopSlideshow();
        showIndex(dx < 0 ? currentIndex + 1 : currentIndex - 1);
      } else if (dt < 400 && dy > 95 && Math.abs(dy) > Math.abs(dx) * 1.6) {
        closeLb();
      }
    }
  });

  document.addEventListener('keydown', (ev) => {
    const target = ev.target as HTMLElement | null;
    if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA')) return;
    if (ev.key === 'Escape') {
      if (shareSheet?.classList.contains('open')) {
        closeShareSheet();
        return;
      }
      if (kbdSheet?.classList.contains('open')) {
        closeKbd();
        return;
      }
      if (lb.classList.contains('open')) closeLb();
      return;
    }
    if (ev.key === '?') {
      ev.preventDefault();
      if (kbdSheet?.classList.contains('open')) closeKbd();
      else openKbd();
      return;
    }
    if (ev.key === 's' || ev.key === 'S') {
      if (shareSheet && !shareSheet.classList.contains('open')) {
        openShareSheet(lb.classList.contains('open') ? (ITEMS[currentIndex] ?? null) : null);
      }
      return;
    }
    if (!lb.classList.contains('open')) return;
    if (ev.key === 'ArrowLeft' || ev.key === 'k') {
      stopSlideshow();
      showIndex(currentIndex - 1);
    } else if (ev.key === 'ArrowRight' || ev.key === 'j') {
      stopSlideshow();
      showIndex(currentIndex + 1);
    } else if (ev.key === ' ') {
      ev.preventDefault();
      if (slideshowTimer !== null) stopSlideshow();
      else startSlideshow(currentIndex);
    } else if (ev.key === 'i' || ev.key === 'I') {
      lbInfoBtn?.click();
    } else if (ev.key === 'z' || ev.key === 'Z') {
      lbZoomBtn?.click();
    } else if ((ev.key === 'h' || ev.key === 'H') && lbFav) {
      lbFav.click();
    } else if ((ev.key === 'd' || ev.key === 'D') && lbDl) {
      lbDl.click();
    } else if (ev.key === 'f' || ev.key === 'F') {
      if (!document.fullscreenElement) {
        lb.requestFullscreen?.().catch(() => {
          // Ignore fullscreen denial
        });
      } else {
        document.exitFullscreen?.().catch(() => {
          // Ignore fullscreen exit errors
        });
      }
    }
  });

  function checkPhotoHash(): void {
    const m = /^#photo=(\d+)$/.exec(location.hash || '');
    if (!m) return;
    const targetId = Number(m[1]);
    const foundIdx = ITEMS.findIndex((it) => Number(it.id) === targetId);
    if (foundIdx >= 0) showIndex(foundIdx, false);
  }
  window.addEventListener('hashchange', checkPhotoHash);
  checkPhotoHash();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initShareGallery, { once: true });
} else {
  initShareGallery();
}
