import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  BookOpen,
  Calendar as CalendarIcon,
  ChevronDown,
  ChevronUp,
  Cloud,
  Crop,
  Download,
  FileDown,
  Film,
  Grid,
  ImagePlus,
  Palette,
  Plus,
  RotateCcw,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  buildSlotCropJson,
  parseSlotCropJson,
  printProxyUrl,
  type PrintCuratePick,
  type PrintCurateResponse,
} from '../api/printStudio';
import type {
  AssetSummary,
  AssetVariantOut,
  BookExportResult,
  BookVendorProfile,
  CollectionOut,
  PhotoBookDetailOut,
  PhotoBookSlotOut,
  PhotoBookSpreadOut,
  PhotoBookSummaryOut,
  SpreadTemplate,
} from '../api/types';
import type { CloudApprovalLaunch } from '../components/CloudApprovalModal';
import { PrintCuratorModal } from '../components/PrintCuratorModal';
import {
  formatBookVendorProfile,
  formatCloudProvider,
  formatCollectionKind,
  formatSpreadTemplate,
} from '../utils/labels';
import { CalendarBuilderView } from './CalendarBuilderView';

interface PhotoBookViewProps {
  onOpenCloudApproval: (launch: CloudApprovalLaunch) => void;
  cloudProvider?: string | null;
  initialBookId?: number | null;
  onConsumedInitialBook?: () => void;
  initialMode?: 'books' | 'calendars';
  initialCalendarId?: number | null;
  onConsumedInitialCalendar?: () => void;
}

const SIZE_PRESETS = [
  { id: 'landscape', label: '280×216 mm Landscape', width: 280, height: 216 },
  { id: 'portrait', label: '210×297 mm Portrait (A4)', width: 210, height: 297 },
  { id: 'square', label: '250×250 mm Square', width: 250, height: 250 },
] as const;

const SPREAD_TEMPLATES: Array<{ id: SpreadTemplate; label: string; slotCount: number }> = [
  { id: 'cover', label: 'Cover', slotCount: 1 },
  { id: 'title', label: 'Title Page', slotCount: 1 },
  { id: 'chapter_opener', label: 'Chapter Opener', slotCount: 1 },
  { id: '1up_full_bleed', label: '1-Photo Full Bleed', slotCount: 1 },
  { id: '2up_asymmetric', label: '2-Photo Asymmetric', slotCount: 2 },
  { id: '4up_grid', label: '4-Photo Grid', slotCount: 4 },
];

const VENDOR_PROFILES: Array<{ id: BookVendorProfile; label: string }> = [
  { id: 'standard', label: 'Standard PDF' },
  { id: 'blurb', label: 'Blurb — PDF to Book' },
  { id: 'saal_digital', label: 'Saal Digital — sRGB' },
  { id: 'whitewall', label: 'WhiteWall — Gallery Print' },
  { id: 'artifact_uprising', label: 'Artifact Uprising — 300 DPI Pages' },
];

const ASSET_DRAG_MIME = 'application/x-mirrormere-asset-id';

function slotCountForTemplate(template: SpreadTemplate): number {
  return SPREAD_TEMPLATES.find((t) => t.id === template)?.slotCount ?? 1;
}

function formatCurateDraftLabel(cloudProvider?: string | null): string {
  const providerLabel = formatCloudProvider(cloudProvider);
  if (providerLabel === 'Google Gemini') {
    return 'Curate Draft with Gemini';
  }
  return `Curate Draft with ${providerLabel}`;
}

