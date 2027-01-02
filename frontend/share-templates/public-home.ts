import './public-home.css';

interface PublicHomeConfig {
  github_url: string;
  public_origin: string;
}

interface ShowcaseMeta {
  url: string;
  cap: string;
  feature: string;
}

interface FeatureShot {
  label: string;
  src: string;
  cap: string;
}

interface FeatureDetail {
  id: string;
  ico: string;
  kicker: string;
  title: string;
  lead: string;
  bullets: string[];
  tags: string[];
  shots: FeatureShot[];
}

const DEFAULT_GITHUB_URL = 'https://github.com/MattyGPT/mirrormere';

const SHOWCASE_META: ShowcaseMeta[] = [
  {
    url: 'mirrormere \u2014 Timeline Grid (6K HiDPI)',
    cap: 'Virtualized 60fps timeline with golden star badges, folder browser, Year/Month date scrubber, Compare Selected, and unified Clean Up hub.',
    feature: 'ai-search',
  },
  {
    url: 'mirrormere.app/s/autumn-horizons \u2014 OCI Edge Share Gallery',
    cap: 'Scrolling Ken Burns hero cover reel, zero-crop justified grid & Editorial Magazine Stream toggle, Guest Favorites, and 1-click ZIP downloads.',
    feature: 'sharing',
  },
  {
    url: 'mirrormere.app/s/autumn-horizons#photo \u2014 Lightbox & Share Sheet',
    cap: '0ms pre-decoded fullscreen lightbox with ambient color glow, filmstrip, #photo deep links, native share, and instant scannable QR codes.',
    feature: 'sharing',
  },
  {
    url: 'mirrormere \u2014 OKLab Darkroom & Selective Masks',
    cap: 'Non-destructive OKLab procedural film looks, 64-bin luminance histogram, zero-LLM Auto Enhance, local CPU masks, and 4K Nano Banana 3 edits.',
    feature: 'darkroom',
  },
  {
    url: 'mirrormere \u2014 Hybrid AI Search Command Bar (/)',
    cap: 'Sub-2ms Reciprocal Rank Fusion uniting FTS5 keywords, 384-d text & 512-d CLIP visual search, EXIF filters, quality gates, and Smart Collections.',
    feature: 'ai-search',
  },
  {
    url: 'mirrormere \u2014 Interactive World Photo Map',
    cap: 'Key-free locally cached Dark, Streets, Satellite, and Terrain maps powered by SQLite R-Tree clustering and the AI GPS Tagging Studio.',
    feature: 'maps',
  },
  {
    url: 'mirrormere \u2014 Print-Ready Photo Book Builder',
    cap: 'Coffee-table spread templates with live Color Harmony palettes, <240 DPI print warnings, and Blurb / Saal Digital / WhiteWall presets.',
    feature: 'books',
  },
  {
    url: 'mirrormere \u2014 Mobile PWA & Native Android Companion',
    cap: 'Touch-first mobile library, responsive editorial public share galleries, and instant QR & native OS share sheets \u2014 zero app required for guests.',
    feature: 'mobile',
  },
];

