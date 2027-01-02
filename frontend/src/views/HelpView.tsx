import React, { useCallback, useMemo, useRef, useState } from 'react';
import {
  BookOpen,
  Camera,
  Check,
  Compass,
  Copy,
  FolderInput,
  HelpCircle,
  Keyboard,
  Palette,
  Printer,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Terminal,
  X,
} from 'lucide-react';

export interface HelpViewProps {
  onClose?: () => void;
  onNavigateView?: (view: string) => void;
  onOpenSettings?: (tab?: number | string) => void;
  onOpenCardImport?: () => void;
  onOpenShortcuts?: () => void;
}

interface ShortcutRow {
  keys: string[];
  description: string;
  keywords?: string;
}

interface ShortcutGroup {
  title: string;
  rows: ShortcutRow[];
}

interface GuideCard {
  id: string;
  title: string;
  body: string;
  bullets?: string[];
  badge?: string;
  keywords?: string;
  action?: {
    label: string;
    kind: 'navigate' | 'settings' | 'card-import' | 'shortcuts';
    target?: string;
  };
}

interface OperatorRow {
  token: string;
  example: string;
  description: string;
  keywords?: string;
}

interface CliCommandRow {
  id: string;
  command: string;
  description: string;
  keywords?: string;
}

interface HelpSectionDef {
  id: string;
  number: string;
  shortTitle: string;
  title: string;
  subtitle: string;
  icon: React.ComponentType<{ className?: string }>;
  keywords?: string;
  cards?: GuideCard[];
  shortcutGroups?: ShortcutGroup[];
  operators?: OperatorRow[];
  cliCommands?: CliCommandRow[];
  mcpSnippet?: string;
}

const POPULAR_SEARCHES = ['denoise', 'trash', 'calendar', 'gpx', 'z', 'mcp'] as const;

const MCP_CONFIG_SNIPPET = `{
  "mcpServers": {
    "mirrormere": {
      "command": "uv",
      "args": ["run", "mirrormere", "mcp"]
    }
  }
}`;