function extractDraggedAssetId(e: React.DragEvent): number | null {
  const raw =
    e.dataTransfer.getData(ASSET_DRAG_MIME) || e.dataTransfer.getData('text/plain');
  if (!raw) return null;
  const parsed = Number(raw.trim());
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

export function PhotoBookView({
  onOpenCloudApproval,
  cloudProvider,
  initialBookId,
  onConsumedInitialBook,
  initialMode = 'books',
  initialCalendarId = null,
  onConsumedInitialCalendar,
}: PhotoBookViewProps) {
  // Top Print Studio mode switch: Photo Books | Photo Calendars
  const [studioMode, setStudioMode] = useState<'books' | 'calendars'>(
    initialCalendarId != null ? 'calendars' : initialMode,
  );

  const [books, setBooks] = useState<PhotoBookSummaryOut[]>([]);
  const [collections, setCollections] = useState<CollectionOut[]>([]);
  const [loading, setLoading] = useState(true);

  // Create Book Modal
  const [createOpen, setCreateOpen] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newSubtitle, setNewSubtitle] = useState('');
  const [sizePresetId, setSizePresetId] = useState<'landscape' | 'portrait' | 'square'>('landscape');
  const [newBleedMm, setNewBleedMm] = useState(3);
  const [newSourceCollectionId, setNewSourceCollectionId] = useState<string>('');
  const [creating, setCreating] = useState(false);

  // Active Book Composer State
  const [activeBook, setActiveBook] = useState<PhotoBookDetailOut | null>(null);
  const [activeSpreadId, setActiveSpreadId] = useState<number | null>(null);
  const [narrativeDraft, setNarrativeDraft] = useState('');
  const [chapterDraft, setChapterDraft] = useState('');
  const [spreadCaptionDraft, setSpreadCaptionDraft] = useState('');
  const [pseudonymizePeople, setPseudonymizePeople] = useState(true);

  // v5 Print Studio Canvas Enhancements
  const [showPrintGuides, setShowPrintGuides] = useState(false);
  const [aiCuratorOpen, setAiCuratorOpen] = useState(false);
  const [proxyFallbackTier, setProxyFallbackTier] = useState<Record<number, 1 | 2>>({});
  const [dragOverSlotIdx, setDragOverSlotIdx] = useState<number | null>(null);

  // Per-slot Focal-Point Pan & Zoom framing state
  const [framingSlotIndex, setFramingSlotIndex] = useState<number | null>(null);
  const [slotCropX, setSlotCropX] = useState(0.5);
  const [slotCropY, setSlotCropY] = useState(0.5);
  const [slotZoom, setSlotZoom] = useState(1);

  // Bottom Photo Filmstrip Tray (lazy-loaded on expand so existing slot-picker tests stay untouched)
  const [filmstripOpen, setFilmstripOpen] = useState(false);
  const [filmstripAssets, setFilmstripAssets] = useState<AssetSummary[]>([]);
  const [filmstripNextCursor, setFilmstripNextCursor] = useState<string | null>(null);
  const [filmstripQuery, setFilmstripQuery] = useState('');
  const [filmstripUnusedOnly, setFilmstripUnusedOnly] = useState(false);
  const [loadingFilmstrip, setLoadingFilmstrip] = useState(false);
  const filmstripReqRef = useRef(0);

  // Inline Delete Confirmation State
  const [confirmingDeleteBookId, setConfirmingDeleteBookId] = useState<number | null>(null);
  const [confirmingDeleteSpreadId, setConfirmingDeleteSpreadId] = useState<number | null>(null);

  // Searchable Slot Picker Drawer State
  const [pickingSlotIndex, setPickingSlotIndex] = useState<number | null>(null);
  const [pickerAssets, setPickerAssets] = useState<AssetSummary[]>([]);
  const [pickerNextCursor, setPickerNextCursor] = useState<string | null>(null);
  const [pickerTotalCount, setPickerTotalCount] = useState<number>(0);
  const [pickerQuery, setPickerQuery] = useState('');
  const [pickerMinRating, setPickerMinRating] = useState<number>(0);
  const [pickerCollectionId, setPickerCollectionId] = useState<string>('');
  const [pickerVariants, setPickerVariants] = useState<Record<number, AssetVariantOut[]>>({});
  const [loadingPicker, setLoadingPicker] = useState(false);
  const [loadingMorePicker, setLoadingMorePicker] = useState(false);
  const pickerRequestSeqRef = useRef(0);

  // Export Result & Print Lab Preset
  const [vendorProfile, setVendorProfile] = useState<BookVendorProfile>('standard');
  const [exporting, setExporting] = useState(false);
  const [exportResult, setExportResult] = useState<BookExportResult | null>(null);
  const [busy, setBusy] = useState(false);

  const loadBooks = async () => {
    setLoading(true);
    try {
      const [booksRes, colsRes] = await Promise.all([
        apiClient.getBooks(),
        apiClient.getCollections().catch(() => ({ items: [] })),
      ]);
      setBooks(booksRes.items ?? []);
      setCollections(colsRes.items ?? []);
    } catch {
      setBooks([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadBooks();
  }, []);

  const syncActiveBook = useCallback((detail: PhotoBookDetailOut) => {
    setActiveBook(detail);
    setNarrativeDraft(detail.narrative_arc_summary ?? '');
    setBooks((prev) => {
      const exists = prev.some((b) => b.id === detail.id);
      if (!exists) return [detail, ...prev];
      return prev.map((b) => (b.id === detail.id ? detail : b));
    });
    setActiveSpreadId((prevSpreadId) => {
      if (detail.spreads.length > 0) {
        const keep = detail.spreads.find((s) => s.id === prevSpreadId) ?? detail.spreads[0]!;
        setChapterDraft(keep.chapter_title ?? '');
        setSpreadCaptionDraft(keep.caption ?? '');
        return keep.id;
      }
      setChapterDraft('');
      setSpreadCaptionDraft('');
      return null;
    });
  }, []);

  const openBook = useCallback(
    async (bookId: number) => {
      setBusy(true);
      setExportResult(null);
      setConfirmingDeleteSpreadId(null);
      setPickingSlotIndex(null);
      setFramingSlotIndex(null);
      try {
        const detail = await apiClient.getBook(bookId);
        syncActiveBook(detail);
      } finally {
        setBusy(false);
      }
    },
    [syncActiveBook],
  );

  // Deep-link support (e.g., AskDrawer "Open in Photo Books")
  useEffect(() => {
    if (initialBookId == null) return;
    setStudioMode('books');
    void openBook(initialBookId);
    onConsumedInitialBook?.();
  }, [initialBookId, openBook, onConsumedInitialBook]);

  useEffect(() => {
    if (initialCalendarId != null) {
      setStudioMode('calendars');
    }
  }, [initialCalendarId]);

  const handleCreateBook = async (e: React.FormEvent) => {
    e.preventDefault();
    const title = newTitle.trim();
    if (!title) return;
    const preset = SIZE_PRESETS.find((p) => p.id === sizePresetId) ?? SIZE_PRESETS[0];
    setCreating(true);
    try {
      const created = await apiClient.createBook({
        title,
        subtitle: newSubtitle.trim() || undefined,
        page_width_mm: preset.width,
        page_height_mm: preset.height,
        bleed_mm: newBleedMm,
        min_print_dpi: 240,
        source_collection_id: newSourceCollectionId ? Number(newSourceCollectionId) : null,
      });
      setCreateOpen(false);
      setNewTitle('');
      setNewSubtitle('');
      setNewSourceCollectionId('');
      syncActiveBook(created);
    } finally {
      setCreating(false);
    }
  };

  const handleDeleteBook = async (bookId: number) => {
    await apiClient.deleteBook(bookId);
    setConfirmingDeleteBookId(null);
    setBooks((prev) => prev.filter((b) => b.id !== bookId));
    if (activeBook?.id === bookId) {
      setActiveBook(null);
    }
  };

  const activeSpread: PhotoBookSpreadOut | null =
    activeBook?.spreads.find((s) => s.id === activeSpreadId) ?? activeBook?.spreads[0] ?? null;

  const selectSpread = (spread: PhotoBookSpreadOut) => {
    setActiveSpreadId(spread.id);
    setChapterDraft(spread.chapter_title ?? '');
    setSpreadCaptionDraft(spread.caption ?? '');
    setPickingSlotIndex(null);
    setFramingSlotIndex(null);
    setConfirmingDeleteSpreadId(null);
  };

  const handleAddSpread = async (template: SpreadTemplate = '2up_asymmetric') => {
    if (!activeBook) return;
    setBusy(true);
    try {
      const updated = await apiClient.addBookSpread(activeBook.id, { template });
      syncActiveBook(updated);
      const added = updated.spreads[updated.spreads.length - 1];
      if (added) selectSpread(added);
    } finally {
      setBusy(false);
    }
  };

  const handleDeleteSpread = async (spreadId: number) => {
    if (!activeBook) return;
    setBusy(true);
    setConfirmingDeleteSpreadId(null);
    try {
      const updated = await apiClient.deleteBookSpread(activeBook.id, spreadId);
      syncActiveBook(updated);
    } finally {
      setBusy(false);
    }
  };

  const handleMoveSpread = async (index: number, delta: -1 | 1) => {
    if (!activeBook) return;
    const target = index + delta;
    if (target < 0 || target >= activeBook.spreads.length) return;
    const ids = activeBook.spreads.map((s) => s.id);
    const [moved] = ids.splice(index, 1);
    if (moved === undefined) return;
    ids.splice(target, 0, moved);
    setBusy(true);
    try {
      const updated = await apiClient.reorderBookSpreads(activeBook.id, ids);
      syncActiveBook(updated);
    } finally {
      setBusy(false);
    }
  };

  const handleUpdateSpreadMeta = async (patch: {
    template?: SpreadTemplate;
    chapter_title?: string | null;
    caption?: string | null;
  }) => {
    if (!activeBook || !activeSpread) return;
    setBusy(true);
    try {
      const updated = await apiClient.updateBookSpread(activeBook.id, activeSpread.id, patch);
      syncActiveBook(updated);
    } finally {
      setBusy(false);
    }
  };

  const fetchPickerAssets = useCallback(
    async (opts: {
      q: string;
      minRating: number;
      collectionId: string;
      cursor?: string | null;
      append?: boolean;
    }) => {
      const reqId = ++pickerRequestSeqRef.current;
      if (opts.append) {
        setLoadingMorePicker(true);
      } else {
        setLoadingPicker(true);
      }
      try {
        const res = opts.collectionId
          ? await apiClient.getCollectionAssets(Number(opts.collectionId), {
              limit: 60,
              cursor: opts.cursor ?? undefined,
            })
          : await apiClient.getAssets({
              limit: 60,
              cursor: opts.cursor ?? undefined,
              q: opts.q.trim() || undefined,
              min_rating: opts.minRating > 0 ? opts.minRating : undefined,
            });
        if (pickerRequestSeqRef.current !== reqId) return;
        const incoming = res.items ?? [];
        setPickerAssets((prev) => {
          if (!opts.append) return incoming;
          const seen = new Set(prev.map((a) => a.id));
          return [...prev, ...incoming.filter((a) => !seen.has(a.id))];
        });
        setPickerNextCursor(res.next_cursor ?? null);
        setPickerTotalCount(res.total_count ?? incoming.length);
      } catch {
        if (pickerRequestSeqRef.current !== reqId) return;
        if (!opts.append) {
          setPickerAssets([]);
          setPickerNextCursor(null);
          setPickerTotalCount(0);
        }
      } finally {
        if (pickerRequestSeqRef.current === reqId) {
          setLoadingPicker(false);
          setLoadingMorePicker(false);
        }
      }
    },
    [],
  );

  // Lazy-loaded Filmstrip Tray fetch
  const fetchFilmstripAssets = useCallback(
    async (opts: { q: string; cursor?: string | null; append?: boolean }) => {
      const reqId = ++filmstripReqRef.current;
      setLoadingFilmstrip(true);
      try {
        const res =
          activeBook?.source_collection_id && !opts.q.trim()
            ? await apiClient.getCollectionAssets(activeBook.source_collection_id, {
                limit: 60,
                cursor: opts.cursor ?? undefined,
              })
            : await apiClient.getAssets({
                limit: 60,
                cursor: opts.cursor ?? undefined,
                q: opts.q.trim() || undefined,
              });
        if (filmstripReqRef.current !== reqId) return;
        const incoming = res.items ?? [];
        setFilmstripAssets((prev) => {
          if (!opts.append) return incoming;
          const seen = new Set(prev.map((a) => a.id));
          return [...prev, ...incoming.filter((a) => !seen.has(a.id))];
        });
        setFilmstripNextCursor(res.next_cursor ?? null);
      } catch {
        if (filmstripReqRef.current === reqId && !opts.append) {
          setFilmstripAssets([]);
        }
      } finally {
        if (filmstripReqRef.current === reqId) {
          setLoadingFilmstrip(false);
        }
      }
    },
    [activeBook?.source_collection_id],
  );

  useEffect(() => {
    if (!filmstripOpen || !activeBook) return;
    const timer = setTimeout(
      () => {
        void fetchFilmstripAssets({ q: filmstripQuery, cursor: null, append: false });
      },
      filmstripQuery.trim() ? 180 : 0,
    );
    return () => clearTimeout(timer);
  }, [filmstripOpen, activeBook?.id, filmstripQuery, fetchFilmstripAssets]);

  const usedAssetIdsInBook = useMemo(() => {
    const used = new Set<number>();
    if (!activeBook) return used;
    for (const sp of activeBook.spreads) {
      for (const sl of sp.slots) {
        if (sl.asset_id != null) used.add(sl.asset_id);
      }
    }
    return used;
  }, [activeBook]);

  const visibleFilmstripAssets = useMemo(() => {
    if (!filmstripUnusedOnly) return filmstripAssets;
    return filmstripAssets.filter((a) => !usedAssetIdsInBook.has(a.id));
  }, [filmstripAssets, filmstripUnusedOnly, usedAssetIdsInBook]);

  const openSlotPicker = (slotIndex: number) => {
    const initialColId = activeBook?.source_collection_id
      ? String(activeBook.source_collection_id)
      : '';
    setPickingSlotIndex(slotIndex);
    setPickerQuery('');
    setPickerMinRating(0);
    setPickerCollectionId(initialColId);
    setPickerAssets([]);
    setPickerNextCursor(null);
    setPickerTotalCount(0);
  };

  // Fetch slot picker photos when drawer opens or filters change
  useEffect(() => {
    if (pickingSlotIndex === null) return;
    const timer = setTimeout(
      () => {
        void fetchPickerAssets({
          q: pickerQuery,
          minRating: pickerMinRating,
          collectionId: pickerCollectionId,
          cursor: null,
          append: false,
        });
      },
      pickerQuery.trim() ? 180 : 0,
    );
    return () => clearTimeout(timer);
  }, [pickingSlotIndex, pickerQuery, pickerMinRating, pickerCollectionId, fetchPickerAssets]);

  const loadVariantsForPickerAsset = async (assetId: number) => {
    if (pickerVariants[assetId]) return;
    try {
      const edits = await apiClient.getAssetEdits(assetId);
      setPickerVariants((prev) => ({ ...prev, [assetId]: edits.variants ?? [] }));
    } catch {
      setPickerVariants((prev) => ({ ...prev, [assetId]: [] }));
    }
  };

  const handleAssignSlot = async (
    slotIndex: number,
    assetId: number | null,
    variantId?: number | null,
    caption?: string | null,
    cropJson?: Record<string, unknown> | null,
  ) => {
    if (!activeBook || !activeSpread) return;
    setBusy(true);
    try {
      const updated = await apiClient.assignBookSlot(activeBook.id, activeSpread.id, {
        slot_index: slotIndex,
        asset_id: assetId,
        variant_id: variantId ?? null,
        caption: caption ?? undefined,
        crop_json: cropJson !== undefined ? cropJson : undefined,
      });
      syncActiveBook(updated);
      setPickingSlotIndex(null);
      if (assetId === null && framingSlotIndex === slotIndex) {
        setFramingSlotIndex(null);
      }
    } finally {
      setBusy(false);
    }
  };

  const openSlotFraming = (slot: PhotoBookSlotOut) => {
    const parsed = parseSlotCropJson(slot.crop_json);
    setFramingSlotIndex(slot.slot_index);
    setSlotCropX(parsed.crop_x);
    setSlotCropY(parsed.crop_y);
    setSlotZoom(parsed.zoom);
  };

  const handleSaveSlotFraming = async (
    slot: PhotoBookSlotOut,
    cx = slotCropX,
    cy = slotCropY,
    z = slotZoom,
  ) => {
    if (!activeBook || !activeSpread || slot.asset_id == null) return;
    const cropJson = buildSlotCropJson(cx, cy, z);
    await handleAssignSlot(slot.slot_index, slot.asset_id, slot.variant_id, slot.caption, cropJson);
  };

  const handleExportPdf = async () => {
    if (!activeBook) return;
    setExporting(true);
    try {
      const payload =
        vendorProfile === 'standard'
          ? { format: 'pdf' as const }
          : { format: 'pdf' as const, vendor_profile: vendorProfile };
      const res = await apiClient.exportBook(activeBook.id, payload);
      setExportResult(res);
    } finally {
      setExporting(false);
    }
  };

  const handleCurateWithCloud = async () => {
    if (!activeBook) return;
    let candidateAssets: AssetSummary[] = [];
    try {
      const res = activeBook.source_collection_id
        ? await apiClient.getCollectionAssets(activeBook.source_collection_id, { limit: 60 })
        : await apiClient.getAssets({ limit: 40 });
      candidateAssets = res.items ?? [];
    } catch {
      candidateAssets = [];
    }
    onOpenCloudApproval({
      operationType: 'cloud_book_curate',
      bookId: activeBook.id,
      assets: candidateAssets,
      pseudonymizePeople,
    });
  };

  const handleAiCuratorApplied = async (
    _response: PrintCurateResponse,
    effectivePicks: PrintCuratePick[],
  ) => {
    if (!activeBook) return;
    let latest = await apiClient.getBook(activeBook.id);

    // Track sequential slot index per spread_index in case slot_key omits explicit slot number
    const spreadSlotCursor = new Map<number, number>();

    // Honor any runner-up swaps made by the user during preview review
    for (const pick of effectivePicks) {
      const spreadIdx =
        pick.spread_index != null ? pick.spread_index : pick.slot_key === 'cover' ? 0 : null;
      if (spreadIdx == null) continue;
      const matchingSpread = latest.spreads.find((s) => s.spread_index === spreadIdx);
      if (!matchingSpread) continue;

      const slotMatch = /slot[_-]?(\d+)/i.exec(pick.slot_key);
      const nextCursor = spreadSlotCursor.get(spreadIdx) ?? 0;
      const slotIndex = slotMatch ? Number(slotMatch[1]) : nextCursor;
      spreadSlotCursor.set(spreadIdx, Math.max(nextCursor, slotIndex) + 1);

      const existingSlot = matchingSpread.slots.find((sl) => sl.slot_index === slotIndex);
      if (!existingSlot || existingSlot.asset_id !== pick.asset_id) {
        latest = await apiClient.assignBookSlot(activeBook.id, matchingSpread.id, {
          slot_index: slotIndex,
          asset_id: pick.asset_id,
          caption: pick.caption ?? existingSlot?.caption ?? undefined,
        });
      }
    }
    syncActiveBook(latest);
  };

  const renderModeSwitcher = () => (
    <div
      role="tablist"
      aria-label="Print Studio mode"
      data-testid="print-studio-mode-switch"
      className="inline-flex items-center p-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius text-xs"
    >
      <button
        type="button"
        role="tab"
        aria-selected={studioMode === 'books'}
        data-testid="print-studio-mode-books"
        onClick={() => setStudioMode('books')}
        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm transition-colors ${
          studioMode === 'books'
            ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
            : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
        }`}
      >
        <BookOpen className="w-3.5 h-3.5" />
        <span>Photo Books</span>
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={studioMode === 'calendars'}
        data-testid="print-studio-mode-calendars"
        onClick={() => setStudioMode('calendars')}
        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-sm transition-colors ${
          studioMode === 'calendars'
            ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
            : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
        }`}
      >
        <CalendarIcon className="w-3.5 h-3.5" />
        <span>Photo Calendars</span>
      </button>
    </div>
  );

  // ============================================================================
  // PRINTABLE PHOTO CALENDARS MODE
  // ============================================================================
  if (studioMode === 'calendars') {
    return (
      <div
        className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
        data-testid="print-studio-calendars-mode"
      >
        <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <span className="text-sm font-semibold">Print Studio</span>
            {renderModeSwitcher()}
          </div>
        </header>
        <div className="flex-1 min-h-0 flex">
          <CalendarBuilderView
            collections={collections}
            cloudProvider={cloudProvider}
            initialCalendarId={initialCalendarId}
            onConsumedInitialCalendar={onConsumedInitialCalendar}
          />
        </div>
      </div>
    );
  }

  // ============================================================================
  // SPREAD COMPOSER VIEW
  // ============================================================================
  if (activeBook) {
    const slotCount = activeSpread ? slotCountForTemplate(activeSpread.template) : 0;
    const slotMap = new Map<number, PhotoBookSlotOut>();
    for (const sl of activeSpread?.slots ?? []) {
      slotMap.set(sl.slot_index, sl);
    }

    const hasPlacedPhotos = Boolean(activeSpread?.slots.some((s) => s.asset_id != null));
    const showColorPalette = Boolean(
      activeSpread && hasPlacedPhotos && activeSpread.dominant_palette.length > 0,
    );

    const framingSlot =
      framingSlotIndex !== null ? (slotMap.get(framingSlotIndex) ?? null) : null;

    // True physical aspect ratio from page_width_mm × page_height_mm
    const pageWidthMm = Math.max(50, activeBook.page_width_mm || 280);
    const pageHeightMm = Math.max(50, activeBook.page_height_mm || 216);
    const bleedPctX = Math.min(12, Math.max(1.5, ((activeBook.bleed_mm || 3) / pageWidthMm) * 100));
    const bleedPctY = Math.min(
      12,
      Math.max(1.5, ((activeBook.bleed_mm || 3) / pageHeightMm) * 100),
    );
    const isSingleCoverPage =
      activeSpread?.template === 'cover' || activeSpread?.template === 'title';

    // When filtering inside a specific collection, also apply client-side search/rating filtering
    const visiblePickerAssets = pickerCollectionId
      ? pickerAssets.filter((a) => {
          if (pickerMinRating > 0 && (a.rating ?? 0) < pickerMinRating) return false;
          if (pickerQuery.trim()) {
            const needle = pickerQuery.trim().toLowerCase();
            const haystack = `${a.filename} ${a.location_short ?? ''} ${a.scene_summary ?? ''}`.toLowerCase();
            if (!haystack.includes(needle)) return false;
          }
          return true;
        })
      : pickerAssets;

    return (
      <div
        className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
        data-testid="photo-book-composer"
      >
        {/* Top Composer Bar */}
        <header className="shrink-0 min-h-11 py-1.5 px-3 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/80 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => {
                setActiveBook(null);
                setExportResult(null);
                setConfirmingDeleteSpreadId(null);
                setPickingSlotIndex(null);
                setFramingSlotIndex(null);
              }}
              className="inline-flex items-center gap-1 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Books</span>
            </button>
            <h1 className="text-sm font-semibold truncate">{activeBook.title}</h1>
            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
              {activeBook.page_width_mm}×{activeBook.page_height_mm}mm · {activeBook.bleed_mm}mm bleed
            </span>
            {activeBook.dpi_warning_count > 0 && (
              <span
                data-testid="book-dpi-warning-badge"
                className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-mono-tabular rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)] shrink-0"
              >
                <AlertTriangle className="w-3 h-3" />
                {activeBook.dpi_warning_count} &lt;{activeBook.min_print_dpi} DPI
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 shrink-0 flex-wrap">
            <button
              type="button"
              data-testid="book-ai-curator-btn"
              onClick={() => setAiCuratorOpen(true)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border border-[var(--mm-accent)]/70 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 font-medium mm-radius"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>AI Curate Book (Local / Cloud)</span>
            </button>

            <label
              title="Replaces people's real names with Person_A, Person_B before sending to Cloud AI"
              className="hidden xl:inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer"
            >
              <input
                type="checkbox"
                checked={pseudonymizePeople}
                onChange={(e) => setPseudonymizePeople(e.target.checked)}
                className="accent-[var(--mm-accent)]"
              />
              <span>Hide real names</span>
            </label>

            <button
              type="button"
              data-testid="book-curate-cloud-btn"
              onClick={() => void handleCurateWithCloud()}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius"
            >
              <Cloud className="w-3.5 h-3.5" />
              <span>{formatCurateDraftLabel(cloudProvider)}</span>
            </button>

            <select
              aria-label="Print Lab Preset"
              data-testid="book-vendor-profile-select"
              value={vendorProfile}
              onChange={(e) => setVendorProfile(e.target.value as BookVendorProfile)}
              title="Choose a Print Lab Preset"
              className="h-7 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] mm-radius max-w-[205px]"
            >
              {VENDOR_PROFILES.map((vp) => (
                <option key={vp.id} value={vp.id}>
                  {vp.label}
                </option>
              ))}
            </select>

            <button
              type="button"
              disabled={exporting}
              onClick={() => void handleExportPdf()}
              className="inline-flex items-center gap-1.5 px-3 py-1 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
            >
              <FileDown className="w-3.5 h-3.5" />
              <span>{exporting ? 'Exporting…' : 'Export Print-Ready PDF'}</span>
            </button>
          </div>
        </header>

        {/* Export Result Banner */}
        {exportResult && (
          <div
            data-testid="book-export-result"
            className="shrink-0 px-4 py-2 border-b border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-xs text-[var(--mm-success)] space-y-1.5"
          >
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2 min-w-0">
                <span className="font-mono-tabular truncate">
                  Exported {exportResult.page_count} page(s) (
                  {(exportResult.byte_size / 1024).toFixed(1)} KB) → {exportResult.output_path}
                </span>
                {exportResult.vendor_profile && (
                  <span
                    data-testid="book-export-vendor-badge"
                    className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-success)]/50 bg-[var(--mm-bg)]/70 text-[var(--mm-success)] shrink-0"
                  >
                    {formatBookVendorProfile(exportResult.vendor_profile)}
                  </span>
                )}
              </div>
              <a
                href={`/api/books/${encodeURIComponent(String(exportResult.book_id))}/exports/${encodeURIComponent(exportResult.download_filename)}`}
                download={exportResult.download_filename}
                className="inline-flex items-center gap-1 px-2.5 py-1 bg-[var(--mm-success)] text-[#11121a] font-medium mm-radius shrink-0"
              >
                <Download className="w-3.5 h-3.5" />
                <span>Download PDF</span>
              </a>
            </div>
            {exportResult.preflight_notes && exportResult.preflight_notes.length > 0 && (
              <ul
                data-testid="book-preflight-notes"
                className="text-[11px] text-[var(--mm-fg)]/90 space-y-0.5 pl-4 list-disc border-t border-[var(--mm-success)]/25 pt-1.5"
              >
                {exportResult.preflight_notes.map((note, idx) => (
                  <li key={`${idx}-${note}`}>{note}</li>
                ))}
              </ul>
            )}
          </div>
        )}

        {/* Composer Body: Left Spread Rail + Center Visual Canvas & Bottom Filmstrip */}
        <div className="flex-1 flex min-h-0 overflow-hidden">
          {/* Left Sidebar: Narrative Arc + Spread List */}
          <aside className="w-64 shrink-0 border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 flex flex-col min-h-0">
            {/* Narrative Arc Box */}
            <div className="p-3 border-b border-[var(--mm-border)] space-y-1.5 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Narrative Arc
                </span>
                <button
                  type="button"
                  disabled={busy}
                  onClick={async () => {
                    const updated = await apiClient.updateBook(activeBook.id, {
                      narrative_arc_summary: narrativeDraft,
                    });
                    syncActiveBook(updated);
                  }}
                  className="text-[10px] text-[var(--mm-accent)] hover:underline"
                >
                  Save
                </button>
              </div>
              <textarea
                rows={3}
                value={narrativeDraft}
                onChange={(e) => setNarrativeDraft(e.target.value)}
                placeholder="Outline chapters, mood, and story arc…"
                className="w-full p-2 text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius resize-none"
              />
            </div>

            {/* Spreads Header */}
            <div className="px-3 py-2 border-b border-[var(--mm-border)] flex items-center justify-between">
              <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Spreads ({activeBook.spreads.length})
              </span>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleAddSpread('2up_asymmetric')}
                className="inline-flex items-center gap-1 px-2 py-0.5 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
              >
                <Plus className="w-3 h-3" />
                <span>Add Spread</span>
              </button>
            </div>

            {/* Spread List */}
            <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
              {activeBook.spreads.map((spread, idx) => {
                const selected = spread.id === activeSpread?.id;
                const isConfirmingSpread = confirmingDeleteSpreadId === spread.id;
                return (
                  <div
                    key={spread.id}
                    data-testid={`spread-item-${spread.id}`}
                    onClick={() => selectSpread(spread)}
                    className={`p-2 border mm-radius cursor-pointer text-xs space-y-1 transition-colors ${
                      selected
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                        : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-1">
                      <span className="font-mono-tabular text-[11px] font-semibold truncate">
                        #{idx + 1} · {spread.chapter_title || formatSpreadTemplate(spread.template)}
                      </span>
                      {spread.has_dpi_warning && (
                        <AlertTriangle
                          className="w-3.5 h-3.5 text-[var(--mm-warning)] shrink-0"
                          aria-label="Low DPI warning"
                        />
                      )}
                    </div>
                    <div className="flex items-center justify-between text-[10px] text-[var(--mm-fg-muted)]">
                      <span>{formatSpreadTemplate(spread.template)}</span>
                      <div className="flex items-center gap-0.5">
                        <button
                          type="button"
                          disabled={idx === 0 || busy}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleMoveSpread(idx, -1);
                          }}
                          aria-label={`Move spread ${idx + 1} up`}
                          className="p-0.5 hover:text-[var(--mm-fg)] disabled:opacity-30"
                        >
                          <ArrowUp className="w-3 h-3" />
                        </button>
                        <button
                          type="button"
                          disabled={idx === activeBook.spreads.length - 1 || busy}
                          onClick={(e) => {
                            e.stopPropagation();
                            void handleMoveSpread(idx, 1);
                          }}
                          aria-label={`Move spread ${idx + 1} down`}
                          className="p-0.5 hover:text-[var(--mm-fg)] disabled:opacity-30"
                        >
                          <ArrowDown className="w-3 h-3" />
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={(e) => {
                            e.stopPropagation();
                            setConfirmingDeleteSpreadId(spread.id);
                          }}
                          aria-label={`Delete spread ${idx + 1}`}
                          className="p-0.5 hover:text-[var(--mm-danger)] disabled:opacity-30"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </div>
                    </div>

                    {isConfirmingSpread && (
                      <div
                        data-testid={`spread-delete-confirm-${spread.id}`}
                        onClick={(e) => e.stopPropagation()}
                        className="pt-1.5 mt-1 border-t border-[var(--mm-danger)]/35 flex items-center justify-end gap-1.5"
                      >
                        <button
                          type="button"
                          data-testid={`spread-cancel-delete-${spread.id}`}
                          onClick={() => setConfirmingDeleteSpreadId(null)}
                          className="px-2 py-0.5 text-[10px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                        >
                          Cancel
                        </button>
                        <button
                          type="button"
                          data-testid={`spread-confirm-delete-${spread.id}`}
                          disabled={busy}
                          onClick={() => void handleDeleteSpread(spread.id)}
                          className="px-2 py-0.5 text-[10px] font-medium bg-[var(--mm-danger)] text-[#11121a] hover:opacity-90 mm-radius disabled:opacity-50"
                        >
                          Confirm Delete
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </aside>

          {/* Center Column: Scrollable Visual Canvas + Docked Bottom Photo Filmstrip Tray */}
          <div className="flex-1 flex flex-col min-w-0 min-h-0 overflow-hidden">
            {/* Main Visual Spread Canvas */}
            <div className="flex-1 overflow-y-auto p-5 flex flex-col gap-4">
              {activeSpread ? (
                <>
                  {/* Spread Controls Bar */}
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <select
                      aria-label="Spread template"
                      value={activeSpread.template}
                      onChange={(e) =>
                        void handleUpdateSpreadMeta({
                          template: e.target.value as SpreadTemplate,
                        })
                      }
                      className="h-8 px-2.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                    >
                      {SPREAD_TEMPLATES.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.label}
                        </option>
                      ))}
                    </select>

                    <input
                      type="text"
                      value={chapterDraft}
                      onChange={(e) => setChapterDraft(e.target.value)}
                      onBlur={() =>
                        void handleUpdateSpreadMeta({ chapter_title: chapterDraft.trim() || null })
                      }
                      placeholder="Chapter title…"
                      aria-label="Chapter title"
                      className="h-8 px-2.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius w-48"
                    />

                    <input
                      type="text"
                      value={spreadCaptionDraft}
                      onChange={(e) => setSpreadCaptionDraft(e.target.value)}
                      onBlur={() =>
                        void handleUpdateSpreadMeta({ caption: spreadCaptionDraft.trim() || null })
                      }
                      placeholder="Spread caption…"
                      aria-label="Spread caption"
                      className="h-8 px-2.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius flex-1 min-w-[160px]"
                    />

                    <button
                      type="button"
                      data-testid="toggle-print-guides"
                      aria-pressed={showPrintGuides}
                      onClick={() => setShowPrintGuides((v) => !v)}
                      title="Toggle Bleed, Trim, and Spine Safety Guides"
                      className={`h-8 inline-flex items-center gap-1.5 px-2.5 border mm-radius transition-colors ${
                        showPrintGuides
                          ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] font-medium'
                          : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                      }`}
                    >
                      <Grid className="w-3.5 h-3.5" />
                      <span>Bleed &amp; Trim Guides</span>
                    </button>
                  </div>

                  {/* True Physical Aspect-Ratio Spread Visual Layout */}
                  <div
                    data-testid="spread-canvas"
                    data-physical-aspect={`${pageWidthMm}/${pageHeightMm}`}
                    style={{
                      aspectRatio: `${pageWidthMm} / ${pageHeightMm}`,
                      maxHeight: '58vh',
                    }}
                    className="relative w-full max-w-4xl mx-auto border border-[var(--mm-border)] bg-[#14151e] p-4 mm-radius shadow-2xl flex flex-col gap-3"
                  >
                    {(activeSpread.template === 'cover' ||
                      activeSpread.template === 'title' ||
                      activeSpread.template === 'chapter_opener') &&
                      (activeSpread.chapter_title || activeBook.title) && (
                        <div className="text-center font-semibold text-sm tracking-wide text-[var(--mm-fg)]">
                          {activeSpread.chapter_title || activeBook.title}
                        </div>
                      )}

                    <div
                      className={`flex-1 grid gap-3 min-h-0 ${
                        activeSpread.template === '4up_grid'
                          ? 'grid-cols-2 grid-rows-2'
                          : activeSpread.template === '2up_asymmetric'
                            ? 'grid-cols-3'
                            : 'grid-cols-1'
                      }`}
                    >
                      {Array.from({ length: slotCount }).map((_, idx) => {
                        const slot = slotMap.get(idx);
                        const slotAssetId = slot?.asset_id ?? null;
                        // High-res loupe_2560 with smooth fallback to grid_640 -> micro_320
                        const fallbackLevel =
                          slotAssetId != null ? (proxyFallbackTier[slotAssetId] ?? 0) : 0;
                        const imgSrc = slot?.variant_url
                          ? slot.variant_url
                          : slotAssetId != null
                            ? fallbackLevel === 0
                              ? printProxyUrl(slotAssetId, 'loupe_2560')
                              : fallbackLevel === 1
                                ? slot?.grid_url || printProxyUrl(slotAssetId, 'grid_640')
                                : slot?.micro_url || printProxyUrl(slotAssetId, 'micro_320')
                            : null;

                        const parsedCrop = parseSlotCropJson(slot?.crop_json);
                        const liveCropX =
                          framingSlotIndex === idx ? slotCropX : parsedCrop.crop_x;
                        const liveCropY =
                          framingSlotIndex === idx ? slotCropY : parsedCrop.crop_y;
                        const liveZoom = framingSlotIndex === idx ? slotZoom : parsedCrop.zoom;

                        const colSpan =
                          activeSpread.template === '2up_asymmetric'
                            ? idx === 0
                              ? 'col-span-2'
                              : 'col-span-1'
                            : '';

                        const isDragTarget = dragOverSlotIdx === idx;
                        const isFramingSelected = framingSlotIndex === idx;

                        return (
                          <div
                            key={idx}
                            data-testid={`spread-slot-${idx}`}
                            onDragOver={(e) => {
                              e.preventDefault();
                              setDragOverSlotIdx(idx);
                            }}
                            onDragLeave={() => setDragOverSlotIdx(null)}
                            onDrop={(e) => {
                              e.preventDefault();
                              setDragOverSlotIdx(null);
                              const droppedId = extractDraggedAssetId(e);
                              if (droppedId) {
                                void handleAssignSlot(idx, droppedId, null);
                              }
                            }}
                            className={`relative border mm-radius overflow-hidden flex flex-col transition-all ${colSpan} ${
                              isDragTarget
                                ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                                : isFramingSelected
                                  ? 'border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]/60'
                                  : 'border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60'
                            }`}
                          >
                            <div
                              onClick={() => openSlotPicker(idx)}
                              className="flex-1 relative cursor-pointer group flex items-center justify-center overflow-hidden"
                            >
                              {imgSrc ? (
                                <img
                                  src={imgSrc}
                                  alt={slot?.filename ?? `Slot ${idx + 1}`}
                                  data-testid={`spread-slot-img-${idx}`}
                                  onError={() => {
                                    if (slotAssetId != null) {
                                      setProxyFallbackTier((prev) => {
                                        const cur = prev[slotAssetId] ?? 0;
                                        if (cur >= 2) return prev;
                                        return { ...prev, [slotAssetId]: (cur + 1) as 1 | 2 };
                                      });
                                    }
                                  }}
                                  style={{
                                    objectPosition: `${(liveCropX * 100).toFixed(1)}% ${(liveCropY * 100).toFixed(1)}%`,
                                    transform: liveZoom > 1 ? `scale(${liveZoom})` : undefined,
                                    transformOrigin: `${(liveCropX * 100).toFixed(1)}% ${(liveCropY * 100).toFixed(1)}%`,
                                  }}
                                  className="w-full h-full object-cover transition-transform duration-150"
                                />
                              ) : (
                                <div className="flex flex-col items-center gap-1 text-xs text-[var(--mm-fg-muted)] px-2 text-center">
                                  <ImagePlus className="w-5 h-5 opacity-60" />
                                  <span>Assign Photo</span>
                                  <span className="text-[10px] opacity-65">or drop from tray</span>
                                </div>
                              )}

                              {/* Amber <240 DPI Warning Pill */}
                              {slot?.dpi_warning && (
                                <span
                                  data-testid={`slot-dpi-warning-${idx}`}
                                  className="absolute top-2 left-2 inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-mono-tabular font-semibold rounded bg-[var(--mm-warning)] text-[#11121a] shadow"
                                >
                                  <AlertTriangle className="w-3 h-3" />
                                  <span>
                                    {slot.effective_dpi !== null
                                      ? `${Math.round(slot.effective_dpi)} DPI — Low Res`
                                      : '<240 DPI — Low Res'}
                                  </span>
                                </span>
                              )}

                              {slot?.variant_id && (
                                <span className="absolute top-2 right-2 px-1.5 py-0.5 text-[9px] font-mono-tabular rounded bg-black/75 text-[var(--mm-accent)]">
                                  CLEANED
                                </span>
                              )}
                            </div>

                            {/* Per-slot caption + Focal-Point Crop toggle + Clear */}
                            {slot?.asset_id && (
                              <div className="shrink-0 px-2 py-1 border-t border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/85 flex items-center gap-1.5">
                                <input
                                  type="text"
                                  defaultValue={slot.caption ?? ''}
                                  onBlur={(e) => {
                                    if (e.target.value !== (slot.caption ?? '')) {
                                      void handleAssignSlot(
                                        idx,
                                        slot.asset_id,
                                        slot.variant_id,
                                        e.target.value,
                                        slot.crop_json,
                                      );
                                    }
                                  }}
                                  placeholder="Slot caption…"
                                  className="flex-1 min-w-0 bg-transparent text-[11px] focus:outline-none text-[var(--mm-fg)]"
                                />
                                <button
                                  type="button"
                                  data-testid={`slot-crop-btn-${idx}`}
                                  onClick={() =>
                                    framingSlotIndex === idx
                                      ? setFramingSlotIndex(null)
                                      : openSlotFraming(slot)
                                  }
                                  title="Adjust focal-point pan and zoom"
                                  aria-label={`Frame slot ${idx + 1}`}
                                  className={`p-0.5 rounded transition-colors ${
                                    isFramingSelected
                                      ? 'text-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                                  }`}
                                >
                                  <Crop className="w-3 h-3" />
                                </button>
                                <button
                                  type="button"
                                  onClick={() => void handleAssignSlot(idx, null, null, null)}
                                  title="Clear slot"
                                  className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                                >
                                  <X className="w-3 h-3" />
                                </button>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>

                    {/* Toggleable Bleed / Trim / Spine Safety Guides Overlay */}
                    {showPrintGuides && (
                      <div
                        data-testid="spread-print-guides-overlay"
                        className="pointer-events-none absolute inset-0 overflow-hidden mm-radius"
                      >
                        {/* Outer Bleed Edge Label */}
                        <span className="absolute top-1 left-2 px-1 py-0.2 rounded bg-rose-500/85 text-[9px] font-mono-tabular font-semibold text-white">
                          BLEED {activeBook.bleed_mm}mm
                        </span>

                        {/* Trim Line */}
                        <div
                          style={{
                            top: `${bleedPctY}%`,
                            bottom: `${bleedPctY}%`,
                            left: `${bleedPctX}%`,
                            right: `${bleedPctX}%`,
                          }}
                          className="absolute border border-dashed border-rose-400/90"
                        >
                          <span className="absolute -top-0.5 right-1 px-1 rounded bg-rose-500/80 text-[8px] font-mono-tabular text-white">
                            TRIM
                          </span>
                        </div>

                        {/* Inner Safe Margin */}
                        <div
                          style={{
                            top: `${bleedPctY + 3.5}%`,
                            bottom: `${bleedPctY + 3.5}%`,
                            left: `${bleedPctX + 3.5}%`,
                            right: `${bleedPctX + 3.5}%`,
                          }}
                          className="absolute border border-dotted border-cyan-400/75"
                        >
                          <span className="absolute bottom-0.5 left-1 px-1 rounded bg-cyan-500/75 text-[8px] font-mono-tabular text-[#0b1020]">
                            SAFE AREA
                          </span>
                        </div>

                        {/* Center Spine Gutter Fold */}
                        {!isSingleCoverPage && (
                          <div className="absolute inset-y-0 left-1/2 -translate-x-1/2 w-5 border-x border-dashed border-amber-400/75 bg-amber-400/10 flex items-center justify-center">
                            <span className="px-1 py-0.5 rounded bg-amber-400/90 text-[#11121a] text-[8px] font-mono-tabular font-bold uppercase tracking-wider">
                              Spine
                            </span>
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Interactive Per-Slot Focal-Point Pan & Zoom Controls */}
                  {framingSlot && framingSlot.asset_id != null && (
                    <div
                      data-testid="slot-crop-controls"
                      className="w-full max-w-4xl mx-auto px-3.5 py-2.5 border border-[var(--mm-accent)]/55 bg-[var(--mm-bg-elevated)] mm-radius text-xs space-y-2"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <Crop className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span className="font-semibold">
                            Slot #{framingSlot.slot_index + 1} Focal Point &amp; Zoom
                          </span>
                          <span className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            {framingSlot.filename ?? `Photo #${framingSlot.asset_id}`}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => {
                              setSlotCropX(0.5);
                              setSlotCropY(0.5);
                              setSlotZoom(1);
                              void handleSaveSlotFraming(framingSlot, 0.5, 0.5, 1);
                            }}
                            className="inline-flex items-center gap-1 px-2 py-0.5 border border-[var(--mm-border)] text-[11px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                          >
                            <RotateCcw className="w-3 h-3" />
                            <span>Reset</span>
                          </button>
                          <button
                            type="button"
                            data-testid="slot-crop-save-btn"
                            disabled={busy}
                            onClick={() => void handleSaveSlotFraming(framingSlot)}
                            className="px-2.5 py-0.5 bg-[var(--mm-accent)] text-[#11121a] font-medium mm-radius disabled:opacity-50"
                          >
                            Save Framing
                          </button>
                          <button
                            type="button"
                            aria-label="Close slot framing controls"
                            onClick={() => setFramingSlotIndex(null)}
                            className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                          >
                            <X className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                        <label className="space-y-0.5">
                          <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            Focal X: {Math.round(slotCropX * 100)}%
                          </span>
                          <input
                            type="range"
                            aria-label="Slot focal X"
                            data-testid="slot-crop-x-slider"
                            min={0}
                            max={1}
                            step={0.02}
                            value={slotCropX}
                            onChange={(e) => setSlotCropX(Number(e.target.value))}
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                        <label className="space-y-0.5">
                          <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            Focal Y: {Math.round(slotCropY * 100)}%
                          </span>
                          <input
                            type="range"
                            aria-label="Slot focal Y"
                            data-testid="slot-crop-y-slider"
                            min={0}
                            max={1}
                            step={0.02}
                            value={slotCropY}
                            onChange={(e) => setSlotCropY(Number(e.target.value))}
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                        <label className="space-y-0.5">
                          <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            Zoom: {slotZoom.toFixed(2)}×
                          </span>
                          <input
                            type="range"
                            aria-label="Slot zoom"
                            data-testid="slot-crop-zoom-slider"
                            min={1}
                            max={3}
                            step={0.05}
                            value={slotZoom}
                            onChange={(e) => setSlotZoom(Number(e.target.value))}
                            className="w-full accent-[var(--mm-accent)]"
                          />
                        </label>
                      </div>
                    </div>
                  )}

                  {/* Color Harmony Palette Strip (hidden when spread has 0 photos) */}
                  {showColorPalette && (
                    <div
                      data-testid="spread-color-harmony"
                      className="w-full max-w-4xl mx-auto flex items-center justify-between gap-3 px-3 py-2 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-xs"
                    >
                      <div className="flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                        <Palette className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Color Harmony Palette</span>
                      </div>
                      <div className="flex items-center gap-1.5">
                        {activeSpread.dominant_palette.map((hex, i) => (
                          <div
                            key={`${hex}-${i}`}
                            title={hex}
                            className="flex items-center gap-1 px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]"
                          >
                            <span
                              className="w-3 h-3 rounded-sm border border-white/15"
                              style={{ backgroundColor: hex }}
                            />
                            <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                              {hex}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Searchable Photo Slot Picker Drawer */}
                  {pickingSlotIndex !== null && (
                    <div
                      data-testid="slot-picker-drawer"
                      className="w-full max-w-4xl mx-auto border border-[var(--mm-accent)]/50 bg-[var(--mm-bg-elevated)] p-3 mm-radius space-y-2.5 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold">
                            Choose photo for Slot #{pickingSlotIndex + 1}
                          </span>
                          {!loadingPicker && (
                            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                              {pickerTotalCount > visiblePickerAssets.length
                                ? `${visiblePickerAssets.length} of ${pickerTotalCount.toLocaleString()}`
                                : `${visiblePickerAssets.length} photos`}
                            </span>
                          )}
                        </div>
                        <button
                          type="button"
                          aria-label="Close slot picker"
                          onClick={() => setPickingSlotIndex(null)}
                          className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                        >
                          <X className="w-4 h-4" />
                        </button>
                      </div>

                      {/* Search + Rating + Collection Filter Controls */}
                      <div className="flex flex-wrap items-center gap-2">
                        <div className="relative flex-1 min-w-[180px]">
                          <Search className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                          <input
                            type="text"
                            value={pickerQuery}
                            onChange={(e) => setPickerQuery(e.target.value)}
                            placeholder="Search photos by keyword, place, filename…"
                            aria-label="Search photos for slot"
                            data-testid="slot-picker-search"
                            className="w-full h-7 pl-8 pr-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                          />
                        </div>

                        <select
                          aria-label="Minimum rating"
                          data-testid="slot-picker-min-rating"
                          value={pickerMinRating}
                          onChange={(e) => setPickerMinRating(Number(e.target.value))}
                          className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                        >
                          <option value={0}>Any rating</option>
                          <option value={3}>3+ stars</option>
                          <option value={4}>4+ stars</option>
                          <option value={5}>5 stars</option>
                        </select>

                        <select
                          aria-label="Filter by collection"
                          data-testid="slot-picker-collection"
                          value={pickerCollectionId}
                          onChange={(e) => setPickerCollectionId(e.target.value)}
                          className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius max-w-[200px]"
                        >
                          <option value="">All Library</option>
                          {collections.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name} ({c.asset_count})
                            </option>
                          ))}
                        </select>
                      </div>

                      {loadingPicker ? (
                        <div className="py-4 text-center font-mono-tabular text-[var(--mm-fg-muted)]">
                          Loading photos…
                        </div>
                      ) : visiblePickerAssets.length === 0 ? (
                        <div className="py-4 text-center text-[var(--mm-fg-muted)]">
                          No matching photos found. Try adjusting search or filters.
                        </div>
                      ) : (
                        <div className="space-y-2.5">
                          <div className="grid grid-cols-4 sm:grid-cols-6 md:grid-cols-8 gap-2 max-h-56 overflow-y-auto">
                            {visiblePickerAssets.map((a) => {
                              const variants = pickerVariants[a.id];
                              return (
                                <div
                                  key={a.id}
                                  onMouseEnter={() => void loadVariantsForPickerAsset(a.id)}
                                  className="space-y-1"
                                >
                                  <button
                                    type="button"
                                    data-testid={`slot-picker-asset-${a.id}`}
                                    onClick={() => void handleAssignSlot(pickingSlotIndex, a.id, null)}
                                    className="w-full aspect-square overflow-hidden mm-radius border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]"
                                  >
                                    {a.micro_url || a.grid_url ? (
                                      <img
                                        src={a.micro_url || a.grid_url || ''}
                                        alt={a.filename}
                                        className="w-full h-full object-cover"
                                      />
                                    ) : (
                                      <span className="text-[9px] font-mono-tabular">
                                        {a.filename}
                                      </span>
                                    )}
                                  </button>
                                  {variants && variants.length > 0 && (
                                    <button
                                      type="button"
                                      onClick={() =>
                                        void handleAssignSlot(
                                          pickingSlotIndex,
                                          a.id,
                                          variants[0]!.id,
                                        )
                                      }
                                      className="w-full py-0.5 text-[9px] font-medium bg-[var(--mm-accent)]/20 text-[var(--mm-accent)] rounded"
                                    >
                                      Use Cleaned Copy
                                    </button>
                                  )}
                                </div>
                              );
                            })}
                          </div>

                          {pickerNextCursor && (
                            <div className="flex justify-center pt-1">
                              <button
                                type="button"
                                data-testid="slot-picker-load-more"
                                disabled={loadingMorePicker}
                                onClick={() =>
                                  void fetchPickerAssets({
                                    q: pickerQuery,
                                    minRating: pickerMinRating,
                                    collectionId: pickerCollectionId,
                                    cursor: pickerNextCursor,
                                    append: true,
                                  })
                                }
                                className="px-3 py-1 text-[11px] font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                              >
                                {loadingMorePicker ? 'Loading more…' : 'Load More Photos'}
                              </button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </>
              ) : (
                <div className="flex-1 flex flex-col items-center justify-center gap-3 text-xs text-[var(--mm-fg-muted)]">
                  <p>No spreads in this book yet.</p>
                  <button
                    type="button"
                    onClick={() => void handleAddSpread('cover')}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
                  >
                    <Plus className="w-3.5 h-3.5" />
                    <span>Add Cover Spread</span>
                  </button>
                </div>
              )}
            </div>

            {/* Interactive Bottom Photo Filmstrip Tray (Unused Only + HTML5 Drag-and-Drop) */}
            <div
              data-testid="book-filmstrip-tray"
              className="shrink-0 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 px-3 py-2 space-y-2 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <button
                  type="button"
                  data-testid="book-filmstrip-toggle"
                  onClick={() => setFilmstripOpen((v) => !v)}
                  className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-[var(--mm-fg)] hover:text-[var(--mm-accent)]"
                >
                  <Film className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                  <span>Photo Filmstrip Tray</span>
                  <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)]">
                    ({usedAssetIdsInBook.size} placed in book)
                  </span>
                  {filmstripOpen ? (
                    <ChevronDown className="w-3.5 h-3.5" />
                  ) : (
                    <ChevronUp className="w-3.5 h-3.5" />
                  )}
                </button>

                <div className="flex items-center gap-2">
                  {filmstripOpen && (
                    <div className="relative">
                      <Search className="w-3 h-3 text-[var(--mm-fg-muted)] absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
                      <input
                        type="text"
                        value={filmstripQuery}
                        onChange={(e) => setFilmstripQuery(e.target.value)}
                        placeholder="Filter tray…"
                        aria-label="Filter filmstrip photos"
                        className="h-6 pl-6 pr-2 w-36 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px]"
                      />
                    </div>
                  )}

                  <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer">
                    <input
                      type="checkbox"
                      data-testid="book-filmstrip-unused-only"
                      checked={filmstripUnusedOnly}
                      onChange={(e) => {
                        setFilmstripUnusedOnly(e.target.checked);
                        if (!filmstripOpen) setFilmstripOpen(true);
                      }}
                      className="accent-[var(--mm-accent)]"
                    />
                    <span>Unused Only</span>
                  </label>
                </div>
              </div>

              {filmstripOpen && (
                <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                  {loadingFilmstrip && filmstripAssets.length === 0 ? (
                    <span className="text-[11px] text-[var(--mm-fg-muted)] py-2">
                      Loading filmstrip photos…
                    </span>
                  ) : visibleFilmstripAssets.length === 0 ? (
                    <span className="text-[11px] text-[var(--mm-fg-muted)] py-2">
                      No matching photos in tray.
                    </span>
                  ) : (
                    <>
                      {visibleFilmstripAssets.map((asset) => {
                        const isUsed = usedAssetIdsInBook.has(asset.id);
                        return (
                          <div
                            key={asset.id}
                            draggable
                            data-testid={`book-filmstrip-asset-${asset.id}`}
                            onDragStart={(e) => {
                              e.dataTransfer.setData(ASSET_DRAG_MIME, String(asset.id));
                              e.dataTransfer.setData('text/plain', String(asset.id));
                              e.dataTransfer.effectAllowed = 'copy';
                            }}
                            title={`Drag ${asset.filename} onto any spread slot`}
                            className={`relative w-14 h-14 shrink-0 rounded overflow-hidden border cursor-grab active:cursor-grabbing ${
                              isUsed
                                ? 'border-[var(--mm-success)]/70 opacity-75'
                                : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]'
                            }`}
                          >
                            <img
                              src={asset.micro_url || printProxyUrl(asset.id, 'micro_320')}
                              alt={asset.filename}
                              className="w-full h-full object-cover pointer-events-none"
                            />
                            {isUsed && (
                              <span className="absolute bottom-0 inset-x-0 bg-black/75 text-[8px] font-semibold text-[var(--mm-success)] text-center">
                                USED
                              </span>
                            )}
                          </div>
                        );
                      })}
                      {filmstripNextCursor && (
                        <button
                          type="button"
                          onClick={() =>
                            void fetchFilmstripAssets({
                              q: filmstripQuery,
                              cursor: filmstripNextCursor,
                              append: true,
                            })
                          }
                          className="px-2.5 h-14 shrink-0 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[10px] mm-radius"
                        >
                          Load More
                        </button>
                      )}
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Prompt-Driven Local / Cloud AI Curator Modal */}
        <PrintCuratorModal
          open={aiCuratorOpen}
          mode="book"
          projectId={activeBook.id}
          projectTitle={activeBook.title}
          collections={collections}
          defaultCollectionId={activeBook.source_collection_id}
          cloudProvider={cloudProvider}
          onClose={() => setAiCuratorOpen(false)}
          onApplied={handleAiCuratorApplied}
        />
      </div>
    );
  }

  // ============================================================================
  // PHOTO BOOKS OVERVIEW
  // ============================================================================
  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="photo-books-view"
    >
      <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2">
            <BookOpen className="w-4 h-4 text-[var(--mm-accent)]" />
            <h1 className="text-sm font-semibold">Photo Books</h1>
            <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
              {books.length}
            </span>
          </div>
          {renderModeSwitcher()}
        </div>

        <button
          type="button"
          onClick={() => setCreateOpen(true)}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
        >
          <Plus className="w-3.5 h-3.5" />
          <span>New Photo Book</span>
        </button>
      </header>

      <div className="flex-1 overflow-y-auto p-4">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading photo books…
          </div>
        ) : books.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-3">
            <p className="text-sm font-medium">No photo books yet</p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Design print-ready spreads from any collection or trip with automatic low-resolution
              (&lt;240 DPI) warnings and Local or Cloud AI story curation.
            </p>
            <button
              type="button"
              onClick={() => setCreateOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Create Photo Book</span>
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {books.map((book) => {
              const isConfirmingBook = confirmingDeleteBookId === book.id;
              return (
                <div
                  key={book.id}
                  data-testid={`book-card-${book.id}`}
                  onClick={() => void openBook(book.id)}
                  className="group border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden cursor-pointer transition-colors"
                >
                  <div className="aspect-[16/10] bg-[var(--mm-bg)] relative flex items-center justify-center overflow-hidden">
                    {book.cover_url ? (
                      <img
                        src={book.cover_url}
                        alt={book.title}
                        className="w-full h-full object-cover group-hover:scale-[1.02] transition-transform"
                      />
                    ) : (
                      <BookOpen className="w-8 h-8 text-[var(--mm-fg-muted)] opacity-40" />
                    )}

                    {book.dpi_warning_count > 0 && (
                      <span className="absolute top-2 right-2 inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-mono-tabular font-semibold rounded bg-[var(--mm-warning)] text-[#11121a] shadow">
                        <AlertTriangle className="w-3 h-3" />
                        {book.dpi_warning_count} &lt;{book.min_print_dpi} DPI
                      </span>
                    )}
                  </div>

                  <div className="p-3.5 space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 space-y-1">
                        <h2 className="text-sm font-semibold truncate">{book.title}</h2>
                        <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                          {book.page_width_mm}×{book.page_height_mm}mm · {book.spread_count} spreads ·{' '}
                          {book.slot_count} photos
                        </div>
                      </div>
                      {!isConfirmingBook && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setConfirmingDeleteBookId(book.id);
                          }}
                          aria-label={`Delete ${book.title}`}
                          className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>

                    {isConfirmingBook && (
                      <div
                        data-testid={`book-delete-confirm-${book.id}`}
                        onClick={(e) => e.stopPropagation()}
                        className="pt-2 border-t border-[var(--mm-danger)]/35 flex items-center justify-between gap-2 text-xs"
                      >
                        <span className="text-[11px] text-[var(--mm-danger)]">
                          Delete this book?
                        </span>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            data-testid={`book-cancel-delete-${book.id}`}
                            onClick={() => setConfirmingDeleteBookId(null)}
                            className="px-2 py-1 text-[11px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            data-testid={`book-confirm-delete-${book.id}`}
                            onClick={() => void handleDeleteBook(book.id)}
                            className="px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-danger)] text-[#11121a] hover:opacity-90 mm-radius"
                          >
                            Confirm Delete
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* New Photo Book Modal */}
      {createOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
          role="dialog"
          aria-modal="true"
          aria-label="New Photo Book"
          onClick={() => setCreateOpen(false)}
        >
          <form
            onSubmit={(e) => void handleCreateBook(e)}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
          >
            <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold">
                <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>New Photo Book</span>
              </div>
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                aria-label="Close new book modal"
                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-4 space-y-3">
              <label className="block space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">Book Title</span>
                <input
                  type="text"
                  required
                  value={newTitle}
                  onChange={(e) => setNewTitle(e.target.value)}
                  placeholder="e.g. Autumn in Bavaria 2024"
                  aria-label="Book title"
                  className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </label>

              <label className="block space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                  Subtitle (optional)
                </span>
                <input
                  type="text"
                  value={newSubtitle}
                  onChange={(e) => setNewSubtitle(e.target.value)}
                  placeholder="Family trip memories"
                  className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
              </label>

              <div className="grid grid-cols-3 gap-2">
                <label className="col-span-2 space-y-1">
                  <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                    Page Format
                  </span>
                  <select
                    aria-label="Page format"
                    value={sizePresetId}
                    onChange={(e) =>
                      setSizePresetId(e.target.value as 'landscape' | 'portrait' | 'square')
                    }
                    className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    {SIZE_PRESETS.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="space-y-1">
                  <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                    Bleed (mm)
                  </span>
                  <input
                    type="number"
                    min={0}
                    max={15}
                    step={0.5}
                    value={newBleedMm}
                    onChange={(e) => setNewBleedMm(Number(e.target.value))}
                    className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  />
                </label>
              </div>

              {collections.length > 0 && (
                <label className="block space-y-1">
                  <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    Start from Collection or Trip (optional)
                  </span>
                  <select
                    aria-label="Source collection"
                    value={newSourceCollectionId}
                    onChange={(e) => setNewSourceCollectionId(e.target.value)}
                    className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    <option value="">Start blank</option>
                    {collections.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name} ({formatCollectionKind(c.kind)}, {c.asset_count} photos)
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>

            <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/55 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)]"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={creating || !newTitle.trim()}
                className="px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius disabled:opacity-40"
              >
                {creating ? 'Creating…' : 'Create Book'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