const FEATURES: FeatureDetail[] = [
  {
    id: 'sharing',
    ico: '\u26A1',
    kicker: 'Direct OCI Edge + Cloudflare CDN',
    title: 'Editorial Public Share Galleries',
    lead: 'Publish magazine-grade photo & video albums straight to your own OCI edge server with zero guest sign-in nags, zero aggressive recompression, and instant 410 revocation.',
    bullets: [
      'Scrolling Ken Burns hero cover reel with play/pause & indicator pills, plus custom hero cover selection and 3 editorial themes (Obsidian, Editorial Paper, Cinema).',
      'Zero-crop Justified Aspect-Ratio Grid & Editorial Magazine Stream toggle, paired with a 0ms pre-decoded fullscreen lightbox, ambient color glow, and Range-streamed faststart MP4 video.',
      'In-page Share Sheet on every album and photo with #photo=ID deep links, scannable inline SVG QR codes, native Web Share / file share, SMS, WhatsApp, and Email.',
      'Guest Favorites (hearts) with optional voter names plus 1-click Download All (.zip) and Download My Favorites (.zip) \u2014 with GPS & EXIF stripped by default.',
    ],
    tags: ['OCI Edge', 'Cloudflare CDN', 'Tiered 2560w WebP', 'QR Share Sheet', 'Guest Favorites', 'Instant Revoke'],
    shots: [
      {
        label: 'Gallery & Scrolling Hero Reel',
        src: '/site/screenshots/05-share-gallery.png?v=2',
        cap: 'Scrolling hero cover reel, Grid / Editorial toggle, Guest Favorites filter, and zero-crop justified masonry.',
      },
      {
        label: 'Lightbox & QR Share Sheet',
        src: '/site/screenshots/06-share-sheet-lightbox.png?v=2',
        cap: 'Ambient-glow lightbox with filmstrip and in-page Share Sheet offering deep links, SMS/WhatsApp/Email, and instant QR scan.',
      },
    ],
  },
  {
    id: 'darkroom',
    ico: '\uD83C\uDFA8',
    kicker: 'Non-Destructive Parametric Engine',
    title: 'Non-Destructive OKLab Darkroom',
    lead: 'Develop RAW and JPEG photos with film-grade color science while your original files remain strictly untouched (O_RDONLY) on disk.',
    bullets: [
      '8 skin-protected 32\u00B3 OKLab procedural Film Looks with gamut projection, plus custom .cube 3D LUT import and highlight-rolloff tone curves.',
      "Live 64-bin Luminance Histogram, zero-LLM closed-loop Auto Enhance, and locally learned 'Apply My Style' with per-slider locks.",
      'On-demand 0-VRAM local CPU Selective Masks (Subject, Sky, Background) and opt-in 4K Nano Banana 3 distraction cleanup with interactive Before / After split slider.',
      'Full lossless edit history stored in SQLite + optional XMP sidecar export, safe Replace Original (HDR/depth-safe), and press-and-hold Original peek.',
    ],
    tags: ['32\u00B3 OKLab LUTs', '64-Bin Histogram', '0-VRAM Masks', 'XMP Sidecars', 'Before / After'],
    shots: [
      {
        label: 'OKLab Darkroom & Histogram',
        src: '/site/screenshots/02-loupe-editor.png?v=2',
        cap: 'Loupe view with Edit drawer open: 64-bin Luminance Histogram, OKLab Film Looks, tone sliders, and Auto Enhance.',
      },
      {
        label: '6K Virtualized Culling Grid',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Instant 60fps culling with golden star badges, green Pick flags, Year/Month scrubbing, and Compare Selected (1\u00D7\u20138\u00D7 synced zoom).',
      },
    ],
  },
  {
    id: 'ai-search',
    ico: '\uD83D\uDD0D',
    kicker: '100% Local CPU ONNX Pipeline',
    title: '0-VRAM Private AI Search & People',
    lead: 'Search 130,000+ photos by natural language, visual similarity, faces, pets, or text inside images \u2014 entirely on local CPU with zero cloud uploads.',
    bullets: [
      'Sub-2ms Reciprocal Rank Fusion blending SQLite FTS5 keywords, 384-d bge-small text vectors, and 512-d CLIP visual embeddings (Find Similar).',
      'Instant faceted filtering by Country, City, Camera, Lens, Year Range, Media Type, Star Rating, Sharpness/Exposure quality gates, and auto-extracted tags.',
      'InsightFace people clustering with Eye Aspect Ratio (EAR) blink detection, Pets Re-ID, RapidOCR image text indexing, and faster-whisper video transcripts.',
      'Save any search query as a live auto-updating Smart Collection or open Ask Mirrormere conversational discovery.',
    ],
    tags: ['CLIP + bge-small', 'SQLite FTS5 + vec', 'InsightFace + Blink', 'RapidOCR', '0 MiB VRAM'],
    shots: [
      {
        label: 'Hybrid Search Command Bar',
        src: '/site/screenshots/07-hybrid-search.png?v=2',
        cap: 'Smart / Keywords / Meaning modes with EXIF facets, quality gates, 96 live tags, and 1.7 ms Smart Search results.',
      },
      {
        label: '6K Timeline & Smart Curation',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Jump straight from Search or Smart Collections into the 60fps virtualized 6K timeline.',
      },
    ],
  },
  {
    id: 'maps',
    ico: '\uD83C\uDF0E',
    kicker: 'Geospatial Indexing & Tagging',
    title: 'AI GPS Studio & Offline Maps',
    lead: 'Explore decades of travel across continents on key-free locally cached tile maps, and rescue untagged camera photos with AI-assisted GPS workflows.',
    bullets: [
      '5 key-free locally proxied and cached map styles (Dark, Streets, Satellite, Terrain, and fully Offline vector/GeoNames fallback) with SQLite R-Tree clustering.',
      'Instant bounding-box viewport queries and Select Area lasso filtering across tens of thousands of geotagged photos.',
      'Dedicated Needs GPS studio combining Phone Time-Sync interpolation, CLIP visual location clues, Saved Places, and Capture Date timezone fixes.',
      'Safe batched background ExifTool writing so corrected coordinates and dates persist directly in standard EXIF/XMP metadata.',
    ],
    tags: ['SQLite R-Tree', '5 Map Styles', 'Offline GeoNames', 'CLIP GPS Clues', 'Batched ExifTool'],
    shots: [
      {
        label: 'Interactive World Photo Map',
        src: '/site/screenshots/03-world-map.png?v=2',
        cap: 'Dark world map with R-Tree circular photo clusters spanning North America, Patagonia, Europe, Morocco, and Japan.',
      },
    ],
  },
  {
    id: 'mobile',
    ico: '\uD83D\uDCF1',
    kicker: 'Anywhere Access & Android Companion',
    title: 'Mobile PWA & Native Android App',
    lead: 'Take your entire library and editorial share galleries everywhere \u2014 via our lightweight ~9 MB native Kotlin + Compose Android app or responsive mobile web.',
    bullets: [
      'Native Android 9\u201315 companion with Media3 ExoPlayer video, interactive tile maps, Ask Mirrormere AI, 4K Nano Banana edits, and biometric lock.',
      'Strictly opt-in background camera upload into the dedicated Phone Inbox with event grouping and AI-suggested folder filing.',
      'Passkey (WebAuthn) and TOTP MFA remote access over Tailscale WireGuard + Cloudflare Tunnel with zero open home firewall ports.',
      'Public Share Galleries feel native on iOS and Android browsers: swipe lightbox, pinch-zoom, QR codes, and one-tap OS Share Sheet.',
    ],
    tags: ['Kotlin + Compose', '~9 MB APK', 'Passkeys + TOTP', 'Phone Inbox', 'Touch Swipe'],
    shots: [
      {
        label: 'Mobile Library, Gallery & QR Sheet',
        src: '/site/screenshots/08-mobile-companion.png?v=2',
        cap: 'Side-by-side mobile views: Touch Timeline, Editorial Public Share Gallery, and Mobile In-Page Share Sheet with QR.',
      },
      {
        label: 'Desktop & Tablet Share Gallery',
        src: '/site/screenshots/05-share-gallery.png?v=2',
        cap: 'Responsive editorial gallery layout scales seamlessly from phones to 6K displays.',
      },
    ],
  },
  {
    id: 'books',
    ico: '\uD83D\uDCD6',
    kicker: 'Physical Print Craft & Library Hygiene',
    title: 'Print-Ready Photo Books & Clean Up',
    lead: 'Turn your favorite trips into archival coffee-table books with real millimeter bleed geometry, while keeping your catalog spotless with unified blur & duplicate triage.',
    bullets: [
      '6 physical-millimeter spread templates (Cover, 1-Photo Full Bleed, 2-Photo Asymmetric, 2-Photo Split, 4-Photo Grid, Editorial Essay) with Narrative Arc outlining.',
      'Automatic Color Harmony Palette extraction per spread and live <240 DPI resolution preflight warnings before export.',
      'One-click Print Lab Presets for Blurb, Saal Digital, WhiteWall, and Artifact Uprising exporting print-ready 300-DPI PDF and spread JPEGs.',
      'Unified Clean Up & Duplicates hub catches exact/perceptual duplicates, blurry or overexposed frames, and screenshots with safe desktop Trash.',
    ],
    tags: ['300-DPI PDF/JPEG', 'Blurb / Saal / WhiteWall', 'Color Harmony', 'DPI Preflight', 'Clean Up Hub'],
    shots: [
      {
        label: 'Photo Book Spread Composer',
        src: '/site/screenshots/04-photobook-builder.png?v=2',
        cap: 'Multi-photo spread composer with Narrative Arc, live Color Harmony Palette, and Blurb Print Lab preset.',
      },
      {
        label: 'Fast Culling & Star Ratings',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Rapidly pick and 5-star candidate frames before pulling them straight into a Photo Book.',
      },
    ],
  },
];