const HELP_SECTIONS: HelpSectionDef[] = [
  {
    id: 'getting-started',
    number: '01',
    shortTitle: 'Getting Started',
    title: 'Getting Started & Core Philosophy',
    subtitle: 'Local-first architecture where your original photos remain strictly yours — forever.',
    icon: Compass,
    keywords: 'philosophy local-first read-only o_rdonly non-destructive libraries inbox loopback passkey mfa',
    cards: [
      {
        id: 'local-first-ro',
        title: '100% Local-First (O_RDONLY Originals)',
        badge: 'Core Guarantee',
        body: 'Your main photo folders are opened read-only (O_RDONLY) during indexing and browsing. Catalog SQLite databases, multi-tier WebP proxies, cached AI masks, shadow XMP sidecars, and variants live cleanly inside OS-native platformdirs directories.',
        bullets: [
          'Original files are never altered unless you explicitly invoke an action (filing from Inbox, writing EXIF/XMP sidecars, approving Replace Original, or sending a file to desktop Trash).',
          'Zero cloud lock-in, zero mandatory uploads, and zero background database daemons.',
        ],
        keywords: 'o_rdonly platformdirs sidecar proxy disk immutable privacy',
      },
      {
        id: 'non-destructive-edits',
        title: 'Non-Destructive Parametric Edits & Variants',
        badge: 'Safe by Default',
        body: 'Every Develop slider, 3D LUT, tone curve, crop, selective mask, spot heal stroke, and Virtual Copy is stored as lightweight metadata in catalog.db and rendered live on your GPU.',
        bullets: [
          'Revert any frame back to its original pixels at any time with zero generation loss.',
          'Export baked JPEGs, 16-bit Linear DNGs, or Lightroom/Darktable/DxO-compatible .xmp sidecars on demand.',
        ],
        keywords: 'non-destructive parametric xmp virtual copy history undo',
      },
      {
        id: 'libraries-inbox',
        title: 'Libraries & Phone Inbox',
        body: 'Register one or more Main Libraries for your organized photo archive and optional Phone Inbox folders (for Resilio Sync, Syncthing, or Android Companion uploads).',
        bullets: [
          'Phone Inbox items are fully indexed with EXIF, faces, GPS, and AI tags before you file them into your main library.',
          'Configure folders, storage paths, and watches anytime in Settings → Libraries.',
        ],
        keywords: 'library folder setup scan inbox resilo syncthing',
        action: {
          label: 'Open Settings → Libraries',
          kind: 'settings',
          target: 'libraries',
        },
      },
      {
        id: 'loopback-vs-remote',
        title: 'Loopback Auto-Admin vs. Remote Passkey & MFA',
        body: 'When running locally on 127.0.0.1 loopback, Mirrormere gives you frictionless desktop access without login walls. Enabling remote access (--allow-remote) enforces hardened authentication.',
        bullets: [
          'Remote browsers authenticate with FIDO2 WebAuthn Passkeys or scrypt password + TOTP MFA.',
          'Native Android devices connect using revocable per-device SHA-256 Bearer tokens (mmt_*).',
        ],
        keywords: 'loopback localhost 127.0.0.1 passkey webauthn totp mfa bearer token security auth',
        action: {
          label: 'Open Settings → Remote & Security',
          kind: 'settings',
          target: 'remote-edge',
        },
      },
    ],
  },
  {
    id: 'shortcuts',
    number: '02',
    shortTitle: 'Keyboard Shortcuts',
    title: 'Keyboard Shortcuts & Vim Navigation',
    subtitle: 'Keyboard-first speed across grids, culling, and darkroom editing. Bare keys pause automatically inside text inputs and modals.',
    icon: Keyboard,
    keywords: 'keyboard shortcuts hotkeys vim keybindings navigation culling loupe darkroom zoom undo',
    shortcutGroups: [
      {
        title: 'Grid Navigation & Multi-Select',
        rows: [
          {
            keys: ['h', 'j', 'k', 'l'],
            description: 'Move focus left / down / up / right across Timeline, Folders & Collections (or Arrow keys)',
            keywords: 'vim arrows move tile grid navigate',
          },
          {
            keys: ['g g', 'G'],
            description: 'Jump to newest (top) / oldest loaded photo (bottom)',
            keywords: 'top bottom scroll jump',
          },
          {
            keys: ['Enter'],
            description: 'Open focused photo in Loupe viewer',
            keywords: 'open view photo',
          },
          {
            keys: ['V'],
            description: 'Toggle Justified Aspect-Ratio vs. Square grid layout',
            keywords: 'justified square aspect ratio masonry layout',
          },
          {
            keys: ['J'],
            description: 'Cycle tile Badge Density (All → Minimal → None) in grid; toggle Clipping Zebras in Loupe',
            keywords: 'badge density overlay clipping zebras highlights shadows',
          },
          {
            keys: ['-', '+'],
            description: 'Adjust Timeline tile density (Cozy / Balanced / Dense)',
            keywords: 'zoom size columns grid density',
          },
          {
            keys: ['Ctrl+A'],
            description: 'Select all loaded photos in current grid',
            keywords: 'select all batch',
          },
          {
            keys: ['Shift+Click', 'Drag'],
            description: 'Range multi-select, Ctrl+Click to toggle, or Rubber-band drag marquee across tiles',
            keywords: 'rubber-band drag marquee selection range shift click',
          },
        ],
      },
      {
        title: 'Culling & Triage',
        rows: [
          {
            keys: ['0', '1', '…', '5'],
            description: 'Clear (0) or assign 1–5 star rating on focused or all selected photos',
            keywords: 'star rating rate cull triage',
          },
          {
            keys: ['P'],
            description: 'Pick (keep) active or selected photos',
            keywords: 'pick flag keep cull',
          },
          {
            keys: ['X'],
            description: 'Reject active or selected photos',
            keywords: 'reject flag discard cull',
          },
          {
            keys: ['U'],
            description: 'Unflag (clear Pick / Reject flag) on active or selected photos',
            keywords: 'unflag clear flag',
          },
          {
            keys: ['Del', 'Ctrl+Backspace'],
            description: 'Move active, selected, or all Rejected photos to Trash or delete from disk',
            keywords: 'delete trash remove rejected bulk purge',
          },
          {
            keys: ['[', ']', 'B'],
            description: 'Step through burst shots / Pick Best Shot winner',
            keywords: 'burst stack winner best shot',
          },
        ],
      },
      {
        title: 'Loupe & Darkroom',
        rows: [
          {
            keys: ['E'],
            description: 'Toggle Develop (WebGL2 Linear Darkroom) panel',
            keywords: 'edit develop darkroom sliders',
          },
          {
            keys: ['R'],
            description: 'Toggle Interactive Crop & Straighten overlay (auto-fits rotated frame to eliminate black edges; Enter / Esc to finish)',
            keywords: 'crop straighten horizon rotate aspect ratio r auto-fit',
          },
          {
            keys: ['I'],
            description: 'Toggle Info, EXIF metadata, histogram & AI Tags inspector',
            keywords: 'info exif metadata inspector',
          },
          {
            keys: ['Z'],
            description: 'Toggle 1:1 Native Zoom & Eye-Locked Burst Zoom (lowercase z opens Faces Close-Up strip)',
            keywords: 'zoom 1:1 native eye-locked burst faces close-up sharpness z',
          },
          {
            keys: ['F'],
            description: 'Toggle Focus Peaking edge overlay / Face Boxes in Loupe',
            keywords: 'focus peaking sharpness face boxes overlay',
          },
          {
            keys: ['\\'],
            description: 'Hold or toggle Original vs. Edited comparison (Before / After)',
            keywords: 'before after hold original compare backslash',
          },
          {
            keys: ['J'],
            description: 'Toggle Highlight & Shadow Clipping Zebras in Loupe / Darkroom',
            keywords: 'clipping zebras blowout highlights shadows warning',
          },
          {
            keys: ['Ctrl+Z', 'Ctrl+Shift+Z'],
            description: 'Darkroom History Undo / Redo (also undoes People & Face actions)',
            keywords: 'undo redo history step revert ctrl+z',
          },
          {
            keys: ['Alt+Drag'],
            description: 'Hold Alt while dragging Sharpening Masking slider to preview white-on-black edge mask',
            keywords: 'alt drag sharpening mask masking edges threshold',
          },
          {
            keys: ['Dbl-Click'],
            description: 'Double-click any Develop slider or label to reset to default',
            keywords: 'reset slider default',
          },
          {
            keys: ['Space'],
            description: 'Play / Pause video or Apple Live Photo / Motion Photo playback',
            keywords: 'play pause video live motion',
          },
        ],
      },
      {
        title: 'Global & View Chords (g + key)',
        rows: [
          {
            keys: ['/', 'Ctrl+K'],
            description: 'Open Hybrid Search & Filters command bar (with Instant Matching Folders)',
            keywords: 'search find filter command bar',
          },
          {
            keys: ['A'],
            description: 'Open Ask Mirrormere conversational AI assistant',
            keywords: 'ask ai chat assistant',
          },
          {
            keys: ['?'],
            description: 'Toggle compact Keyboard Shortcuts overlay',
            keywords: 'shortcuts help overlay question mark',
          },
          {
            keys: [',', 'Ctrl+,'],
            description: 'Open Settings',
            keywords: 'settings preferences config',
          },
          {
            keys: ['Esc'],
            description: 'Close Loupe, overlay, modal, drawer, or exit search input',
            keywords: 'escape close dismiss back',
          },
          {
            keys: ['g t', 'g l', 'g i'],
            description: 'Jump to Timeline (g t), Folders (g l), or Phone Inbox (g i)',
            keywords: 'timeline folders inbox goto',
          },
          {
            keys: ['g f', 'g c', 'g m', 'g r'],
            description: 'Jump to People (g f), Collections (g c), Photo Map (g m), or Trips (g r)',
            keywords: 'people faces collections albums map trips goto',
          },
          {
            keys: ['g b', 'g o', 'g d', 'g s'],
            description: 'Jump to Print Studio (g b), On This Day (g o), Clean Up (g d), or Shared Links (g s)',
            keywords: 'books print calendar memories cleanup duplicates shares goto',
          },
          {
            keys: ['g h', 'g p'],
            description: 'Open Darkroom Briefing (g h) or toggle Background Tasks drawer (g p)',
            keywords: 'briefing pipeline tasks jobs background',
          },
        ],
      },
    ],
  },
  {
    id: 'sd-import-batch',
    number: '03',
    shortTitle: 'SD Import & Batch',
    title: 'SD Card Shoot Importer & Batch Develop',
    subtitle: 'Ingest entire camera cards cleanly with automatic deduplication, styling, horizon leveling, and high-ISO RAW denoising.',
    icon: Camera,
    keywords: 'sd card dcim shoot importer duplicate skip template house style preset auto-horizon denoise batch develop',
    cards: [
      {
        id: 'sd-card-detect',
        title: 'DCIM Auto-Detect, Deduplication & Date Templates',
        badge: 'Shoot Importer',
        body: 'Open Import from SD Card from the top rail to detect mounted camera cards (DCIM) or choose any shoot directory. Mirrormere scans files before copying so existing frames are skipped cleanly.',
        bullets: [
          'Pre-copy duplicate detection checks content hash & EXIF timestamps while keeping RAW+JPEG pairs grouped together.',
          'Organize automatically with flexible path templates such as {YYYY}/{MM}/{YYYY}-{MM}-{DD} or {YYYY}/{Shoot} plus optional filename normalization.',
        ],
        keywords: 'dcim sd card usb camera reader duplicate skip raw+jpeg template rename',
        action: {
          label: 'Launch Import from SD Card',
          kind: 'card-import',
        },
      },
      {
        id: 'import-develop-pipeline',
        title: 'Apply House Style, Auto-Horizon & ISO-Gated RAW AI Denoise',
        body: 'Turn raw camera dumps into a coherent, leveled, clean contact sheet on import — completely non-destructively.',
        bullets: [
          'Apply your configured House Style or any saved Develop Preset automatically to every imported shot.',
          'Enable Auto-Horizon Straighten to detect tilted horizons and apply precise non-destructive rotation angles.',
          'Enable ISO-gated RAW AI Denoise (e.g. ISO ≥ 1600) so only high-ISO RAW files automatically queue for Bayer AI denoising.',
        ],
        keywords: 'house style preset auto-horizon straighten level iso gated raw ai denoise import',
      },
      {
        id: 'batch-develop-bar',
        title: 'Batch Develop Bar (Timeline, Folders & Collections)',
        badge: 'Multi-Select',
        body: 'Select multiple photos in Timeline, Folders, or Collections using Shift+Click, Ctrl+A, or rubber-band drag marquee to reveal the floating Batch Develop Bar.',
        bullets: [
          'Apply House Style or any Develop Preset across dozens or hundreds of selected shots in one click.',
          'Run batch Auto-Horizon Straighten, sync edit settings from an anchor frame, or enqueue batch RAW AI Denoise without opening Loupe.',
        ],
        keywords: 'batch develop bar multi-select sync preset house style auto-horizon denoise timeline folders collections',
        action: {
          label: 'Go to Timeline',
          kind: 'navigate',
          target: 'timeline',
        },
      },
    ],
  },
  {
    id: 'inbox-folders',
    number: '04',
    shortTitle: 'Inbox & Folders',
    title: 'Inbox & Folder Organization Workflows',
    subtitle: 'Rapidly triage phone uploads, locate nested shoots with natural multi-token search, and move photos atomically with instant Undo.',
    icon: FolderInput,
    keywords: 'inbox trash immediate stage filing folder picker unstage semantic folder search drag drop move undo',
    cards: [
      {
        id: 'inbox-immediate-trash',
        title: 'Immediate Trash vs. Staged Trash Review',
        badge: 'Phone Inbox',
        body: 'Tailor Phone Inbox triage speed to your comfort level with the Immediate Trash checkbox in the Inbox toolbar.',
        bullets: [
          'Checked (Immediate Trash): Clicking Trash sends a discard straight to safe desktop Trash immediately for zero-friction cleanup.',
          'Unchecked (Staged Trash): Discards are marked for review first so you can double-check every photo before committing a batch trash.',
        ],
        keywords: 'immediate trash checkbox staged trash review discard delete inbox',
        action: {
          label: 'Open Phone Inbox',
          kind: 'navigate',
          target: 'inbox',
        },
      },
      {
        id: 'inbox-stage-filing',
        title: 'Stage for Filing with Searchable Folder Picker & 1-Click Unstage',
        body: 'Click Stage for Filing on any photo or event group to open the searchable Library Folder Picker — complete with AI-suggested destination folders and inline Create New Folder.',
        bullets: [
          'Every staged photo shows its chosen destination badge right on the card.',
          'Changed your mind? Click Unstage on any item in one click before executing the atomic File batch.',
        ],
        keywords: 'stage for filing folder picker unstage ai suggestion inbox file move',
      },
      {
        id: 'semantic-folder-search',
        title: 'Semantic & Multi-Token Folder Search',
        badge: 'Smart Matching',
        body: 'Find deeply nested folders without remembering exact spelling, punctuation, or intermediate folder names.',
        bullets: [
          'Typing "evie\'s birthday" instantly matches "Evie\'s 11th birthday" by matching tokens across full relative paths, ignoring apostrophes/punctuation, and ranking semantic matches first.',
          'Works both inside the Folders view sidebar filter and inside the global / Search Command Bar (Instant Matching Folders).',
        ],
        keywords: "semantic multi-token folder search evie's birthday fuzzy path matching",
        action: {
          label: 'Open Folders View',
          kind: 'navigate',
          target: 'folders',
        },
      },
      {
        id: 'folder-move-dnd',
        title: 'Move to Folder… & Drag-and-Drop onto Tree Folders',
        body: 'Reorganize photos across your library folders with full catalog + disk atomicity and zero broken edits, tags, or albums.',
        bullets: [
          'Select one or more photos in Folders view and click Move to Folder… to pick any target folder from the searchable picker.',
          'Or simply drag selected photo tiles directly onto any folder in the left tree — an instant 1-click Undo toast lets you revert any accidental move.',
        ],
        keywords: 'move to folder drag and drop tree atomic undo reorganize',
      },
    ],
  },
  {
    id: 'darkroom-denoise',
    number: '05',
    shortTitle: 'Darkroom & Denoise',
    title: 'WebGL2 Linear Darkroom & DeepPRIME-Class RAW AI Denoise',
    subtitle: '120fps GPU-accelerated 32-bit linear editing paired with local pre-demosaic Bayer AI denoising and 16-bit Linear DNG export.',
    icon: Palette,
    keywords: 'webgl2 linear darkroom bradford wb tone curve hsl color grading 3d lut reference look transfer sharpening mask histogram vectorscope click-to-mask spot heal clone virtual copies sync deepprime raw ai denoise bayer onnx anscombe bm3d dng',
    cards: [
      {
        id: 'webgl2-pipeline',
        title: '120fps WebGL2 32-Bit Linear Pipeline & Scopes',
        badge: 'WebGL2 GPU',
        body: 'Adjustments compute in scene-referred 32-bit floating-point linear space at 120fps for filmic highlight rolloff and zero banding.',
        bullets: [
          'Bradford Chromatic Adaptation white balance (Temp/Tint + eyedropper), Exposure, Highlights/Shadows, Whites/Blacks, parametric Tone Curve, 8-channel HSL mixer, and 3-Way Color Grading (Shadows / Midtones / Highlights).',
          'Live RGB Luminance Histogram & Vectorscope alongside toggleable Highlight/Shadow Clipping Zebras (J).',
        ],
        keywords: 'webgl2 120fps 32-bit linear bradford white balance tone curve 8-ch hsl 3-way color grading histogram vectorscope zebras',
      },
      {
        id: 'luts-look-transfer',
        title: '32³ 3D LUTs & Reference Photo Look Transfer',
        body: 'Give shoots an unmistakable editorial signature while keeping skin tones natural and within display gamut.',
        bullets: [
          'Apply 8 built-in skin-protected 32³ OKLab procedural Film Looks or import custom .cube 3D LUTs.',
          'Use Reference Photo Look Transfer to sample the tonal curve and OKLab color harmony of any favorite reference shot and transfer its mood onto your current photo.',
        ],
        keywords: '32x32x32 3d lut cube oklab film looks reference photo look transfer color match',
      },
      {
        id: 'detail-masks-retouch',
        title: 'Alt-Drag Sharpening Mask, Click-to-Mask & Spot Heal / Clone',
        body: 'Keep sharpening on crisp edges, sculpt light selectively, and remove dust or distractions without leaving the Loupe.',
        bullets: [
          'Hold Alt while dragging the Sharpening Masking slider to see a live black-and-white edge mask so skies and skin stay smooth.',
          'Click-to-Mask point selection (powered by local CPU BiRefNet / Depth Anything V2 & guided matte refinement) isolates Subject, Sky, or Background for local Exposure/Color adjustments.',
          'Paint non-destructive Spot Heal & Clone Stamp strokes with adjustable brush radius and feathering.',
        ],
        keywords: 'alt-drag sharpening mask click-to-mask point selection birefnet depth guided matte spot heal clone stamp retouch',
      },
      {
        id: 'virtual-copies-sync',
        title: 'Virtual Copies, History & Copy / Paste / Sync Settings',
        body: 'Experiment freely across multiple looks for the same RAW without duplicating a single megabyte on disk.',
        bullets: [
          'Create Virtual Copies (e.g. crisp monochrome + warm film color) sharing one read-only original.',
          'Step through full edit History with Ctrl+Z / Ctrl+Shift+Z, or Copy / Paste / Sync selected develop categories across any batch of photos.',
        ],
        keywords: 'virtual copies copy paste sync settings history undo redo',
      },
      {
        id: 'raw-ai-denoise',
        title: 'DeepPRIME-Class RAW AI Denoise & 16-Bit Linear DNG Export',
        badge: '0 MiB VRAM / ONNX',
        body: 'Rescue high-ISO wildlife, concert, and night RAW frames with pre-demosaic Bayer neural denoising — 100% locally.',
        bullets: [
          'Supports SHA-256 verified ONNX Bayer & X-Trans models (RawNIND UtNet2, RawForge TreeNet) plus a built-in zero-download Anscombe BM3D fallback.',
          'Dial back grain naturally with the luminance-only 0–100% Amount slider while chroma noise stays cleanly suppressed.',
          'Export denoised linear RGB straight to 16-bit Linear DNG for archival preservation or external editors.',
        ],
        keywords: 'deepprime raw ai denoise bayer onnx rawnind utnet2 rawforge treenet anscombe bm3d luminance amount 0-100 16-bit linear dng',
        action: {
          label: 'Manage Denoise Models',
          kind: 'settings',
          target: 'local-ai',
        },
      },
    ],
  },
  {
    id: 'search-organization',
    number: '06',
    shortTitle: 'Search & Smart Org',
    title: 'Search Operators & Smart Organization',
    subtitle: 'Sub-2ms hybrid AI search across keywords, visual similarity, faces, OCR text, spoken audio, folders, and GPX story trips.',
    icon: Search,
    keywords: 'search operators fts5 bge-small clip ocr whisper person camera lens rating iso year instant matching folders people combobox merge map mercator lasso filmstrip gpx bridge story trips',
    operators: [
      {
        token: 'person:',
        example: 'person:Alex or person:"Jane Doe"',
        description: 'Match photos containing a named person (supports quoted multi-word names)',
        keywords: 'face people name filter',
      },
      {
        token: 'camera:',
        example: 'camera:Fujifilm or camera:"Sony A7 IV"',
        description: 'Filter by EXIF camera make or model',
        keywords: 'camera body exif gear',
      },
      {
        token: 'lens:',
        example: 'lens:35mm or lens:"XF 23mm"',
        description: 'Filter by EXIF lens model or focal length description',
        keywords: 'lens focal length exif',
      },
      {
        token: 'rating:4+',
        example: 'rating:4+ or rating:5',
        description: 'Filter by minimum star rating (1–5 stars)',
        keywords: 'stars favorites top picks rating',
      },
      {
        token: 'iso:',
        example: 'iso:3200',
        description: 'Filter by ISO sensitivity (great for finding high-ISO RAWs to denoise)',
        keywords: 'iso high noise sensitivity',
      },
      {
        token: 'year:',
        example: 'year:2026',
        description: 'Filter by 4-digit capture year (combines freely with text or visual queries)',
        keywords: 'year date time',
      },
    ],
    cards: [
      {
        id: 'hybrid-search-folders',
        title: 'Hybrid 0-VRAM Search & Instant Matching Folders',
        badge: '<2 ms RRF',
        body: 'Press / or Ctrl+K to search via Reciprocal Rank Fusion blending SQLite FTS5 keywords, 384-d bge-small text vectors, 512-d CLIP visual embeddings, RapidOCR image text, and faster-whisper video transcripts.',
        bullets: [
          'Combine structured tokens (e.g. person:Evie rating:4+ year:2026 beach) with natural-language meaning.',
          'Instant Matching Folders appear directly inside the command bar so you can jump straight to a shoot folder without switching views.',
        ],
        keywords: 'fts5 bge-small clip rapidocr whisper hybrid search instant matching folders smart collections',
      },
      {
        id: 'people-combobox-merge',
        title: 'People Smart Combobox & Batch Merge',
        body: 'Organize decades of family and friends with 0-VRAM InsightFace HNSW clustering, EAR blink detection, and Pets Re-ID.',
        bullets: [
          'Assign faces effortlessly using the searchable Smart Combobox (shows existing people with photo counts and creates new names inline).',
          'Select multiple clusters for Batch Merge, confirm/reject suggestions in bulk, set "Not This Person" negative constraints, and undo anytime with Ctrl+Z.',
        ],
        keywords: 'people faces smart combobox batch merge hnsw insightface pets undo',
        action: {
          label: 'Open People & Faces',
          kind: 'navigate',
          target: 'people',
        },
      },
      {
        id: 'map-lasso-filmstrip',
        title: 'Map Mercator Lasso & Synchronized Filmstrip',
        body: 'Explore your library across 5 key-free locally cached map styles (Dark, Streets, Satellite, Terrain, Offline) powered by SQLite R-Tree spatial clustering.',
        bullets: [
          'Draw a Mercator lasso box to filter photos inside any custom region and browse matching shots immediately in the bottom filmstrip.',
          'Save any geographic lasso region as a live Smart Collection.',
        ],
        keywords: 'map mercator lasso filmstrip r-tree leaflet offline geotag',
        action: {
          label: 'Open Photo Map',
          kind: 'navigate',
          target: 'map',
        },
      },
      {
        id: 'gpx-story-trips',
        title: 'Camera-to-Phone GPX Bridge & Multi-Stop Story Trips',
        badge: 'GPS & Travel',
        body: 'Geotag dedicated mirrorless/DSLR shoots automatically and relive journeys as rich multi-stop narratives.',
        bullets: [
          'Import GPX tracks recorded on your phone (or sync from phone timestamps) via the Camera-to-Phone GPX Bridge with configurable clock-offset calibration and batched ExifTool write-back.',
          'Multi-Stop Story Trips automatically cluster away-from-home travel into route maps, daily stops, and highlight chapters.',
        ],
        keywords: 'gpx bridge track gps geotag camera phone time-sync multi-stop story trips route travel',
        action: {
          label: 'Open Trips',
          kind: 'navigate',
          target: 'trips',
        },
      },
    ],
  },
  {
    id: 'print-studio',
    number: '07',
    shortTitle: 'Print & Proofing',
    title: 'Print Studio: Photo Books, Printable Calendars & Share Proofing',
    subtitle: 'Curate coffee-table photo books and 12-month family calendars with AI assistance, millimeter precision, and collaborative guest proofing.',
    icon: Printer,
    keywords: 'print studio photo books printable calendars wall desk ai print curator why this shot runner-up swaps spreads bleed trim dpi holidays liturgical birthdays anniversaries share proofing pick goals guest notes',
    cards: [
      {
        id: 'ai-print-curator',
        title: 'Prompt-Driven Local & Cloud AI Print Curator',
        badge: 'AI Curator',
        body: 'Give the Print Curator a creative brief (for example, "24 cozy spreads of our Kyoto trip focusing on food, lanterns, and candid portraits") using either 100% local scoring or opt-in cloud curation.',
        bullets: [
          'Every selected photo includes a transparent "Why this shot?" rationale explaining composition, sharpness, narrative fit, and color harmony.',
          'Swap any frame in one click using curated Runner-Up alternatives scored for the exact same spread slot.',
        ],
        keywords: 'ai print curator prompt local cloud why this shot rationale runner-up swap curation',
        action: {
          label: 'Open Print Studio',
          kind: 'navigate',
          target: 'books',
        },
      },
      {
        id: 'book-spreads-labs',
        title: 'Physical-Scale Spreads, Bleed Guides & Print Lab Presets',
        body: 'Design spreads at true millimeter geometry with real-time print quality checks before sending to a lab.',
        bullets: [
          'Inspect visible bleed, safe-zone, and trim guides alongside live <240 DPI warnings and per-spread Color Harmony palettes.',
          'Drag and drop photos freely from the bottom filmstrip into 6 physical spread templates, then export 300-DPI PDF or spread JPEGs tuned for Blurb, Saal Digital, WhiteWall, or Artifact Uprising.',
        ],
        keywords: 'photo book physical scale spreads bleed trim guides filmstrip drag drop 300 dpi blurb saal whitewall artifact uprising pdf',
      },
      {
        id: 'printable-calendars',
        title: 'Printable 12-Month Wall & Desk Calendars',
        badge: 'New in v5',
        body: 'Turn a year of highlights into crisp 300-DPI printable Wall or Desk calendars right inside Print Studio.',
        bullets: [
          'Toggle built-in US Federal and Liturgical holidays (Easter, Ash Wednesday, Advent, Christmas, etc.) cleanly on the month grid.',
          'Add family Birthdays & Anniversaries with birth/wedding years — Mirrormere automatically calculates and prints exact ages and milestone years for the target calendar year.',
        ],
        keywords: 'printable calendar 12-month wall desk holidays us federal liturgical birthdays anniversaries auto-age family',
      },
      {
        id: 'share-proofing-loop',
        title: 'Public Share Galleries with Guest Proofing Pick Goals & Notes',
        body: 'Invite family or clients to review a curated share link without accounts or sign-in prompts — then flow their picks straight back into Print Studio.',
        bullets: [
          'Set an optional Guest Proofing Pick Goal (e.g. "Pick 25 favorites for Grandma\'s calendar") and allow per-photo Guest Notes.',
          'Review guest favorites & comments in Shared Links, then click Create Book / Calendar from Guest Picks to start a pre-populated layout immediately.',
        ],
        keywords: 'public share gallery guest proofing pick goal notes favorites create book calendar from guest picks',
        action: {
          label: 'Open Shared Links',
          kind: 'navigate',
          target: 'shared_links',
        },
      },
    ],
  },
  {
    id: 'cli-mcp',
    number: '08',
    shortTitle: 'CLI, Models & MCP',
    title: 'CLI, Local AI Models & MCP Server',
    subtitle: 'Script every workflow from the terminal, verify local ONNX models with SHA-256 checksums, and connect AI coding/desktop assistants safely over local stdio.',
    icon: Terminal,
    keywords: 'cli command line terminal mirrormere open models list install verify import-card denoise backup full restore mcp claude desktop cursor antigravity stdio json-rpc',
    cliCommands: [
      {
        id: 'cli-open',
        command: 'mirrormere open',
        description: 'Start API server + background worker and launch the native desktop app window.',
        keywords: 'launch start desktop app window',
      },
      {
        id: 'cli-models-list',
        command: 'mirrormere models list',
        description: 'List optional local AI models (Denoise, Masks, Pets, Vision), sizes, licenses, and install status.',
        keywords: 'models list onnx catalog status',
      },
      {
        id: 'cli-models-install',
        command: 'mirrormere models install rawnind-utnet2-bayer',
        description: 'Download, SHA-256 verify, and atomically install a local ONNX model (blocked automatically in Offline Mode).',
        keywords: 'models install download sha256 denoise rawnind utnet2',
      },
      {
        id: 'cli-models-verify',
        command: 'mirrormere models verify',
        description: 'Re-hash and verify SHA-256 integrity of every installed local AI model on disk.',
        keywords: 'models verify integrity checksum sha256',
      },
      {
        id: 'cli-import-card',
        command:
          'mirrormere import-card /media/SD/DCIM --library-id 1 --house-style --auto-horizon --ai-denoise',
        description:
          'Import an SD card with pre-copy dedupe, House Style, Auto-Horizon leveling, and ISO-gated RAW AI Denoise (add --dry-run to preview).',
        keywords: 'import-card sd dcim house-style auto-horizon ai-denoise dry-run',
      },
      {
        id: 'cli-denoise',
        command: 'mirrormere denoise 42 --model auto --strength 70',
        description:
          'Run or enqueue local RAW AI Denoise for a catalog asset ID (or pass a standalone image path with --output).',
        keywords: 'denoise raw ai strength model queue',
      },
      {
        id: 'cli-backup-full',
        command: 'mirrormere backup --full',
        description:
          'Create an online SQLite VACUUM INTO + .tar.zst full archive (catalog.db, variants, XMP sidecars, custom LUTs & bootstrap.toml).',
        keywords: 'backup full vacuum zstd tar.zst archive disaster recovery',
      },
      {
        id: 'cli-restore',
        command: 'mirrormere restore /path/to/backup.tar.zst',
        description:
          'Safely restore a .db.zst snapshot or .tar.zst full archive with worker-lock and SQLite integrity checks.',
        keywords: 'restore backup recovery catalog',
      },
      {
        id: 'cli-mcp',
        command: 'mirrormere mcp',
        description:
          'Start the zero-port local stdio JSON-RPC 2.0 MCP server (read-only by default; pass --allow-edits for non-destructive collections/edits/denoise).',
        keywords: 'mcp model context protocol stdio claude desktop cursor antigravity allow-edits',
      },
    ],
    mcpSnippet: MCP_CONFIG_SNIPPET,
    cards: [
      {
        id: 'mcp-assistant-guide',
        title: 'Connect Claude Desktop, Cursor or Antigravity via Local MCP',
        badge: 'Zero TCP Ports',
        body: 'mirrormere mcp communicates strictly over local stdin/stdout JSON-RPC 2.0 with zero listening network sockets. By default only read-only tools are active (catalog_status, search_photos, get_photo_info, get_photo_preview, list_collections, list_models, detect_horizon).',
        bullets: [
          'Pass --allow-edits to opt into non-destructive catalog mutations (create_collection, apply_edit_recipe, apply_preset_batch, queue_ai_denoise).',
          'MCP tools never touch original photo files on disk and return EXIF-stripped WebP previews by default.',
        ],
        keywords: 'mcp claude desktop cursor antigravity json-rpc stdio read-only allow-edits',
        action: {
          label: 'Open Settings → Local AI Models',
          kind: 'settings',
          target: 'local-ai',
        },
      },
    ],
  },
  {
    id: 'remote-privacy',
    number: '09',
    shortTitle: 'Remote & Privacy',
    title: 'Remote Access, Android App & Privacy',
    subtitle: 'Access your catalog anywhere without surrendering your originals — backed by Passkeys, strict CSP, offline Android caching, and a hard Offline guardrail.',
    icon: ShieldCheck,
    keywords: 'remote access loopback passkey totp bearer token oci standby csp vite share galleries android room paging 3 offline cache resumable chunked uploads global offline mode about license',
    cards: [
      {
        id: 'remote-auth-standby',
        title: 'Passkey / TOTP Auth & Read-Only OCI Standby Failover',
        badge: 'Zero Open Ports',
        body: 'Keep your home library private behind Cloudflare Tunnel + Tailscale WireGuard with zero exposed firewall ports.',
        bullets: [
          'Loopback (127.0.0.1) stays local-admin; remote hosts require WebAuthn Passkeys, TOTP MFA, or revocable per-device Bearer tokens.',
          'Optional OCI Standby syncs only an online catalog snapshot and lightweight WebP proxies so browsing, map, and sharing stay online in read-only mode even when your desktop sleeps.',
        ],
        keywords: 'passkey totp bearer token oci standby failover cloudflare tunnel tailscale wireguard',
        action: {
          label: 'Open Settings → Remote & Edge Sync',
          kind: 'settings',
          target: 'remote-edge',
        },
      },
      {
        id: 'strict-csp-shares',
        title: 'Strict CSP Vite-Bundled Public Share Galleries',
        body: 'Every public share gallery (/s/*) and product page (/about) is served with external Vite-built JavaScript and CSS assets under a strict script-src \'self\' Content Security Policy.',
        bullets: [
          'Zero inline scripts, zero inline event handlers, and zero external CDN trackers.',
          'GPS coordinates and camera EXIF metadata are stripped by default on published share media.',
        ],
        keywords: 'strict csp script-src self vite bundle public share gallery security exif strip',
      },
      {
        id: 'android-companion',
        title: 'Native Android Companion (Room + Paging 3 & Chunked Uploads)',
        badge: 'Kotlin + Compose',
        body: 'Take your catalog anywhere with our lightweight signed Kotlin + Jetpack Navigation Compose Android app.',
        bullets: [
          'Room + Paging 3 offline cache keeps your timeline, folders, and favorites browsable even on airplanes or spotty cellular links.',
          'Resumable chunked multi-GB uploads reliably transfer long 4K videos and RAW bursts into Phone Inbox over intermittent connections.',
          'Includes Motion Photos & Media3 ExoPlayer video, debounced tile map, Share Sheet upload, Biometric lock, and strictly opt-in background camera sync.',
        ],
        keywords: 'android companion kotlin jetpack compose room paging 3 offline cache resumable chunked uploads multi-gb motion photos exoplayer',
      },
      {
        id: 'offline-mode-about',
        title: 'Global Offline Mode & About Mirrormere',
        body: 'Need strict air-gapped privacy? Flip Global Offline Mode in Settings (or run mirrormere offline on) to hard-block every outbound cloud AI request and model download.',
        bullets: [
          'Visit Settings → About for your installed Mirrormere version, MIT License details, author contact (mgarland@gmail.com), and open-source acknowledgements.',
        ],
        keywords: 'global offline mode air-gap privacy guardrail settings about version mit license acknowledgements',
        action: {
          label: 'Open Settings → About',
          kind: 'settings',
          target: 'about',
        },
      },
    ],
  },
];

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function matchesText(haystack: string, rawQuery: string): boolean {
  const q = rawQuery.trim();
  if (!q) return true;
  const lowerQuery = q.toLowerCase();
  const lowerText = haystack.toLowerCase();

  // For single-character queries (e.g. "z", "j", "e"), match word boundaries or exact keycaps
  // so typing "z" highlights Z / Zoom / Ctrl+Z rather than every word containing the letter z.
  if (lowerQuery.length === 1) {
    if (/[a-z0-9]/i.test(lowerQuery)) {
      const boundaryRe = new RegExp(`(^|[^a-z0-9])${escapeRegExp(lowerQuery)}`, 'i');
      return boundaryRe.test(lowerText);
    }
    return lowerText.includes(lowerQuery);
  }

  // Multi-word queries match if all non-empty tokens appear in the text
  const tokens = lowerQuery.split(/\s+/).filter(Boolean);
  return tokens.every((tok) => lowerText.includes(tok));
}

