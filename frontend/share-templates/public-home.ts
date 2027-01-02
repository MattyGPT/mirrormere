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
    url: 'mirrormere v5 \u2014 6K Timeline, SD Importer & Batch Develop',
    cap: 'Virtualized 60fps 6K timeline with V Justified/Square toggle, SD Card Shoot Importer, Eye-Locked 1:1 Burst Culler, and floating Batch Develop Bar.',
    feature: 'sd-batch',
  },
  {
    url: 'mirrormere.app/s/autumn-horizons \u2014 Strict-CSP Proofing Gallery',
    cap: 'Scrolling Ken Burns hero reel, zero-crop justified & Magazine Stream views, Guest Proofing Pick Goals & Notes, and 1-click ZIP downloads on OCI CDN.',
    feature: 'sharing',
  },
  {
    url: 'mirrormere.app/s/autumn-horizons#photo \u2014 Lightbox & QR Share Sheet',
    cap: '0ms pre-decoded fullscreen lightbox with ambient color glow, #photo deep links, native device share, and instant scannable SVG QR codes.',
    feature: 'sharing',
  },
  {
    url: 'mirrormere v5 \u2014 120fps WebGL2 Linear Darkroom & RAW AI Denoise',
    cap: '32-bit linear WebGL2 darkroom with Bradford WB, 8-ch HSL, 3-Way Grading, OKLab Reference Look Transfer, Click-to-Mask, Bayer ONNX / BM3D RAW Denoise & 16-bit DNG export.',
    feature: 'darkroom',
  },
  {
    url: 'mirrormere v5 \u2014 Sub-2ms Hybrid Search & Instant Matching Folders',
    cap: 'Float16 BLAS + RRF search across FTS5, bge-small, CLIP, OCR & Whisper with structured tokens (person:, camera:, rating:4+, iso:, year:) and semantic folder jumps.',
    feature: 'ai-search',
  },
  {
    url: 'mirrormere v5 \u2014 GPX Bridge, Story Trips & Offline Maps',
    cap: '5 key-free cached map styles with SQLite R-Tree clustering, Mercator lasso & filmstrip, Camera-to-Phone GPX Bridge, and automatic Multi-Stop Story Trips.',
    feature: 'maps',
  },
  {
    url: 'mirrormere v5 \u2014 Print Studio: Photo Books, Calendars & AI Curator',
    cap: 'Prompt-driven AI Print Curator ("Why this shot?" rationales + Runner-Up swaps), physical mm spreads, and Printable 12-Month Calendars with US/Liturgical & auto-age family holidays.',
    feature: 'books',
  },
  {
    url: 'mirrormere v5 \u2014 Offline Android Companion & Responsive PWA',
    cap: 'Kotlin + NavCompose Android app with Room + Paging 3 offline cache, resumable chunked multi-GB uploads, Motion Photos, ExoPlayer, and Passkey-protected mobile web.',
    feature: 'mobile',
  },
];