function readHomeConfig(): PublicHomeConfig {
  const el = document.getElementById('mm-home-config');
  if (el && el.textContent) {
    try {
      const parsed = JSON.parse(el.textContent) as Partial<PublicHomeConfig>;
      return {
        github_url: typeof parsed.github_url === 'string' && parsed.github_url ? parsed.github_url : DEFAULT_GITHUB_URL,
        public_origin: typeof parsed.public_origin === 'string' ? parsed.public_origin : '',
      };
    } catch {
      // Fall through to defaults
    }
  }
  return { github_url: DEFAULT_GITHUB_URL, public_origin: '' };
}

function initPublicHome(): void {
  const cfg = readHomeConfig();

  // Light / Dark theme toggle
  const themeBtn = document.getElementById('theme-toggle');
  try {
    const saved = localStorage.getItem('mm_home_theme');
    if (saved === 'light' || saved === 'dark') {
      document.documentElement.setAttribute('data-theme', saved);
    }
  } catch {
    // Ignore storage read failures
  }
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const next = document.documentElement.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
      document.documentElement.setAttribute('data-theme', next);
      try {
        localStorage.setItem('mm_home_theme', next);
      } catch {
        // Ignore storage write failures
      }
    });
  }

  // Interactive product screenshot tabs (8 full-frame HiDPI showcase captures)
  const tabs = Array.from(document.querySelectorAll<HTMLButtonElement>('.showcase-tab'));
  const imgs = Array.from(document.querySelectorAll<HTMLImageElement>('.app-stage img'));
  const urlEl = document.getElementById('showcase-url');
  const capEl = document.getElementById('showcase-caption');
  let currentSlide = 0;

  tabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      const idx = Number(tab.dataset.slide || 0);
      currentSlide = idx;
      tabs.forEach((t, i) => {
        t.classList.toggle('active', i === idx);
        t.setAttribute('aria-selected', String(i === idx));
      });
      imgs.forEach((im, i) => im.classList.toggle('active', i === idx));
      const meta = SHOWCASE_META[idx];
      if (meta) {
        if (urlEl) urlEl.textContent = meta.url;
        if (capEl) capEl.textContent = meta.cap;
      }
    });
  });

  // Feature Detail & Screenshot Showcase Modal
  const modal = document.getElementById('feature-modal');
  const mIco = document.getElementById('fmodal-ico');
  const mKicker = document.getElementById('fmodal-kicker');
  const mTitle = document.getElementById('fmodal-title');
  const mTabs = document.getElementById('fmodal-shot-tabs');
  const mImg = document.getElementById('fmodal-img') as HTMLImageElement | null;
  const mCap = document.getElementById('fmodal-shot-caption');
  const mRaw = document.getElementById('fmodal-raw-link') as HTMLAnchorElement | null;
  const mLead = document.getElementById('fmodal-lead');
  const mList = document.getElementById('fmodal-list');
  const mTags = document.getElementById('fmodal-tags');
  const mCounter = document.getElementById('fmodal-counter');
  const mClose = document.getElementById('fmodal-close');
  const mPrev = document.getElementById('fmodal-prev');
  const mNext = document.getElementById('fmodal-next');

  let activeFeatIdx = 0;

  function renderShot(feat: FeatureDetail, shotIdx: number): void {
    const s = feat.shots[shotIdx] ?? feat.shots[0];
    if (!s) return;
    if (mImg) {
      mImg.src = s.src;
      mImg.alt = `${feat.title} \u2014 ${s.label}`;
    }
    if (mCap) mCap.textContent = s.cap;
    if (mRaw) mRaw.href = s.src;
    if (mTabs) {
      Array.from(mTabs.children).forEach((btn, i) => {
        btn.classList.toggle('active', i === shotIdx);
        btn.setAttribute('aria-selected', String(i === shotIdx));
      });
    }
  }

  function openFeature(idx: number, shotIdx = 0): void {
    if (!modal) return;
    activeFeatIdx = (idx + FEATURES.length) % FEATURES.length;
    const feat = FEATURES[activeFeatIdx];
    if (!feat) return;
    if (mIco) mIco.textContent = feat.ico;
    if (mKicker) mKicker.textContent = feat.kicker;
    if (mTitle) mTitle.textContent = feat.title;
    if (mLead) mLead.textContent = feat.lead;
    if (mCounter) mCounter.textContent = `${activeFeatIdx + 1} / ${FEATURES.length}`;

    if (mList) {
      mList.innerHTML = '';
      feat.bullets.forEach((b) => {
        const li = document.createElement('li');
        li.textContent = b;
        mList.appendChild(li);
      });
    }

    if (mTags) {
      mTags.innerHTML = '';
      feat.tags.forEach((t) => {
        const sp = document.createElement('span');
        sp.className = 'tag';
        sp.textContent = t;
        mTags.appendChild(sp);
      });
    }

    if (mTabs) {
      mTabs.innerHTML = '';
      if (feat.shots.length > 1) {
        mTabs.style.display = 'flex';
        feat.shots.forEach((s, si) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = `fmodal-shot-tab${si === shotIdx ? ' active' : ''}`;
          btn.setAttribute('role', 'tab');
          btn.setAttribute('aria-selected', String(si === shotIdx));
          btn.textContent = s.label;
          btn.addEventListener('click', () => renderShot(feat, si));
          mTabs.appendChild(btn);
        });
      } else {
        mTabs.style.display = 'none';
      }
    }

    renderShot(feat, shotIdx);
    modal.classList.add('open');
    modal.setAttribute('aria-hidden', 'false');
    document.body.style.overflow = 'hidden';
  }

  function closeFeature(): void {
    if (!modal) return;
    modal.classList.remove('open');
    modal.setAttribute('aria-hidden', 'true');
    document.body.style.overflow = '';
  }

  document.querySelectorAll<HTMLElement>('.feature-card').forEach((card) => {
    card.addEventListener('click', () => {
      const id = card.getAttribute('data-feature');
      const idx = FEATURES.findIndex((f) => f.id === id);
      if (idx >= 0) openFeature(idx, 0);
    });
  });

  const stage = document.getElementById('showcase-stage');
  if (stage) {
    stage.addEventListener('click', () => {
      const meta = SHOWCASE_META[currentSlide];
      const idx = meta ? FEATURES.findIndex((f) => f.id === meta.feature) : 0;
      const shotIdx = currentSlide === 2 ? 1 : 0;
      openFeature(idx >= 0 ? idx : 0, shotIdx);
    });
  }

  mClose?.addEventListener('click', closeFeature);
  mPrev?.addEventListener('click', () => openFeature(activeFeatIdx - 1, 0));
  mNext?.addEventListener('click', () => openFeature(activeFeatIdx + 1, 0));
  modal?.addEventListener('click', (e) => {
    if (e.target === modal) closeFeature();
  });
  document.addEventListener('keydown', (e) => {
    if (!modal || !modal.classList.contains('open')) return;
    if (e.key === 'Escape') closeFeature();
    else if (e.key === 'ArrowLeft') openFeature(activeFeatIdx - 1, 0);
    else if (e.key === 'ArrowRight') openFeature(activeFeatIdx + 1, 0);
  });

  // Copy quickstart command
  const copyBtn = document.getElementById('copy-cmd');
  if (copyBtn) {
    copyBtn.addEventListener('click', async () => {
      const cmd = [
        `git clone ${cfg.github_url}.git`,
        'cd mirrormere && uv sync --python 3.12',
        'cd frontend && pnpm install && pnpm build && cd ..',
        'uv run mirrormere open',
      ].join('\n');
      try {
        await navigator.clipboard.writeText(cmd);
        copyBtn.textContent = 'Copied!';
        window.setTimeout(() => {
          copyBtn.textContent = 'Copy';
        }, 1800);
      } catch {
        // Ignore clipboard denial
      }
    });
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initPublicHome, { once: true });
} else {
  initPublicHome();
}