function HighlightText({ text, query }: { text: string; query: string }) {
  const trimmed = query.trim();
  if (!trimmed) return <>{text}</>;

  const tokens = Array.from(
    new Set(
      trimmed
        .split(/\s+/)
        .map((t) => t.trim())
        .filter(Boolean),
    ),
  );
  if (tokens.length === 0) return <>{text}</>;

  const pattern =
    trimmed.length === 1 && /[a-z0-9]/i.test(trimmed)
      ? new RegExp(`\\b(${escapeRegExp(trimmed)})`, 'gi')
      : new RegExp(`(${tokens.map(escapeRegExp).join('|')})`, 'gi');

  const parts = text.split(pattern);
  if (parts.length <= 1) return <>{text}</>;

  return (
    <>
      {parts.map((part, idx) => {
        const isHit = tokens.some((tok) => part.toLowerCase() === tok.toLowerCase());
        return isHit ? (
          <mark
            key={`${idx}-${part}`}
            className="bg-[var(--mm-accent)]/25 text-[var(--mm-fg)] rounded-[2px] px-0.5 font-medium"
          >
            {part}
          </mark>
        ) : (
          <React.Fragment key={`${idx}-${part}`}>{part}</React.Fragment>
        );
      })}
    </>
  );
}

interface FilteredSection {
  section: HelpSectionDef;
  cards: GuideCard[];
  shortcutGroups: ShortcutGroup[];
  operators: OperatorRow[];
  cliCommands: CliCommandRow[];
  showMcpSnippet: boolean;
  matchCount: number;
}

