import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowLeftRight,
  Cake,
  Calendar as CalendarIcon,
  Download,
  FileArchive,
  FileDown,
  ImagePlus,
  Move,
  Plus,
  RotateCcw,
  Search,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  buildCalendarMonthSequence,
  formatCustomEventLabel,
  printProxyUrl,
  printStudioApi,
  type CalendarCustomEvent,
  type CalendarExportResult,
  type CalendarFormatPreset,
  type CalendarHolidayOut,
  type CalendarMonthSlot,
  type CalendarProjectOut,
  type CalendarTheme,
  type CalendarVendorProfile,
  type CalendarWeekStart,
  type PrintCuratePick,
  type PrintCurateResponse,
  type PrintCurateRunnerUp,
} from '../api/printStudio';
import type { AssetSummary, CollectionOut } from '../api/types';
import { Dialog } from '../components/Dialog';
import { PrintCuratorModal } from '../components/PrintCuratorModal';

export interface CalendarBuilderViewProps {
  collections?: CollectionOut[];
  cloudProvider?: string | null;
  initialCalendarId?: number | null;
  onConsumedInitialCalendar?: () => void;
}

const FORMAT_PRESETS: Array<{
  id: CalendarFormatPreset;
  label: string;
  aspectRatio: string;
  dimensionsLabel: string;
}> = [
  {
    id: 'wall_11x17',
    label: '11×17" Folded Wall',
    aspectRatio: '11 / 8.5',
    dimensionsLabel: '11×17" (8.5×11" photo top)',
  },
  {
    id: 'wall_12x12',
    label: '12×12" Square Wall',
    aspectRatio: '1 / 1',
    dimensionsLabel: '12×12" Square',
  },
  {
    id: 'wall_8.5x11',
    label: '8.5×11" US Letter Wall',
    aspectRatio: '11 / 8.5',
    dimensionsLabel: '8.5×11" Letter',
  },
  {
    id: 'wall_a4',
    label: 'A4 Wall Calendar',
    aspectRatio: '297 / 210',
    dimensionsLabel: '210×297 mm A4',
  },
  {
    id: 'desk_8x6',
    label: '8×6" Desk Easel',
    aspectRatio: '8 / 6',
    dimensionsLabel: '8×6" Desk',
  },
];

const VENDOR_PROFILES: Array<{ id: CalendarVendorProfile; label: string }> = [
  { id: 'blurb', label: 'Blurb' },
  { id: 'saal', label: 'Saal Digital' },
  { id: 'whitewall', label: 'WhiteWall' },
  { id: 'generic', label: 'Generic' },
];

const CALENDAR_THEMES: Array<{
  id: CalendarTheme;
  label: string;
  pageBg: string;
  pageText: string;
  mutedText: string;
  borderColor: string;
  cellBg: string;
  holidayBg: string;
  holidayText: string;
  liturgicalBg: string;
  liturgicalText: string;
  eventBg: string;
  eventText: string;
}> = [
  {
    id: 'editorial_paper',
    label: 'Editorial Paper',
    pageBg: '#f7f4ee',
    pageText: '#1c1917',
    mutedText: '#6b655d',
    borderColor: '#ddd6ca',
    cellBg: '#fcfaf6',
    holidayBg: '#fde8d8',
    holidayText: '#9a3412',
    liturgicalBg: '#ede9fe',
    liturgicalText: '#5b21b6',
    eventBg: '#dcfce7',
    eventText: '#166534',
  },
  {
    id: 'classic_minimal',
    label: 'Classic Minimal',
    pageBg: '#ffffff',
    pageText: '#0f172a',
    mutedText: '#64748b',
    borderColor: '#e2e8f0',
    cellBg: '#ffffff',
    holidayBg: '#dbeafe',
    holidayText: '#1d4ed8',
    liturgicalBg: '#f3e8ff',
    liturgicalText: '#6b21a8',
    eventBg: '#fef3c7',
    eventText: '#92400e',
  },
  {
    id: 'dark_gallery',
    label: 'Dark Gallery',
    pageBg: '#14151e',
    pageText: '#e6e8f0',
    mutedText: '#949ab2',
    borderColor: '#2c3044',
    cellBg: '#1a1c28',
    holidayBg: '#2e2438',
    holidayText: '#f5b971',
    liturgicalBg: '#262340',
    liturgicalText: '#c4b5fd',
    eventBg: '#1e322a',
    eventText: '#86efac',
  },
];

const MONTH_NAMES = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
] as const;

const MONTH_SHORT = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
] as const;

const WEEKDAYS_SUNDAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'] as const;
const WEEKDAYS_MONDAY = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const;

const ASSET_DRAG_MIME = 'application/x-mirrormere-asset-id';

function isLiturgicalEnabled(cal: Pick<CalendarProjectOut, 'holidays_country' | 'include_liturgical'>): boolean {
  if (typeof cal.include_liturgical === 'boolean') return cal.include_liturgical;
  return (cal.holidays_country ?? '').toLowerCase().includes('catholic');
}

function normalizeCountryCode(raw: string | undefined): string {
  const clean = (raw ?? 'US').trim();
  if (!clean) return 'US';
  if (clean.toLowerCase() === 'none') return 'none';
  if (clean.toLowerCase().startsWith('us')) return 'US';
  return clean;
}

function normalizeCalendarMonths(cal: CalendarProjectOut): CalendarMonthSlot[] {
  const seq = buildCalendarMonthSequence(cal.year, cal.start_month);
  const byMonthYear = new Map<string, CalendarMonthSlot>();
  const byMonthOnly = new Map<number, CalendarMonthSlot>();
  for (const m of cal.months ?? []) {
    byMonthYear.set(`${m.year}-${m.month}`, m);
    if (!byMonthOnly.has(m.month)) {
      byMonthOnly.set(m.month, m);
    }
  }
  return seq.map(({ year, month }) => {
    const existing = byMonthYear.get(`${year}-${month}`) ?? byMonthOnly.get(month);
    return {
      month,
      year,
      asset_id: existing?.asset_id ?? null,
      title: existing?.title ?? null,
      caption: existing?.caption ?? null,
      crop_x: existing?.crop_x ?? 0.5,
      crop_y: existing?.crop_y ?? 0.5,
      zoom: existing?.zoom ?? 1,
      rationale: existing?.rationale ?? null,
      runner_ups: existing?.runner_ups ?? [],
    };
  });
}

function buildMonthGridCells(
  year: number,
  month: number,
  weekStart: CalendarWeekStart,
): Array<number | null> {
  const firstDayDow = new Date(Date.UTC(year, month - 1, 1)).getUTCDay(); // 0=Sun..6=Sat
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  const leadingBlanks =
    weekStart === 'monday' ? (firstDayDow === 0 ? 6 : firstDayDow - 1) : firstDayDow;
  const cells: Array<number | null> = [];
  for (let i = 0; i < leadingBlanks; i += 1) cells.push(null);
  for (let d = 1; d <= daysInMonth; d += 1) cells.push(d);
  while (cells.length % 7 !== 0) cells.push(null);
  return cells;
}