const FEATURES: FeatureDetail[] = [
  {
    id: 'darkroom',
    ico: '\uD83C\uDFA8',
    kicker: '120fps WebGL2 32-Bit Linear Pipeline',
    title: 'WebGL2 Linear Darkroom & RAW AI Denoise',
    lead: 'Develop RAW and JPEG photos in scene-referred 32-bit floating-point linear light at 120fps while your original files remain strictly untouched (O_RDONLY) on disk.',
    bullets: [
      'Bradford Chromatic Adaptation white balance, parametric Tone Curve, 8-channel HSL, 3-Way Color Grading, live Histogram & Vectorscope, and J Highlight/Shadow Clipping Zebras.',
      '8 skin-protected 32\u00B3 OKLab procedural Film Looks, custom .cube 3D LUTs, Reference-Photo OKLab Look Transfer, Virtual Copies, and Copy/Paste/Sync across shoots.',
      'Alt-drag Sharpening Mask edge preview, local 0-VRAM Click-to-Mask point selection (BiRefNet / Depth Anything V2 + guided matte), and non-destructive Spot Heal & Clone Stamp.',
      'DeepPRIME-class local pre-demosaic Bayer ONNX (RawNIND UtNet2, RawForge TreeNet) + zero-download Anscombe BM3D RAW denoising with 0\u2013100% luminance-only Amount and 16-bit Linear DNG export.',
    ],
    tags: ['120fps WebGL2', 'Bradford WB', 'OKLab Look Transfer', 'Bayer ONNX Denoise', '16-Bit Linear DNG', 'Virtual Copies'],
    shots: [
      {
        label: 'WebGL2 Darkroom & Scopes',
        src: '/site/screenshots/02-loupe-editor.png?v=2',
        cap: 'Loupe view with 32-bit linear Develop drawer, live Histogram & Vectorscope, OKLab Film Looks, and local RAW AI Denoise.',
      },
      {
        label: '6K Culling & Sync Grid',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Copy, paste, and sync Develop recipes or Virtual Copies across any multi-selection in the 6K virtualized grid.',
      },
    ],
  },
  {
    id: 'sd-batch',
    ico: '\uD83D\uDCF7',
    kicker: 'Rapid Shoot Ingest & Burst Culling',
    title: 'SD Card Shoot Importer & Batch Develop',
    lead: 'Go from camera SD card to leveled, styled, denoised selects in minutes — with zero duplicate clutter and keyboard-speed burst culling.',
    bullets: [
      'Auto-detects mounted DCIM camera cards with pre-copy duplicate detection, RAW+JPEG pairing, flexible date templates ({YYYY}/{MM}/{YYYY}-{MM}-{DD}, {Shoot}), and optional filename normalization.',
      'Non-destructively apply your House Style or Develop Preset, run Auto-Horizon Straighten, and trigger ISO-gated RAW AI Denoise (e.g. ISO \u2265 1600) automatically on import.',
      'Multi-select across Timeline, Folders, or Collections (Shift+Click, Ctrl+A, or rubber-band drag marquee) to open the floating Batch Develop Bar for en-masse presets, sync, leveling, and denoising.',
      'Eye-Locked 1:1 Native Zoom (Z) and Focus Peaking (F) make picking the tack-sharp winner from rapid burst stacks effortless.',
    ],
    tags: ['DCIM Auto-Detect', 'Pre-Copy Dedupe', 'Auto-Horizon', 'ISO-Gated Denoise', 'Batch Develop Bar', 'Eye-Locked 1:1'],
    shots: [
      {
        label: '6K Grid & Batch Develop',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Select photos with marquee drag or Shift+Click to apply House Style, Auto-Horizon, or RAW AI Denoise in one click.',
      },
      {
        label: 'Loupe Sharpness & Develop',
        src: '/site/screenshots/02-loupe-editor.png?v=2',
        cap: 'Inspect eyes at 1:1 zoom with Focus Peaking before picking winners and stepping straight into Develop.',
      },
    ],
  },
  {
    id: 'folders-inbox',
    ico: '\uD83D\uDCC2',
    kicker: 'Effortless Organization & Atomic File Moves',
    title: 'Smart Semantic Folders & Phone Inbox',
    lead: 'Triage incoming phone photos without friction and navigate decades of nested folder trees with natural multi-token search and drag-and-drop moves.',
    bullets: [
      'Semantic & multi-token Folder Search matches naturally across nested paths and punctuation — typing "evie\'s birthday" instantly finds "Evie\'s 11th birthday".',
      'Move selected photos in Folders via Move to Folder\u2026 or drag-and-drop straight onto any left-tree folder, atomically preserving edits and tags with a 1-click Undo toast.',
      'Phone Inbox offers an Immediate Trash checkbox for instant single-click cleanup alongside Staged Trash review for safe batch verification.',
      'Stage for Filing opens the searchable Library Folder Picker with AI-suggested folders, inline folder creation, and 1-click Unstage before filing.',
    ],
    tags: ['Semantic Folder Search', 'Drag & Drop + Undo', 'Immediate Trash Toggle', 'Folder Picker', '1-Click Unstage'],
    shots: [
      {
        label: 'Instant Matching Folders & Search',
        src: '/site/screenshots/07-hybrid-search.png?v=2',
        cap: 'Jump directly to matching folders from / Search or filter deeply nested folder trees semantically.',
      },
      {
        label: 'Timeline & Folder Browsing',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Switch seamlessly between chronological Timeline, on-disk Folder Tree, and Phone Inbox triage.',
      },
    ],
  },
  {
    id: 'books',
    ico: '\uD83D\uDCD6',
    kicker: 'Print Studio & AI Curation',
    title: 'Print Studio: Books, Calendars & AI Curator',
    lead: 'Transform your best memories into physical coffee-table photo books and 12-month family calendars with AI curation and millimeter print accuracy.',
    bullets: [
      'Prompt-driven Local & Cloud AI Print Curator builds balanced spreads from your creative brief, attaching transparent "Why this shot?" rationales and 1-click Runner-Up swaps to every slot.',
      'Physical-scale millimeter spreads with bleed/trim guides, drag-and-drop filmstrip placement, live Color Harmony palettes, and <240 DPI resolution preflight warnings.',
      'Printable 12-Month Wall & Desk Photo Calendars with toggleable US Federal & Liturgical holidays plus auto-age family Birthdays & Anniversaries.',
      'One-click Print Lab Presets (Blurb, Saal Digital, WhiteWall, Artifact Uprising) exporting print-ready 300-DPI PDF and spread JPEGs.',
    ],
    tags: ['AI Print Curator', 'Printable Calendars', 'Auto-Age Holidays', 'Bleed & Trim Guides', '300-DPI Lab PDF'],
    shots: [
      {
        label: 'Print Studio Spread Composer',
        src: '/site/screenshots/04-photobook-builder.png?v=2',
        cap: 'Compose physical mm spreads or 12-month calendars with AI rationales, Color Harmony palettes, and Blurb/Saal/WhiteWall presets.',
      },
      {
        label: 'Proofing to Print Workflow',
        src: '/site/screenshots/05-share-gallery.png?v=2',
        cap: 'Turn family Guest Proofing favorites directly into a pre-filled Photo Book or Calendar in one click.',
      },
    ],
  },
  {
    id: 'sharing',
    ico: '\u26A1',
    kicker: 'Direct OCI Edge + Strict CSP CDN',
    title: 'Editorial Share Galleries & Guest Proofing',
    lead: 'Publish magazine-grade photo & video albums with zero guest sign-in nags, strict script-src \'self\' CSP security, and a built-in Guest Proofing loop straight into Print Studio.',
    bullets: [
      'External Vite-built static bundles enforce strict script-src \'self\' CSP with zero inline scripts, zero inline handlers, and GPS/EXIF stripped by default.',
      'Scrolling Ken Burns hero cover reel, 3 live editorial themes (Obsidian, Editorial Paper, Cinema), zero-crop Justified Grid & Magazine Stream toggle, and 0ms pre-decoded lightbox.',
      'Guest Proofing Pick Goals (e.g. "Pick 25 favorites for our book") & per-photo Guest Notes feed straight back into Shared Links with 1-click Create Book / Calendar from Guest Picks.',
      'In-page Share Sheet with #photo=ID deep links, scannable inline SVG QR codes, Range-streamed MP4 video, 1-click Download All / My Favorites (.zip), and instant 410 revocation.',
    ],
    tags: ['Guest Proofing Loop', 'Strict CSP', 'OCI + Cloudflare CDN', 'QR Share Sheet', '1-Click ZIP', 'Instant 410 Revoke'],
    shots: [
      {
        label: 'Gallery & Guest Proofing',
        src: '/site/screenshots/05-share-gallery.png?v=2',
        cap: 'Scrolling hero cover reel, Grid / Editorial toggle, Guest Proofing Pick Goal bar, and zero-crop justified masonry.',
      },
      {
        label: 'Lightbox & QR Share Sheet',
        src: '/site/screenshots/06-share-sheet-lightbox.png?v=2',
        cap: 'Ambient-glow lightbox with filmstrip and in-page Share Sheet offering deep links, SMS/WhatsApp/Email, and instant QR scan.',
      },
    ],
  },
  {
    id: 'ai-search',
    ico: '\uD83D\uDD0D',
    kicker: '0-VRAM Float16 BLAS + USearch HNSW',
    title: '0-VRAM Hybrid AI Search & People',
    lead: 'Search 130,000+ photos by natural language, visual similarity, faces, pets, image text, or spoken video audio — entirely on local CPU in under 2 milliseconds.',
    bullets: [
      'Float16 BLAS vector cache + Reciprocal Rank Fusion unites SQLite FTS5 keywords, 384-d bge-small text vectors, 512-d CLIP visual embeddings (Find Similar), RapidOCR, and faster-whisper transcripts.',
      'Type structured search operators directly in / or Ctrl+K — person:, camera:, lens:, rating:4+, iso:, year: — alongside Instant Matching Folders and 1-click Smart Collections.',
      'USearch HNSW face clustering with Eye Aspect Ratio (EAR) blink detection, Smart Combobox naming, Batch Merge, negative "Not This Person" constraints, Ctrl+Z undo, and Pets Re-ID.',
      'Ask Mirrormere (a) offers conversational library discovery respecting Global Offline Mode and 5-layer privacy guardrails.',
    ],
    tags: ['float16 BLAS + RRF', 'Structured Tokens', 'USearch HNSW', 'RapidOCR + Whisper', '0 MiB VRAM'],
    shots: [
      {
        label: 'Hybrid Search Command Bar',
        src: '/site/screenshots/07-hybrid-search.png?v=2',
        cap: 'Smart / Keywords / Meaning search with structured tokens, EXIF facets, Instant Matching Folders, and sub-2ms RRF results.',
      },
      {
        label: '6K Timeline & Smart Curation',
        src: '/site/screenshots/01-timeline-grid.png?v=2',
        cap: 'Jump straight from Search, Instant Folders, or Smart Collections into the 60fps virtualized 6K timeline.',
      },
    ],
  },
  {
    id: 'maps',
    ico: '\uD83C\uDF0E',
    kicker: 'Geospatial Tagging & Travel Stories',
    title: 'GPX Bridge, Story Trips & Offline Maps',
    lead: 'Explore decades of travel across continents on key-free locally cached maps, sync GPX tracks onto camera shoots, and relive journeys as Multi-Stop Story Trips.',
    bullets: [
      'Camera-to-Phone GPX Bridge imports phone GPX logs with clock-offset calibration to geotag dedicated mirrorless and DSLR shoots automatically.',
      'Multi-Stop Story Trips automatically group away-from-home travel into interactive route maps, daily stops, and highlight chapters.',
      '5 key-free locally cached map styles (Dark, Streets, Satellite, Terrain, Offline) with SQLite R-Tree clustering and Mercator lasso filtering paired with a synchronized bottom filmstrip.',
      'Dedicated Needs GPS studio with CLIP visual clues, Saved Places, Capture Date timezone fixes, and safe batched background ExifTool EXIF/XMP writing.',
    ],
    tags: ['GPX Bridge', 'Story Trips', 'Mercator Lasso', 'SQLite R-Tree', 'Offline GeoNames', 'Batched ExifTool'],
    shots: [
      {
        label: 'Interactive World Photo Map',
        src: '/site/screenshots/03-world-map.png?v=2',
        cap: 'Dark world map with R-Tree photo clusters, Mercator lasso filtering, GPX Bridge, and Multi-Stop Story Trips.',
      },
    ],
  },
  {
    id: 'mobile',
    ico: '\uD83D\uDCF1',
    kicker: 'Offline-Capable Android & Mobile Web',
    title: 'Native Offline Android App & Mobile PWA',
    lead: 'Take your entire library and editorial share galleries anywhere — via our signed Kotlin + Jetpack Navigation Compose Android app with Room + Paging 3 offline caching.',
    bullets: [
      'Room + Paging 3 offline cache keeps your timeline, favorites, and metadata snappy and browsable even offline or on spotty cellular connections.',
      'Resumable chunked multi-GB uploads transfer long 4K videos and RAW bursts reliably into Phone Inbox with full Folder Picker filing.',
      'Motion Photos & Media3 ExoPlayer video, debounced Web Mercator tile maps, Ask AI, 4K Nano Banana edits, Android Share Sheet upload, Biometric lock, and strictly opt-in background camera sync.',
      'Passkey (WebAuthn) and TOTP MFA remote access over Tailscale WireGuard + Cloudflare Tunnel with automatic read-only OCI Standby failover.',
    ],
    tags: ['NavCompose', 'Room + Paging 3', 'Chunked Multi-GB Uploads', 'Motion Photos', 'Passkeys + MFA'],
    shots: [
      {
        label: 'Android App, Gallery & QR Sheet',
        src: '/site/screenshots/08-mobile-companion.png?v=2',
        cap: 'Touch-first Android companion alongside responsive editorial public share galleries and mobile QR share sheet.',
      },
      {
        label: 'Responsive Editorial Galleries',
        src: '/site/screenshots/05-share-gallery.png?v=2',
        cap: 'Zero-app guest viewing scales cleanly from 360px phones to 6K displays with strict CSP.',
      },
    ],
  },
  {
    id: 'mcp-cli',
    ico: '\u2328',
    kicker: 'Agent-Ready Stdio MCP & Verified Models',
    title: 'Local MCP Server, Model Manager & CLI',
    lead: 'Automate every photography workflow from the terminal, verify local ONNX weights with SHA-256 checksums, and connect AI assistants locally with zero open ports.',
    bullets: [
      'mirrormere mcp runs a dependency-free local stdio JSON-RPC 2.0 MCP server for Claude Desktop, Cursor, and Antigravity — zero TCP sockets, read-only by default, explicit --allow-edits for non-destructive catalog actions.',
      'Local AI Model Manager (UI & mirrormere models list/install/verify/remove) downloads optional ONNX Denoise, Mask, and Pet weights with strict SHA-256 verification and Global Offline Mode enforcement.',
      'Scriptable headless CLI covers SD card imports (mirrormere import-card), local RAW denoising (mirrormere denoise), online VACUUM INTO full .tar.zst archives (mirrormere backup --full), and lock-checked restore.',
      'Comprehensive in-app Help & Reference page puts searchable shortcuts, workflows, search operators, and copyable CLI snippets one click away.',
    ],
    tags: ['mirrormere mcp', 'Zero TCP Ports', 'SHA-256 Models', 'backup --full', 'Global Offline Mode'],
    shots: [
      {
        label: 'CLI, Sharing & Strict CSP Architecture',
        src: '/site/screenshots/06-share-sheet-lightbox.png?v=2',
        cap: 'Every local catalog, export, model verification, and gallery workflow is scriptable via CLI or local stdio MCP.',
      },
      {
        label: 'Searchable Catalog for Local Agents',
        src: '/site/screenshots/07-hybrid-search.png?v=2',
        cap: 'Local MCP exposes search_photos, get_photo_info, EXIF-stripped previews, and opt-in non-destructive collections & recipes.',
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

  // Privacy-first, cookie-less first-party analytics beacon
  const homeStartedAt = Date.now();
  let homeDwellSent = false;
  const detectHomeScreen = (): string => {
    const w = window.innerWidth || 0;
    if (w >= 2560) return '4k+';
    if (w >= 1024) return 'desktop';
    if (w >= 640) return 'tablet';
    return 'mobile';
  };
  const sendPublicBeacon = (eventType: string, extra?: Record<string, unknown>): void => {
    if (typeof navigator.sendBeacon !== 'function') return;
    try {
      const pathname = window.location.pathname || '/about';
      const body = JSON.stringify({
        surface: 'about',
        event_type: eventType,
        path: pathname === '/' || pathname === '/about' || pathname === '/home' ? pathname : '/about',
        ...(extra || {}),
      });
      navigator.sendBeacon('/api/public/beacon', new Blob([body], { type: 'application/json' }));
    } catch {
      // Ignore offline/transport errors
    }
  };
  try {
    const qs = new URLSearchParams(window.location.search);
    sendPublicBeacon('page_view', {
      referrer: document.referrer || '',
      screen_bucket: detectHomeScreen(),
      utm_source: qs.get('utm_source') || undefined,
      utm_medium: qs.get('utm_medium') || undefined,
      utm_campaign: qs.get('utm_campaign') || undefined,
    });
  } catch {
    sendPublicBeacon('page_view', { referrer: document.referrer || '' });
  }
  const flushHomeDwell = (): void => {
    if (homeDwellSent) return;
    const elapsed = Date.now() - homeStartedAt;
    if (elapsed >= 1500) {
      homeDwellSent = true;
      sendPublicBeacon('engagement', { duration_ms: elapsed });
    }
  };
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') flushHomeDwell();
  });
  window.addEventListener('pagehide', flushHomeDwell);
  document.querySelectorAll<HTMLAnchorElement>('a[href]').forEach((link) => {
    const href = link.getAttribute('href') || '';
    if (href.includes('github.com') || href === '/app') {
      link.addEventListener('click', () => {
        sendPublicBeacon('outbound_click', {
          meta: {
            label: href.includes('github.com') ? 'GitHub' : 'Sign In / Open Library',
            href: href.slice(0, 120),
          },
        });
      });
    }
  });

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
    sendPublicBeacon('feature_click', { meta: { feature: feat.id, title: feat.title } });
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

  // Copy quickstart & v5 CLI commands
  const copyBtn = document.getElementById('copy-cmd');
  if (copyBtn) {
    copyBtn.addEventListener('click', async () => {
      const cmd = [
        `git clone ${cfg.github_url}.git`,
        'cd mirrormere && uv sync --python 3.12',
        'cd frontend && pnpm install --frozen-lockfile && pnpm build && cd ..',
        'uv run mirrormere open',
        'uv run mirrormere models list',
        'uv run mirrormere import-card /media/SD/DCIM --library-id 1 --house-style --ai-denoise',
        'uv run mirrormere mcp',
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