function filterSections(query: string): FilteredSection[] {
  const q = query.trim();
  if (!q) {
    return HELP_SECTIONS.map((section) => {
      const cards = section.cards ?? [];
      const shortcutGroups = section.shortcutGroups ?? [];
      const operators = section.operators ?? [];
      const cliCommands = section.cliCommands ?? [];
      const shortcutCount = shortcutGroups.reduce((acc, g) => acc + g.rows.length, 0);
      return {
        section,
        cards,
        shortcutGroups,
        operators,
        cliCommands,
        showMcpSnippet: Boolean(section.mcpSnippet),
        matchCount: cards.length + shortcutCount + operators.length + cliCommands.length,
      };
    });
  }

  const results: FilteredSection[] = [];
  for (const section of HELP_SECTIONS) {
    const sectionHeaderBlob = `${section.title} ${section.subtitle} ${section.shortTitle} ${section.keywords ?? ''}`;
    const sectionMatchedDirectly = matchesText(sectionHeaderBlob, q);

    const matchedCards = (section.cards ?? []).filter((card) => {
      const blob = [
        card.title,
        card.body,
        card.badge ?? '',
        ...(card.bullets ?? []),
        card.keywords ?? '',
      ].join(' ');
      return matchesText(blob, q);
    });

    const matchedShortcutGroups: ShortcutGroup[] = [];
    for (const grp of section.shortcutGroups ?? []) {
      const grpTitleHit = matchesText(grp.title, q);
      const rows = grp.rows.filter((row) => {
        const blob = `${row.keys.join(' ')} ${row.description} ${row.keywords ?? ''}`;
        return grpTitleHit || matchesText(blob, q);
      });
      if (rows.length > 0) {
        matchedShortcutGroups.push({ title: grp.title, rows });
      }
    }

    const matchedOperators = (section.operators ?? []).filter((op) => {
      const blob = `${op.token} ${op.example} ${op.description} ${op.keywords ?? ''}`;
      return matchesText(blob, q);
    });

    const matchedCli = (section.cliCommands ?? []).filter((cmd) => {
      const blob = `${cmd.command} ${cmd.description} ${cmd.keywords ?? ''}`;
      return matchesText(blob, q);
    });

    const mcpMatched = Boolean(
      section.mcpSnippet &&
        matchesText(
          `${section.mcpSnippet} mcp claude desktop cursor antigravity json-rpc stdio`,
          q,
        ),
    );

    const specificMatches =
      matchedCards.length +
      matchedShortcutGroups.reduce((acc, g) => acc + g.rows.length, 0) +
      matchedOperators.length +
      matchedCli.length +
      (mcpMatched ? 1 : 0);

    if (specificMatches > 0) {
      results.push({
        section,
        cards: matchedCards,
        shortcutGroups: matchedShortcutGroups,
        operators: matchedOperators,
        cliCommands: matchedCli,
        showMcpSnippet: mcpMatched,
        matchCount: specificMatches,
      });
    } else if (sectionMatchedDirectly) {
      // Section title/subtitle matched directly — display all entries in that section
      const cards = section.cards ?? [];
      const shortcutGroups = section.shortcutGroups ?? [];
      const operators = section.operators ?? [];
      const cliCommands = section.cliCommands ?? [];
      const shortcutCount = shortcutGroups.reduce((acc, g) => acc + g.rows.length, 0);
      results.push({
        section,
        cards,
        shortcutGroups,
        operators,
        cliCommands,
        showMcpSnippet: Boolean(section.mcpSnippet),
        matchCount: Math.max(1, cards.length + shortcutCount + operators.length + cliCommands.length),
      });
    }
  }

  return results;
}