function extractDraggedAssetId(e: React.DragEvent): number | null {
  const raw =
    e.dataTransfer.getData(ASSET_DRAG_MIME) || e.dataTransfer.getData('text/plain');
  if (!raw) return null;
  const parsed = Number(raw.trim());
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

export function CalendarBuilderView({
  collections = [],
  cloudProvider = null,
  initialCalendarId = null,
  onConsumedInitialCalendar,
}: CalendarBuilderViewProps) {
  const defaultNextYear = useMemo(() => {
    const now = new Date();
    return now.getMonth() >= 8 ? now.getFullYear() + 1 : now.getFullYear();
  }, []);

  const [calendars, setCalendars] = useState<CalendarProjectOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Active calendar workspace
  const [activeCalendar, setActiveCalendar] = useState<CalendarProjectOut | null>(null);
  // 'cover' or 0..11 index into normalized months
  const [selectedSlot, setSelectedSlot] = useState<'cover' | number>('cover');
  const [captionDraft, setCaptionDraft] = useState('');
  const [titleDraft, setTitleDraft] = useState('');
  const [focalX, setFocalX] = useState(0.5);
  const [focalY, setFocalY] = useState(0.5);
  const [zoom, setZoom] = useState(1);

  // Holidays preview cache keyed by `${year}:${country}:${liturgical}`
  const [holidays, setHolidays] = useState<CalendarHolidayOut[]>([]);
  const [loadingHolidays, setLoadingHolidays] = useState(false);

  // AI Curator modal + Runner-ups preserved per slot key ('cover' | 'month_1'..'month_12')
  const [curatorOpen, setCuratorOpen] = useState(false);
  const [slotRunnerUps, setSlotRunnerUps] = useState<Record<string, PrintCurateRunnerUp[]>>({});
  const [slotRationales, setSlotRationales] = useState<Record<string, string>>({});

  // Export state
  const [exportingFormat, setExportingFormat] = useState<'pdf' | 'jpeg_zip' | null>(null);
  const [exportResult, setExportResult] = useState<CalendarExportResult | null>(null);

  // Create calendar modal
  const [createOpen, setCreateOpen] = useState(false);
  const [newTitle, setNewTitle] = useState('');
  const [newYear, setNewYear] = useState<number>(defaultNextYear);
  const [newStartMonth, setNewStartMonth] = useState<number>(1);
  const [newFormat, setNewFormat] = useState<CalendarFormatPreset>('wall_11x17');
  const [newVendor, setNewVendor] = useState<CalendarVendorProfile>('blurb');
  const [newTheme, setNewTheme] = useState<CalendarTheme>('editorial_paper');
  const [newWeekStart, setNewWeekStart] = useState<CalendarWeekStart>('sunday');
  const [newCountry, setNewCountry] = useState<string>('US');
  const [newLiturgical, setNewLiturgical] = useState<boolean>(false);
  const [creating, setCreating] = useState(false);

  // Inline delete confirmation
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<number | null>(null);

  // Family Milestones add form
  const [eventMonth, setEventMonth] = useState<number>(1);
  const [eventDay, setEventDay] = useState<number>(1);
  const [eventLabel, setEventLabel] = useState('');
  const [eventOriginYear, setEventOriginYear] = useState('');
  const [eventKind, setEventKind] = useState<'birthday' | 'anniversary' | 'milestone'>('birthday');

  // Bottom filmstrip tray
  const [filmstripAssets, setFilmstripAssets] = useState<AssetSummary[]>([]);
  const [filmstripNextCursor, setFilmstripNextCursor] = useState<string | null>(null);
  const [filmstripQuery, setFilmstripQuery] = useState('');
  const [filmstripUnusedOnly, setFilmstripUnusedOnly] = useState(false);
  const [loadingFilmstrip, setLoadingFilmstrip] = useState(false);
  const [dragOverTarget, setDragOverTarget] = useState<string | null>(null);
  const [failedLoupeIds, setFailedLoupeIds] = useState<Set<number>>(() => new Set());
  const filmstripReqRef = useRef(0);

  const loadCalendars = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await printStudioApi.listCalendars();
      setCalendars(res.items ?? []);
    } catch (err) {
      setCalendars([]);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadCalendars();
  }, [loadCalendars]);

  const syncCalendar = useCallback((cal: CalendarProjectOut) => {
    const normalized: CalendarProjectOut = {
      ...cal,
      custom_events: cal.custom_events ?? [],
      months: normalizeCalendarMonths(cal),
    };
    setActiveCalendar(normalized);
    setCalendars((prev) => {
      const exists = prev.some((c) => c.id === normalized.id);
      if (!exists) return [normalized, ...prev];
      return prev.map((c) => (c.id === normalized.id ? normalized : c));
    });
  }, []);

  const openCalendar = useCallback(
    async (id: number) => {
      setBusy(true);
      setError(null);
      setExportResult(null);
      try {
        const detail = await printStudioApi.getCalendar(id);
        syncCalendar(detail);
        setSelectedSlot('cover');
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        setBusy(false);
      }
    },
    [syncCalendar],
  );

  useEffect(() => {
    if (initialCalendarId == null) return;
    void openCalendar(initialCalendarId);
    onConsumedInitialCalendar?.();
  }, [initialCalendarId, openCalendar, onConsumedInitialCalendar]);

  // Sync draft editor fields whenever activeCalendar or selectedSlot changes
  const normalizedMonths = useMemo(
    () => (activeCalendar ? normalizeCalendarMonths(activeCalendar) : []),
    [activeCalendar],
  );

  const activeMonthSlot: CalendarMonthSlot | null =
    typeof selectedSlot === 'number' ? (normalizedMonths[selectedSlot] ?? null) : null;

  useEffect(() => {
    if (!activeCalendar) return;
    if (selectedSlot === 'cover') {
      setTitleDraft(activeCalendar.cover_title ?? activeCalendar.title);
      setCaptionDraft(activeCalendar.cover_caption ?? '');
      setFocalX(activeCalendar.cover_crop_x ?? 0.5);
      setFocalY(activeCalendar.cover_crop_y ?? 0.5);
      setZoom(activeCalendar.cover_zoom ?? 1);
    } else if (activeMonthSlot) {
      setTitleDraft(activeMonthSlot.title ?? '');
      setCaptionDraft(activeMonthSlot.caption ?? '');
      setFocalX(activeMonthSlot.crop_x ?? 0.5);
      setFocalY(activeMonthSlot.crop_y ?? 0.5);
      setZoom(activeMonthSlot.zoom ?? 1);
    }
  }, [activeCalendar, selectedSlot, activeMonthSlot]);

  // Fetch live holiday preview whenever activeCalendar year / country / liturgical changes
  useEffect(() => {
    if (!activeCalendar) {
      setHolidays([]);
      return;
    }
    let cancelled = false;
    const country = normalizeCountryCode(activeCalendar.holidays_country);
    const includeLiturgical = isLiturgicalEnabled(activeCalendar);
    const yearsToFetch =
      activeCalendar.start_month > 1
        ? [activeCalendar.year, activeCalendar.year + 1]
        : [activeCalendar.year];

    setLoadingHolidays(true);
    Promise.all(
      yearsToFetch.map((yr) =>
        printStudioApi
          .previewHolidays({
            year: yr,
            holidays_country: country,
            include_liturgical: includeLiturgical,
          })
          .then((r) => r.holidays ?? [])
          .catch(() => [] as CalendarHolidayOut[]),
      ),
    )
      .then((chunks) => {
        if (!cancelled) {
          setHolidays(chunks.flat());
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoadingHolidays(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [
    activeCalendar?.id,
    activeCalendar?.year,
    activeCalendar?.start_month,
    activeCalendar?.holidays_country,
    activeCalendar?.include_liturgical,
  ]);

  // Fetch filmstrip photos when workspace is open
  const fetchFilmstrip = useCallback(
    async (opts: { q: string; cursor?: string | null; append?: boolean }) => {
      const seq = ++filmstripReqRef.current;
      setLoadingFilmstrip(true);
      try {
        const res = await apiClient.getAssets({
          limit: 60,
          cursor: opts.cursor ?? undefined,
          q: opts.q.trim() || undefined,
        });
        if (filmstripReqRef.current !== seq) return;
        const incoming = res.items ?? [];
        setFilmstripAssets((prev) => {
          if (!opts.append) return incoming;
          const seen = new Set(prev.map((a) => a.id));
          return [...prev, ...incoming.filter((a) => !seen.has(a.id))];
        });
        setFilmstripNextCursor(res.next_cursor ?? null);
      } catch {
        if (filmstripReqRef.current === seq && !opts.append) {
          setFilmstripAssets([]);
        }
      } finally {
        if (filmstripReqRef.current === seq) {
          setLoadingFilmstrip(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    if (!activeCalendar) return;
    const timer = setTimeout(
      () => {
        void fetchFilmstrip({ q: filmstripQuery, cursor: null, append: false });
      },
      filmstripQuery.trim() ? 180 : 0,
    );
    return () => clearTimeout(timer);
  }, [activeCalendar?.id, filmstripQuery, fetchFilmstrip]);

  const usedAssetIds = useMemo(() => {
    const ids = new Set<number>();
    if (!activeCalendar) return ids;
    if (activeCalendar.cover_asset_id != null) ids.add(activeCalendar.cover_asset_id);
    for (const m of normalizedMonths) {
      if (m.asset_id != null) ids.add(m.asset_id);
    }
    return ids;
  }, [activeCalendar, normalizedMonths]);

  const visibleFilmstripAssets = useMemo(() => {
    if (!filmstripUnusedOnly) return filmstripAssets;
    return filmstripAssets.filter((a) => !usedAssetIds.has(a.id));
  }, [filmstripAssets, filmstripUnusedOnly, usedAssetIds]);

  const handleCreateCalendar = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newTitle.trim();
    if (!trimmed) return;
    setCreating(true);
    setError(null);
    try {
      const created = await printStudioApi.createCalendar({
        title: trimmed,
        year: newYear,
        start_month: newStartMonth,
        format_preset: newFormat,
        vendor_profile: newVendor,
        theme: newTheme,
        week_start: newWeekStart,
        holidays_country: newCountry,
        include_liturgical: newLiturgical,
        custom_events: [],
      });
      setCreateOpen(false);
      setNewTitle('');
      syncCalendar(created);
      setSelectedSlot('cover');
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setCreating(false);
    }
  };

  const handleDeleteCalendar = async (id: number) => {
    setBusy(true);
    setError(null);
    try {
      await printStudioApi.deleteCalendar(id);
      setConfirmingDeleteId(null);
      setCalendars((prev) => prev.filter((c) => c.id !== id));
      if (activeCalendar?.id === id) {
        setActiveCalendar(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const patchActiveCalendar = async (patch: Parameters<typeof printStudioApi.updateCalendar>[1]) => {
    if (!activeCalendar) return;
    setBusy(true);
    setError(null);
    try {
      const updated = await printStudioApi.updateCalendar(activeCalendar.id, patch);
      syncCalendar(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleAssignPhotoToSlot = async (target: 'cover' | number, assetId: number | null) => {
    if (!activeCalendar) return;
    if (target === 'cover') {
      await patchActiveCalendar({ cover_asset_id: assetId });
    } else {
      const nextMonths = normalizedMonths.map((m, idx) =>
        idx === target ? { ...m, asset_id: assetId } : m,
      );
      await patchActiveCalendar({ months: nextMonths });
    }
  };

  const handleSaveSlotFramingAndCaption = async (
    nextCropX = focalX,
    nextCropY = focalY,
    nextZoom = zoom,
    nextCaption = captionDraft,
    nextTitle = titleDraft,
  ) => {
    if (!activeCalendar) return;
    if (selectedSlot === 'cover') {
      await patchActiveCalendar({
        cover_title: nextTitle.trim() || null,
        cover_caption: nextCaption.trim() || null,
        cover_crop_x: Number(nextCropX.toFixed(3)),
        cover_crop_y: Number(nextCropY.toFixed(3)),
        cover_zoom: Number(nextZoom.toFixed(2)),
      });
    } else {
      const nextMonths = normalizedMonths.map((m, idx) =>
        idx === selectedSlot
          ? {
              ...m,
              title: nextTitle.trim() || null,
              caption: nextCaption.trim() || null,
              crop_x: Number(nextCropX.toFixed(3)),
              crop_y: Number(nextCropY.toFixed(3)),
              zoom: Number(nextZoom.toFixed(2)),
            }
          : m,
      );
      await patchActiveCalendar({ months: nextMonths });
    }
  };

  const handleAddCustomEvent = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeCalendar) return;
    const label = eventLabel.trim();
    if (!label) return;
    const originParsed = eventOriginYear.trim() ? Number(eventOriginYear.trim()) : null;
    const nextEvent: CalendarCustomEvent = {
      month: Math.min(12, Math.max(1, Math.trunc(eventMonth))),
      day: Math.min(31, Math.max(1, Math.trunc(eventDay))),
      label,
      kind: eventKind,
      origin_year: originParsed && Number.isFinite(originParsed) ? originParsed : null,
    };
    const nextEvents = [...(activeCalendar.custom_events ?? []), nextEvent];
    await patchActiveCalendar({ custom_events: nextEvents });
    setEventLabel('');
    setEventOriginYear('');
  };

  const handleRemoveCustomEvent = async (index: number) => {
    if (!activeCalendar) return;
    const nextEvents = (activeCalendar.custom_events ?? []).filter((_, idx) => idx !== index);
    await patchActiveCalendar({ custom_events: nextEvents });
  };

  const handleCuratorApplied = async (
    _response: PrintCurateResponse,
    effectivePicks: PrintCuratePick[],
  ) => {
    if (!activeCalendar) return;

    // Cache rationales & runner-ups so users can continue swapping directly on the calendar canvas
    const nextRunnerUps: Record<string, PrintCurateRunnerUp[]> = {};
    const nextRationales: Record<string, string> = {};
    for (const p of effectivePicks) {
      nextRunnerUps[p.slot_key] = p.runner_ups ?? [];
      if (p.rationale) nextRationales[p.slot_key] = p.rationale;
    }
    setSlotRunnerUps(nextRunnerUps);
    setSlotRationales(nextRationales);

    // Reload calendar from backend and merge any swapped picks cleanly
    const refreshed = await printStudioApi.getCalendar(activeCalendar.id);
    const refreshedMonths = normalizeCalendarMonths(refreshed);
    let nextCoverId = refreshed.cover_asset_id;
    let needsPatch = false;

    const coverPick = effectivePicks.find((p) => p.slot_key === 'cover');
    if (coverPick && coverPick.asset_id !== refreshed.cover_asset_id) {
      nextCoverId = coverPick.asset_id;
      needsPatch = true;
    }

    const updatedMonths = refreshedMonths.map((slot) => {
      const match =
        effectivePicks.find(
          (p) =>
            p.slot_key === `month_${slot.month}` ||
            (p.month === slot.month && (p.year == null || p.year === slot.year)),
        ) ?? null;
      if (!match) return slot;
      if (match.asset_id !== slot.asset_id) {
        needsPatch = true;
      }
      return {
        ...slot,
        asset_id: match.asset_id,
        title: match.title ?? slot.title,
        caption: match.caption ?? slot.caption,
        rationale: match.rationale || slot.rationale,
        runner_ups: match.runner_ups ?? slot.runner_ups ?? [],
      };
    });

    if (needsPatch) {
      const patched = await printStudioApi.updateCalendar(activeCalendar.id, {
        cover_asset_id: nextCoverId,
        months: updatedMonths,
      });
      syncCalendar(patched);
    } else {
      syncCalendar({
        ...refreshed,
        months: updatedMonths,
      });
    }
  };

  const handleSwapActiveRunnerUp = async (runnerUp: PrintCurateRunnerUp) => {
    if (!activeCalendar) return;
    const slotKey =
      selectedSlot === 'cover'
        ? 'cover'
        : activeMonthSlot
          ? `month_${activeMonthSlot.month}`
          : null;
    if (!slotKey) return;

    const currentAssetId =
      selectedSlot === 'cover'
        ? activeCalendar.cover_asset_id
        : activeMonthSlot?.asset_id ?? null;

    // Update runner-up chips locally so user can toggle back
    setSlotRunnerUps((prev) => {
      const existing =
        prev[slotKey] ??
        (selectedSlot === 'cover'
          ? activeCalendar.cover_runner_ups ?? []
          : activeMonthSlot?.runner_ups ?? []);
      const filtered = existing.filter((ru) => ru.asset_id !== runnerUp.asset_id);
      const next =
        currentAssetId != null
          ? [
              {
                asset_id: currentAssetId,
                score: 0.85,
                rationale: slotRationales[slotKey] || 'Previous selection',
              },
              ...filtered,
            ]
          : filtered;
      return { ...prev, [slotKey]: next };
    });
    if (runnerUp.rationale) {
      setSlotRationales((prev) => ({ ...prev, [slotKey]: runnerUp.rationale }));
    }
    await handleAssignPhotoToSlot(selectedSlot, runnerUp.asset_id);
  };

  const handleExport = async (format: 'pdf' | 'jpeg_zip') => {
    if (!activeCalendar) return;
    setExportingFormat(format);
    setError(null);
    try {
      const res = await printStudioApi.exportCalendar(activeCalendar.id, {
        format,
        dpi: 300,
      });
      setExportResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setExportingFormat(null);
    }
  };

  // ============================================================================
  // ACTIVE CALENDAR STUDIO WORKSPACE
  // ============================================================================
  if (activeCalendar) {
    const presetMeta =
      FORMAT_PRESETS.find((f) => f.id === activeCalendar.format_preset) ?? FORMAT_PRESETS[0]!;
    const themeMeta =
      CALENDAR_THEMES.find((t) => t.id === activeCalendar.theme) ?? CALENDAR_THEMES[0]!;
    const includeLiturgical = isLiturgicalEnabled(activeCalendar);
    const countryCode = normalizeCountryCode(activeCalendar.holidays_country);

    const activeAssetId =
      selectedSlot === 'cover'
        ? activeCalendar.cover_asset_id
        : activeMonthSlot?.asset_id ?? null;

    const activeSlotKey =
      selectedSlot === 'cover'
        ? 'cover'
        : activeMonthSlot
          ? `month_${activeMonthSlot.month}`
          : 'cover';

    const activeRunnerUps =
      slotRunnerUps[activeSlotKey] ??
      (selectedSlot === 'cover'
        ? activeCalendar.cover_runner_ups ?? []
        : activeMonthSlot?.runner_ups ?? []);

    const activeRationale =
      slotRationales[activeSlotKey] ??
      (selectedSlot === 'cover'
        ? activeCalendar.cover_rationale ?? null
        : activeMonthSlot?.rationale ?? null);

    // Build day-indexed holiday & milestone lookup for the selected month
    const monthHolidaysByDay = new Map<number, CalendarHolidayOut[]>();
    const monthEventsByDay = new Map<number, Array<{ label: string; kind?: string }>>();
    const monthGridCells = activeMonthSlot
      ? buildMonthGridCells(activeMonthSlot.year, activeMonthSlot.month, activeCalendar.week_start)
      : [];

    if (activeMonthSlot) {
      const prefix = `${activeMonthSlot.year}-${String(activeMonthSlot.month).padStart(2, '0')}-`;
      for (const h of holidays) {
        if (h.date.startsWith(prefix)) {
          const dayNum = Number(h.date.slice(8, 10));
          if (Number.isInteger(dayNum) && dayNum >= 1 && dayNum <= 31) {
            const list = monthHolidaysByDay.get(dayNum) ?? [];
            list.push(h);
            monthHolidaysByDay.set(dayNum, list);
          }
        }
      }
      for (const ev of activeCalendar.custom_events ?? []) {
        if (ev.month === activeMonthSlot.month) {
          const list = monthEventsByDay.get(ev.day) ?? [];
          list.push({
            label: formatCustomEventLabel(ev, activeMonthSlot.year),
            kind: ev.kind,
          });
          monthEventsByDay.set(ev.day, list);
        }
      }
    }

    const activePhotoSrc =
      activeAssetId != null
        ? failedLoupeIds.has(activeAssetId)
          ? printProxyUrl(activeAssetId, 'grid_640')
          : printProxyUrl(activeAssetId, 'loupe_2560')
        : null;

    const weekdays =
      activeCalendar.week_start === 'monday' ? WEEKDAYS_MONDAY : WEEKDAYS_SUNDAY;

    return (
      <div
        data-testid="calendar-studio-workspace"
        className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
      >
        {/* Top Studio Toolbar */}
        <header className="shrink-0 px-3 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/80 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              data-testid="calendar-back-btn"
              onClick={() => {
                setActiveCalendar(null);
                setExportResult(null);
              }}
              className="inline-flex items-center gap-1 px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>All Calendars</span>
            </button>
            <h2 className="text-sm font-semibold truncate">{activeCalendar.title}</h2>
            <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
              {activeCalendar.year} · {presetMeta.label}
            </span>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <button
              type="button"
              data-testid="calendar-ai-autofill-btn"
              onClick={() => setCuratorOpen(true)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius font-medium"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>AI Auto-Fill Calendar</span>
            </button>

            <button
              type="button"
              data-testid="calendar-export-pdf-btn"
              disabled={exportingFormat !== null}
              onClick={() => void handleExport('pdf')}
              className="inline-flex items-center gap-1.5 px-3 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
            >
              <FileDown className="w-3.5 h-3.5" />
              <span>
                {exportingFormat === 'pdf' ? 'Exporting PDF…' : 'Export 300-DPI Print PDF'}
              </span>
            </button>

            <button
              type="button"
              data-testid="calendar-export-zip-btn"
              disabled={exportingFormat !== null}
              onClick={() => void handleExport('jpeg_zip')}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius"
            >
              <FileArchive className="w-3.5 h-3.5" />
              <span>
                {exportingFormat === 'jpeg_zip' ? 'Exporting ZIP…' : 'Export Spread JPEGs (.zip)'}
              </span>
            </button>
          </div>
        </header>

        {error && (
          <div
            role="alert"
            data-testid="calendar-error-banner"
            className="shrink-0 px-4 py-2 border-b border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/12 text-xs text-[var(--mm-danger)] flex items-center gap-2"
          >
            <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* Export Result Banner */}
        {exportResult && (
          <div
            data-testid="calendar-export-result"
            className="shrink-0 px-4 py-2 border-b border-[var(--mm-success)]/40 bg-[var(--mm-success)]/12 text-xs text-[var(--mm-success)] flex items-center justify-between gap-3"
          >
            <span className="font-mono-tabular truncate">
              Exported {exportResult.page_count} page(s) ({(exportResult.byte_size / 1024).toFixed(1)}{' '}
              KB) · {exportResult.filename}
            </span>
            <a
              href={exportResult.download_url}
              download={exportResult.filename}
              data-testid="calendar-export-download-link"
              className="inline-flex items-center gap-1 px-2.5 py-1 bg-[var(--mm-success)] text-[#11121a] font-semibold mm-radius shrink-0"
            >
              <Download className="w-3.5 h-3.5" />
              <span>Download {exportResult.format === 'jpeg_zip' ? 'ZIP' : 'PDF'}</span>
            </a>
          </div>
        )}

        {/* Main 3-Zone Workspace */}
        <div className="flex-1 flex min-h-0 overflow-hidden">
          {/* Left Rail: Cover + 12 Months Selector */}
          <aside className="w-48 shrink-0 border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/50 overflow-y-auto p-2 space-y-1.5 text-xs">
            <div className="px-1.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
              Cover &amp; 12 Months
            </div>
            <button
              type="button"
              data-testid="calendar-month-tab-cover"
              onClick={() => setSelectedSlot('cover')}
              onDragOver={(e) => {
                e.preventDefault();
                setDragOverTarget('rail-cover');
              }}
              onDragLeave={() => setDragOverTarget(null)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOverTarget(null);
                const droppedId = extractDraggedAssetId(e);
                if (droppedId) void handleAssignPhotoToSlot('cover', droppedId);
              }}
              className={`w-full p-1.5 border mm-radius flex items-center gap-2 text-left transition-colors ${
                dragOverTarget === 'rail-cover'
                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20'
                  : selectedSlot === 'cover'
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                    : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
              }`}
            >
              <div className="w-9 h-7 rounded-sm overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] shrink-0 flex items-center justify-center">
                {activeCalendar.cover_asset_id ? (
                  <img
                    src={printProxyUrl(activeCalendar.cover_asset_id, 'micro_320')}
                    alt="Cover thumbnail"
                    className="w-full h-full object-cover"
                  />
                ) : (
                  <ImagePlus className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] opacity-50" />
                )}
              </div>
              <div className="min-w-0 flex-1">
                <div className="font-semibold text-[11px] truncate">Cover</div>
                <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                  {activeCalendar.year}
                </div>
              </div>
            </button>

            {normalizedMonths.map((m, idx) => {
              const isSelected = selectedSlot === idx;
              const railKey = `rail-month-${idx}`;
              return (
                <button
                  key={`${m.year}-${m.month}`}
                  type="button"
                  data-testid={`calendar-month-tab-${m.month}`}
                  onClick={() => setSelectedSlot(idx)}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragOverTarget(railKey);
                  }}
                  onDragLeave={() => setDragOverTarget(null)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragOverTarget(null);
                    const droppedId = extractDraggedAssetId(e);
                    if (droppedId) void handleAssignPhotoToSlot(idx, droppedId);
                  }}
                  className={`w-full p-1.5 border mm-radius flex items-center gap-2 text-left transition-colors ${
                    dragOverTarget === railKey
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/20'
                      : isSelected
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                        : 'border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/60 hover:border-[var(--mm-fg-muted)]'
                  }`}
                >
                  <div className="w-9 h-7 rounded-sm overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] shrink-0 flex items-center justify-center">
                    {m.asset_id ? (
                      <img
                        src={printProxyUrl(m.asset_id, 'micro_320')}
                        alt={`${MONTH_SHORT[m.month - 1]} thumbnail`}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <ImagePlus className="w-3.5 h-3.5 text-[var(--mm-fg-muted)] opacity-50" />
                    )}
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="font-semibold text-[11px] truncate">
                      {MONTH_NAMES[m.month - 1]}
                    </div>
                    <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                      {m.year}
                    </div>
                  </div>
                </button>
              );
            })}
          </aside>

          {/* Center Interactive Spread Canvas */}
          <div className="flex-1 flex flex-col min-w-0 min-h-0 overflow-hidden">
            <div className="flex-1 overflow-y-auto p-4 space-y-4">
              {/* Live Rendered Calendar Page */}
              <div
                data-testid="calendar-spread-canvas"
                style={{
                  backgroundColor: themeMeta.pageBg,
                  color: themeMeta.pageText,
                  borderColor: themeMeta.borderColor,
                }}
                className="w-full max-w-3xl mx-auto border mm-radius shadow-2xl overflow-hidden transition-colors"
              >
                {/* Top Photo Preview Frame (True Physical Aspect Ratio + Drag-and-Drop) */}
                <div
                  data-testid="calendar-photo-dropzone"
                  style={{ aspectRatio: presetMeta.aspectRatio }}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragOverTarget('canvas-photo');
                  }}
                  onDragLeave={() => setDragOverTarget(null)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragOverTarget(null);
                    const droppedId = extractDraggedAssetId(e);
                    if (droppedId) void handleAssignPhotoToSlot(selectedSlot, droppedId);
                  }}
                  className={`relative w-full overflow-hidden flex items-center justify-center border-b transition-all ${
                    dragOverTarget === 'canvas-photo'
                      ? 'ring-2 ring-[var(--mm-accent)] ring-inset bg-[var(--mm-accent)]/15'
                      : 'bg-black/15'
                  }`}
                >
                  {activePhotoSrc && activeAssetId != null ? (
                    <img
                      src={activePhotoSrc}
                      alt={
                        selectedSlot === 'cover'
                          ? `${activeCalendar.title} cover photo`
                          : `${MONTH_NAMES[(activeMonthSlot?.month ?? 1) - 1]} photo`
                      }
                      data-testid="calendar-active-photo-img"
                      onError={() => {
                        setFailedLoupeIds((prev) => {
                          if (prev.has(activeAssetId)) return prev;
                          const next = new Set(prev);
                          next.add(activeAssetId);
                          return next;
                        });
                      }}
                      style={{
                        objectPosition: `${(focalX * 100).toFixed(1)}% ${(focalY * 100).toFixed(1)}%`,
                        transform: zoom > 1 ? `scale(${zoom})` : undefined,
                        transformOrigin: `${(focalX * 100).toFixed(1)}% ${(focalY * 100).toFixed(1)}%`,
                      }}
                      className="w-full h-full object-cover select-none transition-transform duration-150"
                    />
                  ) : (
                    <div className="flex flex-col items-center gap-1.5 text-xs opacity-70 p-6 text-center">
                      <ImagePlus className="w-7 h-7" />
                      <span className="font-medium">
                        Drag a photo from the filmstrip below or click one to assign
                      </span>
                      <span className="text-[11px] font-mono-tabular opacity-75">
                        {presetMeta.dimensionsLabel}
                      </span>
                    </div>
                  )}

                  {activeAssetId != null && (
                    <button
                      type="button"
                      onClick={() => void handleAssignPhotoToSlot(selectedSlot, null)}
                      title="Remove photo from this spread"
                      aria-label="Clear spread photo"
                      className="absolute top-2.5 right-2.5 p-1.5 rounded bg-black/65 text-white hover:bg-black/85"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  )}

                  {/* Cover Title Overlay */}
                  {selectedSlot === 'cover' && (
                    <div className="absolute inset-x-0 bottom-0 p-5 bg-gradient-to-t from-black/75 via-black/35 to-transparent text-white">
                      <div className="text-2xl font-bold tracking-tight">
                        {titleDraft || activeCalendar.title}
                      </div>
                      <div className="text-xs font-mono-tabular opacity-85 mt-0.5">
                        {activeCalendar.start_month === 1
                          ? `${activeCalendar.year}`
                          : `${MONTH_SHORT[activeCalendar.start_month - 1]} ${activeCalendar.year} – ${MONTH_SHORT[(activeCalendar.start_month + 10) % 12]} ${activeCalendar.year + 1}`}
                        {captionDraft ? ` · ${captionDraft}` : ''}
                      </div>
                    </div>
                  )}
                </div>

                {/* Bottom Half: Live Monthly Calendar Grid (when viewing a month) */}
                {activeMonthSlot ? (
                  <div className="p-4 space-y-2.5" data-testid="calendar-month-grid">
                    <div className="flex items-baseline justify-between gap-2">
                      <div className="flex items-baseline gap-2">
                        <h3 className="text-lg font-semibold tracking-tight">
                          {MONTH_NAMES[activeMonthSlot.month - 1]}
                        </h3>
                        <span
                          className="text-sm font-mono-tabular"
                          style={{ color: themeMeta.mutedText }}
                        >
                          {activeMonthSlot.year}
                        </span>
                      </div>
                      {captionDraft && (
                        <span
                          className="text-xs italic truncate max-w-[60%]"
                          style={{ color: themeMeta.mutedText }}
                        >
                          {captionDraft}
                        </span>
                      )}
                    </div>

                    {/* Weekday Header Row */}
                    <div className="grid grid-cols-7 gap-1 text-[10px] font-semibold uppercase tracking-wider text-center">
                      {weekdays.map((wd) => (
                        <div
                          key={wd}
                          data-testid={`calendar-weekday-${wd}`}
                          style={{ color: themeMeta.mutedText }}
                          className="py-1"
                        >
                          {wd}
                        </div>
                      ))}
                    </div>

                    {/* Day Cells */}
                    <div className="grid grid-cols-7 gap-1">
                      {monthGridCells.map((dayNum, cellIdx) => {
                        if (dayNum === null) {
                          return (
                            <div
                              key={`blank-${cellIdx}`}
                              className="min-h-[54px] rounded-sm opacity-25"
                              style={{ borderColor: themeMeta.borderColor }}
                            />
                          );
                        }
                        const dayHolidays = monthHolidaysByDay.get(dayNum) ?? [];
                        const dayEvents = monthEventsByDay.get(dayNum) ?? [];
                        return (
                          <div
                            key={`day-${dayNum}`}
                            data-testid={`calendar-day-cell-${dayNum}`}
                            style={{
                              backgroundColor: themeMeta.cellBg,
                              borderColor: themeMeta.borderColor,
                            }}
                            className="min-h-[54px] p-1 border rounded-sm flex flex-col gap-0.5 text-[10px]"
                          >
                            <span className="font-mono-tabular font-semibold leading-none">
                              {dayNum}
                            </span>
                            {dayHolidays.map((h, hi) => {
                              const isLit = h.kind === 'liturgical';
                              return (
                                <span
                                  key={`h-${hi}-${h.name}`}
                                  title={h.name}
                                  style={{
                                    backgroundColor: isLit
                                      ? themeMeta.liturgicalBg
                                      : themeMeta.holidayBg,
                                    color: isLit ? themeMeta.liturgicalText : themeMeta.holidayText,
                                  }}
                                  className="px-1 py-0.2 rounded-xs text-[9px] leading-tight truncate font-medium"
                                >
                                  {h.is_holy_day ? '✦ ' : ''}
                                  {h.name}
                                </span>
                              );
                            })}
                            {dayEvents.map((ev, ei) => (
                              <span
                                key={`ev-${ei}-${ev.label}`}
                                title={ev.label}
                                style={{
                                  backgroundColor: themeMeta.eventBg,
                                  color: themeMeta.eventText,
                                }}
                                className="px-1 py-0.2 rounded-xs text-[9px] leading-tight truncate font-semibold"
                              >
                                {ev.label}
                              </span>
                            ))}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : (
                  <div className="p-3 text-center text-xs" style={{ color: themeMeta.mutedText }}>
                    Cover Spread · Select any month on the left to inspect holidays, birthdays &amp;
                    monthly calendar grids.
                  </div>
                )}
              </div>

              {/* Per-Month Focal-Point Pan/Zoom, Caption & Runner-Up Swaps */}
              <div className="w-full max-w-3xl mx-auto p-3 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/65 mm-radius space-y-3 text-xs">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <label className="space-y-1">
                    <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      {selectedSlot === 'cover' ? 'Cover Subtitle / Caption' : 'Month Caption'}
                    </span>
                    <input
                      type="text"
                      aria-label="Spread caption"
                      data-testid="calendar-caption-input"
                      value={captionDraft}
                      onChange={(e) => setCaptionDraft(e.target.value)}
                      onBlur={() => void handleSaveSlotFramingAndCaption()}
                      placeholder="Add a caption or location note…"
                      className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </label>

                  {/* Focal-Point Pan & Zoom Sliders */}
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between">
                      <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                        <Move className="w-3 h-3" />
                        <span>Focal Point &amp; Zoom</span>
                      </span>
                      <button
                        type="button"
                        onClick={() => {
                          setFocalX(0.5);
                          setFocalY(0.5);
                          setZoom(1);
                          void handleSaveSlotFramingAndCaption(0.5, 0.5, 1);
                        }}
                        className="inline-flex items-center gap-1 text-[10px] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                      >
                        <RotateCcw className="w-2.5 h-2.5" />
                        <span>Reset</span>
                      </button>
                    </div>
                    <div className="grid grid-cols-3 gap-2">
                      <label className="space-y-0.5">
                        <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          Pan X {Math.round(focalX * 100)}%
                        </span>
                        <input
                          type="range"
                          aria-label="Focal X"
                          data-testid="calendar-focal-x"
                          min={0}
                          max={1}
                          step={0.02}
                          value={focalX}
                          onChange={(e) => setFocalX(Number(e.target.value))}
                          onMouseUp={() => void handleSaveSlotFramingAndCaption()}
                          onTouchEnd={() => void handleSaveSlotFramingAndCaption()}
                          onKeyUp={() => void handleSaveSlotFramingAndCaption()}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>
                      <label className="space-y-0.5">
                        <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          Pan Y {Math.round(focalY * 100)}%
                        </span>
                        <input
                          type="range"
                          aria-label="Focal Y"
                          data-testid="calendar-focal-y"
                          min={0}
                          max={1}
                          step={0.02}
                          value={focalY}
                          onChange={(e) => setFocalY(Number(e.target.value))}
                          onMouseUp={() => void handleSaveSlotFramingAndCaption()}
                          onTouchEnd={() => void handleSaveSlotFramingAndCaption()}
                          onKeyUp={() => void handleSaveSlotFramingAndCaption()}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>
                      <label className="space-y-0.5">
                        <span className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                          Zoom {zoom.toFixed(2)}×
                        </span>
                        <input
                          type="range"
                          aria-label="Zoom"
                          data-testid="calendar-zoom-slider"
                          min={1}
                          max={2.5}
                          step={0.05}
                          value={zoom}
                          onChange={(e) => setZoom(Number(e.target.value))}
                          onMouseUp={() => void handleSaveSlotFramingAndCaption()}
                          onTouchEnd={() => void handleSaveSlotFramingAndCaption()}
                          onKeyUp={() => void handleSaveSlotFramingAndCaption()}
                          className="w-full accent-[var(--mm-accent)]"
                        />
                      </label>
                    </div>
                  </div>
                </div>

                {/* AI Rationale & Runner-Up Swap Chips */}
                {(activeRationale || activeRunnerUps.length > 0) && (
                  <div className="pt-2 border-t border-[var(--mm-border)]/70 space-y-2">
                    {activeRationale && (
                      <div className="flex items-start gap-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                        <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0 mt-0.5" />
                        <span>
                          <strong className="text-[var(--mm-fg)]">AI Note:</strong>{' '}
                          {activeRationale}
                        </span>
                      </div>
                    )}
                    {activeRunnerUps.length > 0 && (
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                          <ArrowLeftRight className="w-3 h-3" />
                          <span>Swap with Runner-Up:</span>
                        </span>
                        {activeRunnerUps.map((ru) => (
                          <button
                            key={ru.asset_id}
                            type="button"
                            data-testid={`calendar-runnerup-${ru.asset_id}`}
                            onClick={() => void handleSwapActiveRunnerUp(ru)}
                            title={ru.rationale}
                            className="inline-flex items-center gap-1.5 pl-1 pr-2 py-0.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius text-[10px]"
                          >
                            <img
                              src={printProxyUrl(ru.asset_id, 'micro_320')}
                              alt={`Runner-up #${ru.asset_id}`}
                              className="w-6 h-6 rounded-sm object-cover"
                            />
                            <span className="font-mono-tabular">#{ru.asset_id}</span>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>

            {/* Bottom Photo Filmstrip Tray (Drag & Drop + Unused Only) */}
            <div
              data-testid="calendar-filmstrip-tray"
              className="shrink-0 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 px-3 py-2 space-y-2 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Photo Filmstrip ({visibleFilmstripAssets.length})
                  </span>
                  <span className="text-[10px] text-[var(--mm-fg-muted)] hidden sm:inline">
                    Drag onto photo frame or click to assign
                  </span>
                </div>

                <div className="flex items-center gap-2">
                  <div className="relative">
                    <Search className="w-3 h-3 text-[var(--mm-fg-muted)] absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="text"
                      value={filmstripQuery}
                      onChange={(e) => setFilmstripQuery(e.target.value)}
                      placeholder="Filter photos…"
                      aria-label="Filter calendar filmstrip photos"
                      className="h-6 pl-6 pr-2 w-36 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[11px]"
                    />
                  </div>
                  <label className="inline-flex items-center gap-1.5 text-[11px] cursor-pointer text-[var(--mm-fg-muted)]">
                    <input
                      type="checkbox"
                      data-testid="calendar-filmstrip-unused-only"
                      checked={filmstripUnusedOnly}
                      onChange={(e) => setFilmstripUnusedOnly(e.target.checked)}
                      className="accent-[var(--mm-accent)]"
                    />
                    <span>Unused Only</span>
                  </label>
                </div>
              </div>

              <div className="flex items-center gap-1.5 overflow-x-auto pb-1">
                {loadingFilmstrip && filmstripAssets.length === 0 ? (
                  <span className="text-[11px] text-[var(--mm-fg-muted)] py-2">
                    Loading library photos…
                  </span>
                ) : visibleFilmstripAssets.length === 0 ? (
                  <span className="text-[11px] text-[var(--mm-fg-muted)] py-2">
                    No matching photos.
                  </span>
                ) : (
                  <>
                    {visibleFilmstripAssets.map((asset) => {
                      const isUsed = usedAssetIds.has(asset.id);
                      return (
                        <button
                          key={asset.id}
                          type="button"
                          draggable
                          data-testid={`calendar-filmstrip-asset-${asset.id}`}
                          onDragStart={(e) => {
                            e.dataTransfer.setData(ASSET_DRAG_MIME, String(asset.id));
                            e.dataTransfer.setData('text/plain', String(asset.id));
                            e.dataTransfer.effectAllowed = 'copy';
                          }}
                          onClick={() => void handleAssignPhotoToSlot(selectedSlot, asset.id)}
                          title={`Click or drag ${asset.filename}`}
                          className={`relative w-14 h-14 shrink-0 rounded overflow-hidden border transition-all ${
                            isUsed
                              ? 'border-[var(--mm-success)]/70 opacity-75'
                              : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]'
                          }`}
                        >
                          <img
                            src={asset.micro_url || printProxyUrl(asset.id, 'micro_320')}
                            alt={asset.filename}
                            className="w-full h-full object-cover"
                          />
                          {isUsed && (
                            <span className="absolute bottom-0 inset-x-0 bg-black/70 text-[8px] font-semibold text-[var(--mm-success)] text-center py-0.2">
                              USED
                            </span>
                          )}
                        </button>
                      );
                    })}
                    {filmstripNextCursor && (
                      <button
                        type="button"
                        onClick={() =>
                          void fetchFilmstrip({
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
            </div>
          </div>

          {/* Right Inspector: Calendar Settings + Holidays & Family Milestones */}
          <aside className="w-72 shrink-0 border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 overflow-y-auto p-3 space-y-4 text-xs">
            {/* Format, Vendor, Theme & Dates */}
            <section className="space-y-2.5">
              <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                Calendar Specs &amp; Theme
              </div>

              <div className="grid grid-cols-2 gap-2">
                <label className="space-y-1">
                  <span className="text-[10px] text-[var(--mm-fg-muted)] block">Start Year</span>
                  <input
                    type="number"
                    aria-label="Calendar start year"
                    data-testid="calendar-year-input"
                    min={2020}
                    max={2040}
                    value={activeCalendar.year}
                    onChange={(e) => {
                      const val = Number(e.target.value);
                      if (val >= 2020 && val <= 2040) {
                        void patchActiveCalendar({ year: val });
                      }
                    }}
                    className="w-full h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  />
                </label>

                <label className="space-y-1">
                  <span className="text-[10px] text-[var(--mm-fg-muted)] block">Start Month</span>
                  <select
                    aria-label="Calendar start month"
                    data-testid="calendar-start-month-select"
                    value={activeCalendar.start_month}
                    onChange={(e) =>
                      void patchActiveCalendar({ start_month: Number(e.target.value) })
                    }
                    className="w-full h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    {MONTH_NAMES.map((name, i) => (
                      <option key={name} value={i + 1}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <label className="block space-y-1">
                <span className="text-[10px] text-[var(--mm-fg-muted)]">Format Preset</span>
                <select
                  aria-label="Format preset"
                  data-testid="calendar-format-select"
                  value={activeCalendar.format_preset}
                  onChange={(e) =>
                    void patchActiveCalendar({
                      format_preset: e.target.value as CalendarFormatPreset,
                    })
                  }
                  className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {FORMAT_PRESETS.map((fp) => (
                    <option key={fp.id} value={fp.id}>
                      {fp.label}
                    </option>
                  ))}
                </select>
              </label>

              <div className="grid grid-cols-2 gap-2">
                <label className="space-y-1">
                  <span className="text-[10px] text-[var(--mm-fg-muted)] block">Print Vendor</span>
                  <select
                    aria-label="Calendar vendor profile"
                    data-testid="calendar-vendor-select"
                    value={activeCalendar.vendor_profile}
                    onChange={(e) =>
                      void patchActiveCalendar({
                        vendor_profile: e.target.value as CalendarVendorProfile,
                      })
                    }
                    className="w-full h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    {VENDOR_PROFILES.map((vp) => (
                      <option key={vp.id} value={vp.id}>
                        {vp.label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="space-y-1">
                  <span className="text-[10px] text-[var(--mm-fg-muted)] block">Week Starts</span>
                  <select
                    aria-label="Week start day"
                    data-testid="calendar-week-start-select"
                    value={activeCalendar.week_start}
                    onChange={(e) =>
                      void patchActiveCalendar({
                        week_start: e.target.value as CalendarWeekStart,
                      })
                    }
                    className="w-full h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    <option value="sunday">Sunday</option>
                    <option value="monday">Monday</option>
                  </select>
                </label>
              </div>

              <label className="block space-y-1">
                <span className="text-[10px] text-[var(--mm-fg-muted)]">Visual Theme</span>
                <select
                  aria-label="Calendar theme"
                  data-testid="calendar-theme-select"
                  value={activeCalendar.theme}
                  onChange={(e) =>
                    void patchActiveCalendar({ theme: e.target.value as CalendarTheme })
                  }
                  className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {CALENDAR_THEMES.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.label}
                    </option>
                  ))}
                </select>
              </label>
            </section>

            {/* Holidays Panel */}
            <section className="pt-3 border-t border-[var(--mm-border)] space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Holidays &amp; Liturgical
                </span>
                <span
                  data-testid="calendar-holiday-count"
                  className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]"
                >
                  {loadingHolidays ? 'Loading…' : `${holidays.length} dates`}
                </span>
              </div>

              <label className="block space-y-1">
                <span className="text-[10px] text-[var(--mm-fg-muted)]">Holiday Country</span>
                <select
                  aria-label="Holiday country"
                  data-testid="calendar-holiday-country-select"
                  value={countryCode}
                  onChange={(e) =>
                    void patchActiveCalendar({
                      holidays_country: e.target.value,
                      include_liturgical: includeLiturgical,
                    })
                  }
                  className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  <option value="US">United States (US)</option>
                  <option value="none">None</option>
                  <option value="UK">United Kingdom (UK)</option>
                  <option value="CA">Canada (CA)</option>
                </select>
              </label>

              <label className="flex items-start gap-2 cursor-pointer p-2 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius">
                <input
                  type="checkbox"
                  data-testid="calendar-liturgical-toggle"
                  checked={includeLiturgical}
                  onChange={(e) =>
                    void patchActiveCalendar({
                      holidays_country: countryCode,
                      include_liturgical: e.target.checked,
                    })
                  }
                  className="accent-[var(--mm-accent)] mt-0.5"
                />
                <span className="text-[11px] leading-snug">
                  <strong className="block text-[var(--mm-fg)]">
                    Include Catholic Liturgical Calendar
                  </strong>
                  <span className="text-[10px] text-[var(--mm-fg-muted)]">
                    Solemnities, Holy Days, Easter, Pentecost &amp; Advent
                  </span>
                </span>
              </label>
            </section>

            {/* Family Birthdays & Anniversaries Editor */}
            <section className="pt-3 border-t border-[var(--mm-border)] space-y-2.5">
              <div className="flex items-center gap-1.5 text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                <Cake className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Family Birthdays &amp; Anniversaries</span>
              </div>

              <form onSubmit={(e) => void handleAddCustomEvent(e)} className="space-y-2">
                <div className="grid grid-cols-3 gap-1.5">
                  <select
                    aria-label="Milestone month"
                    data-testid="milestone-month-select"
                    value={eventMonth}
                    onChange={(e) => setEventMonth(Number(e.target.value))}
                    className="col-span-2 h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    {MONTH_NAMES.map((name, i) => (
                      <option key={name} value={i + 1}>
                        {name}
                      </option>
                    ))}
                  </select>
                  <input
                    type="number"
                    aria-label="Milestone day"
                    data-testid="milestone-day-input"
                    min={1}
                    max={31}
                    value={eventDay}
                    onChange={(e) => setEventDay(Number(e.target.value))}
                    className="h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  />
                </div>

                <input
                  type="text"
                  aria-label="Milestone label"
                  data-testid="milestone-label-input"
                  value={eventLabel}
                  onChange={(e) => setEventLabel(e.target.value)}
                  placeholder="e.g. Evie's Birthday"
                  className="w-full h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />

                <div className="grid grid-cols-2 gap-1.5">
                  <input
                    type="number"
                    aria-label="Milestone start year"
                    data-testid="milestone-origin-year-input"
                    min={1900}
                    max={2040}
                    value={eventOriginYear}
                    onChange={(e) => setEventOriginYear(e.target.value)}
                    placeholder="Start year (opt.)"
                    className="h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  />
                  <select
                    aria-label="Milestone kind"
                    value={eventKind}
                    onChange={(e) =>
                      setEventKind(e.target.value as 'birthday' | 'anniversary' | 'milestone')
                    }
                    className="h-7 px-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                  >
                    <option value="birthday">Birthday</option>
                    <option value="anniversary">Anniversary</option>
                    <option value="milestone">Milestone</option>
                  </select>
                </div>

                <button
                  type="submit"
                  data-testid="calendar-add-event-btn"
                  disabled={busy || !eventLabel.trim()}
                  className="w-full h-7 inline-flex items-center justify-center gap-1 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-45 mm-radius font-medium"
                >
                  <Plus className="w-3.5 h-3.5" />
                  <span>Add Milestone</span>
                </button>
              </form>

              {(activeCalendar.custom_events ?? []).length > 0 && (
                <ul className="space-y-1.5" data-testid="calendar-custom-events-list">
                  {(activeCalendar.custom_events ?? []).map((ev, idx) => {
                    const displayYear =
                      ev.month < activeCalendar.start_month
                        ? activeCalendar.year + 1
                        : activeCalendar.year;
                    const formatted = formatCustomEventLabel(ev, displayYear);
                    return (
                      <li
                        key={`${ev.month}-${ev.day}-${ev.label}-${idx}`}
                        className="px-2 py-1.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/75 mm-radius flex items-center justify-between gap-2"
                      >
                        <div className="min-w-0">
                          <div className="font-medium text-[11px] truncate">{formatted}</div>
                          <div className="text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                            {MONTH_SHORT[ev.month - 1]} {ev.day}
                            {ev.origin_year ? ` · since ${ev.origin_year}` : ''}
                          </div>
                        </div>
                        <button
                          type="button"
                          data-testid={`calendar-remove-event-${idx}`}
                          aria-label={`Remove ${ev.label}`}
                          onClick={() => void handleRemoveCustomEvent(idx)}
                          className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] shrink-0"
                        >
                          <Trash2 className="w-3 h-3" />
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          </aside>
        </div>

        {/* AI Print Curator Modal */}
        <PrintCuratorModal
          open={curatorOpen}
          mode="calendar"
          projectId={activeCalendar.id}
          projectTitle={activeCalendar.title}
          collections={collections}
          defaultYear={activeCalendar.year - 1}
          includeLiturgical={includeLiturgical}
          cloudProvider={cloudProvider}
          onClose={() => setCuratorOpen(false)}
          onApplied={handleCuratorApplied}
        />
      </div>
    );
  }

  // ============================================================================
  // CALENDARS OVERVIEW
  // ============================================================================
  return (
    <div
      data-testid="calendar-builder-overview"
      className="flex flex-col flex-1 min-h-0 w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
    >
      <div className="shrink-0 px-4 py-2.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/40 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-xs text-[var(--mm-fg-muted)]">
          <CalendarIcon className="w-4 h-4 text-[var(--mm-accent)]" />
          <span className="font-semibold text-[var(--mm-fg)]">Printable Photo Calendars</span>
          <span className="font-mono-tabular">{calendars.length}</span>
        </div>

        <button
          type="button"
          data-testid="new-calendar-btn"
          onClick={() => setCreateOpen(true)}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
        >
          <Plus className="w-3.5 h-3.5" />
          <span>New Photo Calendar</span>
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        {error && (
          <div
            role="alert"
            className="mb-3 p-3 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-xs text-[var(--mm-danger)] mm-radius"
          >
            {error}
          </div>
        )}

        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading photo calendars…
          </div>
        ) : calendars.length === 0 ? (
          <div className="max-w-md mx-auto mt-10 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-3">
            <CalendarIcon className="w-8 h-8 mx-auto text-[var(--mm-accent)] opacity-75" />
            <p className="text-sm font-medium">No photo calendars yet</p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Create 300-DPI wall or desk calendars with seasonal AI auto-fill, US &amp; Catholic
              liturgical holidays, and automatic family birthday ages.
            </p>
            <button
              type="button"
              onClick={() => setCreateOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Create Photo Calendar</span>
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            {calendars.map((cal) => {
              const isConfirming = confirmingDeleteId === cal.id;
              const filledMonths = (cal.months ?? []).filter((m) => m.asset_id != null).length;
              const presetLabel =
                FORMAT_PRESETS.find((p) => p.id === cal.format_preset)?.label ?? cal.format_preset;
              return (
                <div
                  key={cal.id}
                  data-testid={`calendar-card-${cal.id}`}
                  onClick={() => void openCalendar(cal.id)}
                  className="group border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden cursor-pointer transition-colors"
                >
                  <div className="aspect-[16/10] bg-[var(--mm-bg)] relative flex items-center justify-center overflow-hidden">
                    {cal.cover_asset_id ? (
                      <img
                        src={printProxyUrl(cal.cover_asset_id, 'grid_640')}
                        alt={cal.title}
                        className="w-full h-full object-cover group-hover:scale-[1.02] transition-transform"
                      />
                    ) : (
                      <CalendarIcon className="w-8 h-8 text-[var(--mm-fg-muted)] opacity-40" />
                    )}
                    <span className="absolute top-2 left-2 px-2 py-0.5 text-[10px] font-mono-tabular font-semibold rounded bg-black/75 text-white">
                      {cal.year}
                    </span>
                  </div>

                  <div className="p-3.5 space-y-2">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 space-y-1">
                        <h3 className="text-sm font-semibold truncate">{cal.title}</h3>
                        <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                          {presetLabel} · {filledMonths}/12 months
                        </div>
                      </div>
                      {!isConfirming && (
                        <button
                          type="button"
                          aria-label={`Delete ${cal.title}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            setConfirmingDeleteId(cal.id);
                          }}
                          className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      )}
                    </div>

                    {isConfirming && (
                      <div
                        data-testid={`calendar-delete-confirm-${cal.id}`}
                        onClick={(e) => e.stopPropagation()}
                        className="pt-2 border-t border-[var(--mm-danger)]/35 flex items-center justify-between gap-2 text-xs"
                      >
                        <span className="text-[11px] text-[var(--mm-danger)]">
                          Delete calendar?
                        </span>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setConfirmingDeleteId(null)}
                            className="px-2 py-1 text-[11px] border border-[var(--mm-border)] text-[var(--mm-fg-muted)] mm-radius"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            data-testid={`calendar-confirm-delete-${cal.id}`}
                            onClick={() => void handleDeleteCalendar(cal.id)}
                            className="px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-danger)] text-[#11121a] mm-radius"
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

      {/* Create New Photo Calendar Dialog */}
      <Dialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        ariaLabel="New Photo Calendar"
        testId="create-calendar-modal"
        className="w-full max-w-md border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] shadow-2xl mm-radius overflow-hidden text-xs"
      >
        <form onSubmit={(e) => void handleCreateCalendar(e)}>
          <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <CalendarIcon className="w-4 h-4 text-[var(--mm-accent)]" />
              <span>New Photo Calendar</span>
            </div>
            <button
              type="button"
              onClick={() => setCreateOpen(false)}
              aria-label="Close new calendar modal"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className="p-4 space-y-3">
            <label className="block space-y-1">
              <span className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                Calendar Title
              </span>
              <input
                type="text"
                required
                aria-label="Calendar title"
                data-testid="new-calendar-title-input"
                value={newTitle}
                onChange={(e) => setNewTitle(e.target.value)}
                placeholder={`e.g. Family Wall Calendar ${defaultNextYear}`}
                className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
              />
            </label>

            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Year</span>
                <input
                  type="number"
                  aria-label="Start year"
                  min={2020}
                  max={2040}
                  value={newYear}
                  onChange={(e) => setNewYear(Number(e.target.value))}
                  className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                />
              </label>

              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Start Month
                </span>
                <select
                  aria-label="Start month"
                  value={newStartMonth}
                  onChange={(e) => setNewStartMonth(Number(e.target.value))}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {MONTH_NAMES.map((name, i) => (
                    <option key={name} value={i + 1}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Format
                </span>
                <select
                  aria-label="New calendar format"
                  value={newFormat}
                  onChange={(e) => setNewFormat(e.target.value as CalendarFormatPreset)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {FORMAT_PRESETS.map((fp) => (
                    <option key={fp.id} value={fp.id}>
                      {fp.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Vendor Profile
                </span>
                <select
                  aria-label="New calendar vendor"
                  value={newVendor}
                  onChange={(e) => setNewVendor(e.target.value as CalendarVendorProfile)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {VENDOR_PROFILES.map((vp) => (
                    <option key={vp.id} value={vp.id}>
                      {vp.label}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">Theme</span>
                <select
                  aria-label="New calendar theme"
                  value={newTheme}
                  onChange={(e) => setNewTheme(e.target.value as CalendarTheme)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  {CALENDAR_THEMES.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Week Starts
                </span>
                <select
                  aria-label="New calendar week start"
                  value={newWeekStart}
                  onChange={(e) => setNewWeekStart(e.target.value as CalendarWeekStart)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  <option value="sunday">Sunday</option>
                  <option value="monday">Monday</option>
                </select>
              </label>
            </div>

            <div className="grid grid-cols-2 gap-2 items-center">
              <label className="space-y-1">
                <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                  Holidays
                </span>
                <select
                  aria-label="New calendar holidays"
                  value={newCountry}
                  onChange={(e) => setNewCountry(e.target.value)}
                  className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                >
                  <option value="US">US Civic Holidays</option>
                  <option value="none">None</option>
                </select>
              </label>

              <label className="inline-flex items-center gap-1.5 pt-4 cursor-pointer">
                <input
                  type="checkbox"
                  checked={newLiturgical}
                  onChange={(e) => setNewLiturgical(e.target.checked)}
                  className="accent-[var(--mm-accent)]"
                />
                <span className="text-[11px]">Catholic Liturgical</span>
              </label>
            </div>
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
              data-testid="create-calendar-submit-btn"
              disabled={creating || !newTitle.trim()}
              className="px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius disabled:opacity-40"
            >
              {creating ? 'Creating…' : 'Create Calendar'}
            </button>
          </div>
        </form>
      </Dialog>
    </div>
  );
}