export function HelpView({
  onClose,
  onNavigateView,
  onOpenSettings,
  onOpenCardImport,
  onOpenShortcuts,
}: HelpViewProps) {
  const [searchQuery, setSearchQuery] = useState('');
  const [activeSectionId, setActiveSectionId] = useState<string>(
    HELP_SECTIONS[0]?.id ?? 'getting-started',
  );
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const sectionRefs = useRef<Record<string, HTMLElement | null>>({});

  const filtered = useMemo(() => filterSections(searchQuery), [searchQuery]);
  const isFiltering = searchQuery.trim().length > 0;
  const totalMatches = useMemo(
    () => filtered.reduce((acc, item) => acc + item.matchCount, 0),
    [filtered],
  );

  const handleJumpToSection = useCallback((sectionId: string) => {
    setActiveSectionId(sectionId);
    const el = sectionRefs.current[sectionId];
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, []);

  const handleCopyText = useCallback(async (id: string, text: string) => {
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
      }
      setCopiedId(id);
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === id ? null : prev));
      }, 1800);
    } catch {
      // Clipboard write may be unavailable in restricted contexts
    }
  }, []);

  const handleCardAction = useCallback(
    (action: NonNullable<GuideCard['action']>) => {
      if (action.kind === 'navigate' && action.target) {
        onNavigateView?.(action.target);
      } else if (action.kind === 'settings') {
        onOpenSettings?.(action.target);
      } else if (action.kind === 'card-import') {
        onOpenCardImport?.();
      } else if (action.kind === 'shortcuts') {
        onOpenShortcuts?.();
      }
    },
    [onNavigateView, onOpenSettings, onOpenCardImport, onOpenShortcuts],
  );

  const canRunAction = useCallback(
    (action: NonNullable<GuideCard['action']>): boolean => {
      if (action.kind === 'navigate') return Boolean(onNavigateView);
      if (action.kind === 'settings') return Boolean(onOpenSettings);
      if (action.kind === 'card-import') return Boolean(onOpenCardImport);
      if (action.kind === 'shortcuts') return Boolean(onOpenShortcuts);
      return false;
    },
    [onNavigateView, onOpenSettings, onOpenCardImport, onOpenShortcuts],
  );

  return (
    <div
      data-testid="help-view"
      className="h-full w-full flex flex-col bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
    >
      {/* Editorial Top Header + Live Search */}
      <header className="shrink-0 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/90 backdrop-blur-sm px-4 sm:px-6 py-4">
        <div className="max-w-6xl mx-auto space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex items-start gap-3 min-w-0">
              <div className="w-9 h-9 rounded-lg bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/35 flex items-center justify-center shrink-0 mt-0.5">
                <BookOpen className="w-4.5 h-4.5 text-[var(--mm-accent)]" />
              </div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="mm-text-xl font-bold tracking-tight text-[var(--mm-fg)]">
                    Help &amp; Reference
                  </h1>
                  <span className="px-2 py-0.5 mm-text-xs font-mono-tabular font-semibold rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]">
                    Mirrormere v5
                  </span>
                </div>
                <p className="mm-text-sm text-[var(--mm-fg-muted)] mt-0.5">
                  Everything you need for local-first culling, WebGL2 darkroom editing, Print Studio,
                  CLI automation, and private remote access.
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {onOpenShortcuts && (
                <button
                  type="button"
                  data-testid="help-open-shortcuts-btn"
                  onClick={onOpenShortcuts}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors cursor-pointer"
                >
                  <Keyboard className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Shortcuts Overlay</span>
                  <kbd className="font-mono-tabular px-1 py-0.25 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] rounded text-[11px]">
                    ?
                  </kbd>
                </button>
              )}
              {onOpenCardImport && (
                <button
                  type="button"
                  data-testid="help-open-card-import-btn"
                  onClick={onOpenCardImport}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors cursor-pointer"
                >
                  <Camera className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Import SD Card</span>
                </button>
              )}
              {onOpenSettings && (
                <button
                  type="button"
                  data-testid="help-open-about-btn"
                  onClick={() => onOpenSettings('about')}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius transition-colors cursor-pointer"
                >
                  <Settings className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Settings → About</span>
                </button>
              )}
              {onClose && (
                <button
                  type="button"
                  data-testid="help-close-btn"
                  onClick={onClose}
                  aria-label="Close Help"
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius transition-colors cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" />
                  <span>Close</span>
                </button>
              )}
            </div>
          </div>

          {/* Instant Live Search Bar */}
          <div className="flex flex-col sm:flex-row sm:items-center gap-2.5">
            <div className="relative flex-1">
              <Search className="w-4 h-4 text-[var(--mm-fg-muted)] absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
              <input
                ref={searchInputRef}
                type="search"
                data-testid="help-search-input"
                aria-label="Search help topics, shortcuts, and CLI commands"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder='Filter help & shortcuts live… try "denoise", "trash", "calendar", "gpx", "z", or "mcp"'
                className="w-full pl-9 pr-20 py-2 mm-text-sm bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)]/80 mm-radius"
              />
              {isFiltering && (
                <button
                  type="button"
                  data-testid="help-search-clear"
                  onClick={() => {
                    setSearchQuery('');
                    searchInputRef.current?.focus();
                  }}
                  aria-label="Clear help search"
                  className="absolute right-2.5 top-1/2 -translate-y-1/2 inline-flex items-center gap-1 px-2 py-0.5 mm-text-xs text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] rounded cursor-pointer"
                >
                  <X className="w-3 h-3" />
                  <span>Clear</span>
                </button>
              )}
            </div>

            <div
              data-testid="help-match-summary"
              className="shrink-0 mm-text-xs font-mono-tabular text-[var(--mm-fg-muted)] px-2.5 py-1.5 border border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/70 mm-radius"
            >
              {isFiltering ? (
                <span>
                  {totalMatches} {totalMatches === 1 ? 'match' : 'matches'} across {filtered.length}{' '}
                  {filtered.length === 1 ? 'section' : 'sections'}
                </span>
              ) : (
                <span>9 sections · {totalMatches} topics &amp; shortcuts</span>
              )}
            </div>
          </div>

          {/* Mobile Responsive Section Jump Pills */}
          <nav
            aria-label="Help sections mobile navigation"
            data-testid="help-mobile-toc"
            className="flex lg:hidden items-center gap-1.5 overflow-x-auto pb-0.5 -mx-1 px-1"
          >
            {filtered.map(({ section, matchCount }) => {
              const isActive = activeSectionId === section.id;
              return (
                <button
                  key={section.id}
                  type="button"
                  onClick={() => handleJumpToSection(section.id)}
                  className={`shrink-0 inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium rounded-full border transition-colors cursor-pointer ${
                    isActive
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                      : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  <span className="font-mono-tabular opacity-75">{section.number}</span>
                  <span>{section.shortTitle}</span>
                  {isFiltering && (
                    <span className="font-mono-tabular text-[11px] opacity-80">({matchCount})</span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      {/* Scrollable Body: Sticky Desktop TOC + Editorial Content */}
      <div className="flex-1 overflow-y-auto px-4 sm:px-6 py-6">
        <div className="max-w-6xl mx-auto flex flex-col lg:flex-row items-start gap-8">
          {/* Desktop Sticky Section Jump TOC */}
          <aside
            aria-label="Help table of contents"
            data-testid="help-desktop-toc"
            className="hidden lg:block w-60 shrink-0 sticky top-0 self-start"
          >
            <div className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/65 p-3 mm-radius space-y-2">
              <div className="flex items-center justify-between px-1.5">
                <span className="mm-text-xs font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Jump to Section
                </span>
                <span className="mm-text-xs font-mono-tabular text-[var(--mm-fg-muted)]">
                  {filtered.length}/9
                </span>
              </div>

              <nav className="space-y-0.5">
                {HELP_SECTIONS.map((sec) => {
                  const matchedEntry = filtered.find((f) => f.section.id === sec.id);
                  const visible = Boolean(matchedEntry);
                  const Icon = sec.icon;
                  const isActive = activeSectionId === sec.id && visible;

                  return (
                    <button
                      key={sec.id}
                      type="button"
                      data-testid={`help-toc-item-${sec.id}`}
                      disabled={!visible}
                      onClick={() => handleJumpToSection(sec.id)}
                      className={`w-full flex items-center justify-between gap-2 px-2 py-1.5 mm-text-xs mm-radius text-left transition-colors ${
                        !visible
                          ? 'opacity-35 cursor-not-allowed text-[var(--mm-fg-muted)]'
                          : isActive
                            ? 'bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-semibold cursor-pointer'
                            : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/70 cursor-pointer'
                      }`}
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        <Icon className="w-3.5 h-3.5 shrink-0" />
                        <span className="truncate">
                          {sec.number}. {sec.shortTitle}
                        </span>
                      </span>
                      {isFiltering && matchedEntry && (
                        <span className="font-mono-tabular px-1.5 py-0.25 rounded bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] text-[11px] shrink-0">
                          {matchedEntry.matchCount}
                        </span>
                      )}
                    </button>
                  );
                })}
              </nav>

              <div className="pt-2 border-t border-[var(--mm-border)]/70 space-y-1.5 px-1">
                <div className="mm-text-xs text-[var(--mm-fg-muted)]">Quick filters</div>
                <div className="flex flex-wrap gap-1">
                  {POPULAR_SEARCHES.map((term) => (
                    <button
                      key={term}
                      type="button"
                      onClick={() => setSearchQuery(term)}
                      className="px-2 py-0.5 mm-text-xs font-mono-tabular rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:border-[var(--mm-accent)] transition-colors cursor-pointer"
                    >
                      {term}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          </aside>

          {/* Main Editorial Guide Column */}
          <main className="flex-1 min-w-0 w-full space-y-8 pb-16">
            {filtered.length === 0 ? (
              <div
                data-testid="help-empty-state"
                className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 p-8 mm-radius text-center space-y-4"
              >
                <div className="w-10 h-10 mx-auto rounded-full bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/35 flex items-center justify-center">
                  <HelpCircle className="w-5 h-5 text-[var(--mm-accent)]" />
                </div>
                <div className="space-y-1">
                  <h2 className="mm-text-md font-semibold text-[var(--mm-fg)]">
                    No help entries match &ldquo;{searchQuery}&rdquo;
                  </h2>
                  <p className="mm-text-sm text-[var(--mm-fg-muted)]">
                    Try searching for a workflow, keyboard shortcut, or CLI command like{' '}
                    <span className="font-mono-tabular text-[var(--mm-fg)]">denoise</span>,{' '}
                    <span className="font-mono-tabular text-[var(--mm-fg)]">trash</span>,{' '}
                    <span className="font-mono-tabular text-[var(--mm-fg)]">calendar</span>,{' '}
                    <span className="font-mono-tabular text-[var(--mm-fg)]">gpx</span>, or{' '}
                    <span className="font-mono-tabular text-[var(--mm-fg)]">mcp</span>.
                  </p>
                </div>
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <button
                    type="button"
                    data-testid="help-empty-clear-btn"
                    onClick={() => setSearchQuery('')}
                    className="px-3.5 py-1.5 mm-text-xs font-semibold bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] mm-radius cursor-pointer"
                  >
                    Clear Search
                  </button>
                  {POPULAR_SEARCHES.map((term) => (
                    <button
                      key={term}
                      type="button"
                      onClick={() => setSearchQuery(term)}
                      className="px-2.5 py-1.5 mm-text-xs font-mono-tabular border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius cursor-pointer"
                    >
                      Try &ldquo;{term}&rdquo;
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              filtered.map(
                ({
                  section,
                  cards,
                  shortcutGroups,
                  operators,
                  cliCommands,
                  showMcpSnippet,
                }) => {
                  const Icon = section.icon;
                  return (
                    <section
                      key={section.id}
                      id={`help-section-${section.id}`}
                      data-testid={`help-section-${section.id}`}
                      ref={(el) => {
                        sectionRefs.current[section.id] = el;
                      }}
                      className="scroll-mt-4 space-y-4"
                    >
                      {/* Section Heading */}
                      <div className="flex flex-wrap items-start justify-between gap-3 pb-2.5 border-b border-[var(--mm-border)]">
                        <div className="flex items-start gap-2.5 min-w-0">
                          <div className="w-7 h-7 rounded-md bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/35 flex items-center justify-center shrink-0 mt-0.5">
                            <Icon className="w-4 h-4 text-[var(--mm-accent)]" />
                          </div>
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="mm-text-xs font-mono-tabular font-semibold text-[var(--mm-accent)]">
                                {section.number}
                              </span>
                              <h2 className="mm-text-lg font-bold tracking-tight text-[var(--mm-fg)]">
                                <HighlightText text={section.title} query={searchQuery} />
                              </h2>
                            </div>
                            <p className="mm-text-sm text-[var(--mm-fg-muted)] mt-0.5">
                              <HighlightText text={section.subtitle} query={searchQuery} />
                            </p>
                          </div>
                        </div>

                        {section.id === 'shortcuts' && onOpenShortcuts && (
                          <button
                            type="button"
                            onClick={onOpenShortcuts}
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius cursor-pointer"
                          >
                            <Keyboard className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                            <span>Open Live Overlay (?)</span>
                          </button>
                        )}
                      </div>

                      {/* Keyboard Shortcut Tables (Section 2) */}
                      {shortcutGroups.length > 0 && (
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                          {shortcutGroups.map((group) => (
                            <div
                              key={group.title}
                              className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 p-4 mm-radius space-y-3"
                            >
                              <h3 className="mm-text-xs font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                                <HighlightText text={group.title} query={searchQuery} />
                              </h3>
                              <table className="w-full border-collapse">
                                <tbody>
                                  {group.rows.map((row) => (
                                    <tr
                                      key={`${group.title}-${row.keys.join('-')}-${row.description}`}
                                      className="border-t border-[var(--mm-border)]/50 first:border-t-0"
                                    >
                                      <td className="py-2 pr-3 align-top whitespace-nowrap w-px">
                                        <span className="inline-flex flex-wrap items-center gap-1">
                                          {row.keys.map((k) => (
                                            <kbd
                                              key={k}
                                              className="font-mono-tabular mm-text-xs px-1.5 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg)] rounded shadow-xs"
                                            >
                                              <HighlightText text={k} query={searchQuery} />
                                            </kbd>
                                          ))}
                                        </span>
                                      </td>
                                      <td className="py-2 mm-text-xs text-[var(--mm-fg)]/90 leading-relaxed">
                                        <HighlightText text={row.description} query={searchQuery} />
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          ))}
                        </div>
                      )}

                      {/* Structured Search Operators Cheat Sheet (Section 6) */}
                      {operators.length > 0 && (
                        <div className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 p-4 mm-radius space-y-3">
                          <div className="flex items-center justify-between gap-2">
                            <h3 className="mm-text-xs font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                              Structured Search Operators
                            </h3>
                            <span className="mm-text-xs text-[var(--mm-fg-muted)]">
                              Type directly in <kbd className="font-mono-tabular px-1 border border-[var(--mm-border)] rounded bg-[var(--mm-bg)]">/</kbd> or{' '}
                              <kbd className="font-mono-tabular px-1 border border-[var(--mm-border)] rounded bg-[var(--mm-bg)]">Ctrl+K</kbd>
                            </span>
                          </div>
                          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5">
                            {operators.map((op) => (
                              <div
                                key={op.token}
                                className="p-3 border border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/80 mm-radius space-y-1"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <code className="font-mono-tabular mm-text-xs font-semibold text-[var(--mm-accent)]">
                                    <HighlightText text={op.token} query={searchQuery} />
                                  </code>
                                  <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] truncate">
                                    <HighlightText text={op.example} query={searchQuery} />
                                  </span>
                                </div>
                                <p className="mm-text-xs text-[var(--mm-fg)]/85 leading-snug">
                                  <HighlightText text={op.description} query={searchQuery} />
                                </p>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                      {/* Editorial Guide Cards */}
                      {cards.length > 0 && (
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                          {cards.map((card) => (
                            <article
                              key={card.id}
                              data-testid={`help-card-${card.id}`}
                              className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 p-4 mm-radius flex flex-col justify-between gap-3"
                            >
                              <div className="space-y-2">
                                <div className="flex items-start justify-between gap-2">
                                  <h3 className="mm-text-base font-semibold text-[var(--mm-fg)] leading-snug">
                                    <HighlightText text={card.title} query={searchQuery} />
                                  </h3>
                                  {card.badge && (
                                    <span className="shrink-0 px-2 py-0.5 text-[11px] font-mono-tabular font-semibold rounded border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]">
                                      <HighlightText text={card.badge} query={searchQuery} />
                                    </span>
                                  )}
                                </div>
                                <p className="mm-text-sm text-[var(--mm-fg)]/88 leading-relaxed">
                                  <HighlightText text={card.body} query={searchQuery} />
                                </p>
                                {card.bullets && card.bullets.length > 0 && (
                                  <ul className="space-y-1.5 pt-1">
                                    {card.bullets.map((bullet) => (
                                      <li
                                        key={bullet}
                                        className="flex items-start gap-2 mm-text-xs text-[var(--mm-fg-muted)] leading-relaxed"
                                      >
                                        <span
                                          aria-hidden="true"
                                          className="mt-1.5 w-1.5 h-1.5 rounded-full bg-[var(--mm-accent)] shrink-0"
                                        />
                                        <span>
                                          <HighlightText text={bullet} query={searchQuery} />
                                        </span>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>

                              {card.action && canRunAction(card.action) && (
                                <div className="pt-2 border-t border-[var(--mm-border)]/60">
                                  <button
                                    type="button"
                                    data-testid={`help-action-${card.id}`}
                                    onClick={() => handleCardAction(card.action!)}
                                    className="inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-accent)] mm-radius transition-colors cursor-pointer"
                                  >
                                    <Sparkles className="w-3 h-3" />
                                    <span>{card.action.label}</span>
                                  </button>
                                </div>
                              )}
                            </article>
                          ))}
                        </div>
                      )}

                      {/* Copyable CLI Cheat Sheet (Section 8) */}
                      {cliCommands.length > 0 && (
                        <div className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 p-4 mm-radius space-y-3">
                          <div className="flex items-center justify-between gap-2">
                            <h3 className="mm-text-xs font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                              Headless CLI Command Cheat Sheet
                            </h3>
                            <span className="mm-text-xs font-mono-tabular text-[var(--mm-fg-muted)]">
                              Prefix with uv run if running from source
                            </span>
                          </div>

                          <div className="space-y-2">
                            {cliCommands.map((cmd) => {
                              const isCopied = copiedId === cmd.id;
                              return (
                                <div
                                  key={cmd.id}
                                  data-testid={`help-cli-${cmd.id}`}
                                  className="p-3 border border-[var(--mm-border)]/75 bg-[var(--mm-bg)] mm-radius flex flex-col sm:flex-row sm:items-center justify-between gap-2.5"
                                >
                                  <div className="min-w-0 space-y-1">
                                    <pre className="m-0 font-mono-tabular mm-text-xs text-[var(--mm-accent)] overflow-x-auto whitespace-pre-wrap break-all">
                                      <code>
                                        <HighlightText text={cmd.command} query={searchQuery} />
                                      </code>
                                    </pre>
                                    <p className="mm-text-xs text-[var(--mm-fg-muted)] leading-snug">
                                      <HighlightText text={cmd.description} query={searchQuery} />
                                    </p>
                                  </div>

                                  <button
                                    type="button"
                                    data-testid={`help-copy-${cmd.id}`}
                                    onClick={() => void handleCopyText(cmd.id, cmd.command)}
                                    aria-label={`Copy command ${cmd.command}`}
                                    className="shrink-0 self-start sm:self-center inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius transition-colors cursor-pointer"
                                  >
                                    {isCopied ? (
                                      <>
                                        <Check className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                                        <span className="text-[var(--mm-success)]">Copied</span>
                                      </>
                                    ) : (
                                      <>
                                        <Copy className="w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
                                        <span>Copy</span>
                                      </>
                                    )}
                                  </button>
                                </div>
                              );
                            })}
                          </div>
                        </div>
                      )}

                      {/* MCP JSON Client Config Snippet */}
                      {showMcpSnippet && section.mcpSnippet && (
                        <div className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 p-4 mm-radius space-y-2.5">
                          <div className="flex items-center justify-between gap-2">
                            <h3 className="mm-text-xs font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                              MCP Client Configuration (Claude Desktop / Cursor / Antigravity)
                            </h3>
                            <button
                              type="button"
                              data-testid="help-copy-mcp-config"
                              onClick={() => void handleCopyText('mcp-config', section.mcpSnippet!)}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius cursor-pointer"
                            >
                              {copiedId === 'mcp-config' ? (
                                <>
                                  <Check className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                                  <span className="text-[var(--mm-success)]">Copied</span>
                                </>
                              ) : (
                                <>
                                  <Copy className="w-3.5 h-3.5 text-[var(--mm-fg-muted)]" />
                                  <span>Copy JSON</span>
                                </>
                              )}
                            </button>
                          </div>
                          <pre className="m-0 p-3 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] font-mono-tabular mm-text-xs text-[var(--mm-fg)] overflow-x-auto leading-relaxed">
                            <code>{section.mcpSnippet}</code>
                          </pre>
                        </div>
                      )}
                    </section>
                  );
                },
              )
            )}
          </main>
        </div>
      </div>
    </div>
  );
}
