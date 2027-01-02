import { apiRequest } from './client';
import type { PhotoBookDetailOut } from './types';

// ============================================================================
// Printable Photo Calendars & AI Print Studio Curator Types
// ============================================================================

export type CalendarFormatPreset =
  | 'wall_11x17'
  | 'wall_12x12'
  | 'wall_8.5x11'
  | 'wall_a4'
  | 'desk_8x6';

export type CalendarVendorProfile = 'blurb' | 'saal' | 'whitewall' | 'generic';

export type CalendarTheme = 'editorial_paper' | 'classic_minimal' | 'dark_gallery';

export type CalendarWeekStart = 'sunday' | 'monday';

export type PrintCurateEngine = 'local' | 'cloud';

export interface PrintCurateRunnerUp {
  asset_id: number;
  score: number;
  rationale: string;
}

export interface PrintCuratePick {
  slot_key: string;
  month?: number | null;
  year?: number | null;
  spread_index?: number | null;
  template?: string | null;
  title?: string;
  caption?: string;
  asset_id: number;
  rationale: string;
  score: number;
  runner_ups: PrintCurateRunnerUp[];
}

export interface PrintCurateRequest {
  prompt?: string;
  engine?: PrintCurateEngine;
  target_spreads?: number;
  collection_id?: number | null;
  folder_path?: string | null;
  library_id?: number | null;
  year?: number | null;
  person_ids?: number[];
  min_rating?: number | null;
  exclude_clutter?: boolean;
  exclude_blinks?: boolean;
  exclude_scans?: boolean;
  include_liturgical?: boolean;
  apply?: boolean;
  pseudonymize_people?: boolean;
  selected_overrides?: Record<string, number>;
}

export interface PrintCurateResponse {
  engine_used: PrintCurateEngine;
  model_name: string;
  candidate_count: number;
  applied: boolean;
  title_suggestion: string;
  narrative_summary: string;
  picks: PrintCuratePick[];
}

export interface CalendarHolidayOut {
  date: string; // YYYY-MM-DD
  name: string;
  kind: 'civic' | 'liturgical' | string;
  is_holy_day?: boolean;
}

export interface CalendarHolidayPreviewResponse {
  year: number;
  holidays: CalendarHolidayOut[];
}

export interface CalendarCustomEvent {
  month: number; // 1..12
  day: number; // 1..31
  label: string;
  kind?: 'birthday' | 'anniversary' | 'milestone' | string;
  origin_year?: number | null;
  color?: string | null;
}

export interface CalendarMonthSlot {
  month: number; // 1..12
  year: number;
  asset_id: number | null;
  title?: string | null;
  caption?: string | null;
  crop_x?: number;
  crop_y?: number;
  zoom?: number;
  rationale?: string | null;
  runner_ups?: PrintCurateRunnerUp[];
}

export interface CalendarProjectOut {
  id: number;
  title: string;
  year: number;
  start_month: number;
  format_preset: CalendarFormatPreset | string;
  vendor_profile: CalendarVendorProfile | string;
  theme: CalendarTheme | string;
  week_start: CalendarWeekStart;
  holidays_country: string;
  include_liturgical?: boolean;
  custom_events: CalendarCustomEvent[];
  cover_asset_id: number | null;
  cover_title?: string | null;
  cover_caption?: string | null;
  cover_crop_x?: number;
  cover_crop_y?: number;
  cover_zoom?: number;
  cover_rationale?: string | null;
  cover_runner_ups?: PrintCurateRunnerUp[];
  months: CalendarMonthSlot[];
  created_at: string;
  updated_at: string;
}

export interface CalendarListResponse {
  items: CalendarProjectOut[];
}

export interface CalendarCreateRequest {
  title: string;
  year: number;
  start_month?: number;
  format_preset?: CalendarFormatPreset | string;
  vendor_profile?: CalendarVendorProfile | string;
  theme?: CalendarTheme | string;
  week_start?: CalendarWeekStart;
  holidays_country?: string;
  include_liturgical?: boolean;
  custom_events?: CalendarCustomEvent[];
  cover_asset_id?: number | null;
  cover_title?: string | null;
  cover_caption?: string | null;
  cover_crop_x?: number;
  cover_crop_y?: number;
  cover_zoom?: number;
  months?: CalendarMonthSlot[];
}

export type CalendarUpdateRequest = Partial<CalendarCreateRequest>;

export interface CalendarExportRequest {
  format: 'pdf' | 'jpeg_zip';
  dpi?: number;
}

export interface CalendarExportResult {
  calendar_id: number;
  format: 'pdf' | 'jpeg_zip' | string;
  filename: string;
  output_path: string;
  download_url: string;
  page_count: number;
  byte_size: number;
}

export interface CreateCalendarFromShareRequest {
  title?: string;
  year?: number;
  start_month?: number;
}

export interface CreateBookFromShareRequest {
  title?: string;
  include_guest_notes?: boolean;
}

export interface ShareGuestNoteOut {
  id: number;
  share_link_id: number;
  asset_id: number;
  guest_name: string;
  note_text: string;
  created_at: string;
  filename?: string | null;
}

export interface ShareNotesResponse {
  link_id: number;
  pick_goal_count: number | null;
  notes: ShareGuestNoteOut[];
}

// ============================================================================
// Pure Print Studio Helpers
// ============================================================================

export function printProxyUrl(
  assetId: number,
  tier: 'micro_320' | 'grid_640' | 'loupe_2560' = 'grid_640',
): string {
  return `/media/proxy/${encodeURIComponent(String(assetId))}/${tier}`;
}

export function formatOrdinal(n: number): string {
  const abs = Math.abs(Math.trunc(n));
  const mod100 = abs % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${abs}th`;
  switch (abs % 10) {
    case 1:
      return `${abs}st`;
    case 2:
      return `${abs}nd`;
    case 3:
      return `${abs}rd`;
    default:
      return `${abs}th`;
  }
}

/**
 * Formats a family birthday / anniversary custom event with automatic turning age
 * when `origin_year` is set (e.g., `origin_year: 2015`, `year: 2027`,
 * `label: "Evie's Birthday"` -> `"Evie's 12th Birthday"`).
 */
export function formatCustomEventLabel(
  event: Pick<CalendarCustomEvent, 'label' | 'origin_year'>,
  calendarYear: number,
): string {
  const base = event.label.trim();
  if (!base) return '';
  if (event.origin_year == null || !Number.isFinite(event.origin_year)) {
    return base;
  }
  const diff = Math.trunc(calendarYear - event.origin_year);
  if (diff <= 0) return base;
  const ord = formatOrdinal(diff);
  if (/\b\d+(st|nd|rd|th)\b/i.test(base)) {
    return base;
  }
  if (/\b(birthday|anniversary)\b/i.test(base)) {
    return base.replace(/\b(birthday|anniversary)\b/i, `${ord} $1`);
  }
  return `${base} (${ord})`;
}

/**
 * Build the 12 sequential (year, month) entries for a calendar starting at (year, startMonth).
 */
export function buildCalendarMonthSequence(
  startYear: number,
  startMonth: number,
): Array<{ year: number; month: number }> {
  const safeStart = Math.min(12, Math.max(1, Math.trunc(startMonth || 1)));
  const out: Array<{ year: number; month: number }> = [];
  for (let i = 0; i < 12; i += 1) {
    const zeroIdx = safeStart - 1 + i;
    const yearOffset = Math.floor(zeroIdx / 12);
    const month = (zeroIdx % 12) + 1;
    out.push({ year: startYear + yearOffset, month });
  }
  return out;
}

/**
 * Normalize focal-point pan (`crop_x`, `crop_y`) & `zoom` into a `crop_json` payload
 * compatible with both `compute_effective_dpi` and `book_exporter._apply_slot_crop_and_fit`.
 */
export function buildSlotCropJson(
  cropX: number,
  cropY: number,
  zoom: number,
): Record<string, number> {
  const cx = Math.min(1, Math.max(0, Number.isFinite(cropX) ? cropX : 0.5));
  const cy = Math.min(1, Math.max(0, Number.isFinite(cropY) ? cropY : 0.5));
  const z = Math.min(3, Math.max(1, Number.isFinite(zoom) ? zoom : 1));
  const w = Number((1 / z).toFixed(4));
  const h = Number((1 / z).toFixed(4));
  const x = Number(Math.min(1 - w, Math.max(0, cx - w / 2)).toFixed(4));
  const y = Number(Math.min(1 - h, Math.max(0, cy - h / 2)).toFixed(4));
  return {
    crop_x: Number(cx.toFixed(4)),
    crop_y: Number(cy.toFixed(4)),
    zoom: Number(z.toFixed(3)),
    x,
    y,
    w,
    h,
  };
}

export function parseSlotCropJson(cropJson: Record<string, unknown> | null | undefined): {
  crop_x: number;
  crop_y: number;
  zoom: number;
} {
  if (!cropJson || typeof cropJson !== 'object') {
    return { crop_x: 0.5, crop_y: 0.5, zoom: 1 };
  }
  const num = (v: unknown): number | null =>
    typeof v === 'number' && Number.isFinite(v) ? v : null;

  const explicitZoom = num(cropJson.zoom);
  const wVal = num(cropJson.w) ?? num(cropJson.crop_w);
  const zoom =
    explicitZoom !== null
      ? Math.min(3, Math.max(1, explicitZoom))
      : wVal !== null && wVal > 0 && wVal <= 1
        ? Math.min(3, Math.max(1, 1 / wVal))
        : 1;

  const explicitX = num(cropJson.crop_x);
  const explicitY = num(cropJson.crop_y);
  const xVal = num(cropJson.x);
  const yVal = num(cropJson.y);
  const hVal = num(cropJson.h) ?? num(cropJson.crop_h) ?? wVal;

  const crop_x =
    explicitX !== null
      ? Math.min(1, Math.max(0, explicitX))
      : xVal !== null && wVal !== null
        ? Math.min(1, Math.max(0, xVal + wVal / 2))
        : 0.5;
  const crop_y =
    explicitY !== null
      ? Math.min(1, Math.max(0, explicitY))
      : yVal !== null && hVal !== null
        ? Math.min(1, Math.max(0, yVal + hVal / 2))
        : 0.5;

  return { crop_x, crop_y, zoom };
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') {
      search.set(k, String(v));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : '';
}

// ============================================================================
// Print Studio API Client
// ============================================================================

export const printStudioApi = {
  // Calendars CRUD
  async listCalendars(): Promise<CalendarListResponse> {
    return apiRequest<CalendarListResponse>('/api/calendars');
  },

  async createCalendar(payload: CalendarCreateRequest): Promise<CalendarProjectOut> {
    return apiRequest<CalendarProjectOut>('/api/calendars', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async getCalendar(id: number): Promise<CalendarProjectOut> {
    return apiRequest<CalendarProjectOut>(`/api/calendars/${encodeURIComponent(String(id))}`);
  },

  async updateCalendar(id: number, payload: CalendarUpdateRequest): Promise<CalendarProjectOut> {
    return apiRequest<CalendarProjectOut>(`/api/calendars/${encodeURIComponent(String(id))}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    });
  },

  async deleteCalendar(id: number): Promise<{ deleted: boolean }> {
    return apiRequest<{ deleted: boolean }>(`/api/calendars/${encodeURIComponent(String(id))}`, {
      method: 'DELETE',
    });
  },

  // Holiday Preview (US Civic + optional Catholic Liturgical)
  async previewHolidays(params: {
    year: number;
    holidays_country?: string;
    include_liturgical?: boolean;
  }): Promise<CalendarHolidayPreviewResponse> {
    const qs = buildQuery({
      year: params.year,
      holidays_country: params.holidays_country ?? 'US',
      include_liturgical: params.include_liturgical ?? false,
    });
    return apiRequest<CalendarHolidayPreviewResponse>(`/api/calendars/holidays/preview${qs}`);
  },

  // Calendar AI Curator & Print Export
  async curateCalendar(id: number, payload: PrintCurateRequest): Promise<PrintCurateResponse> {
    return apiRequest<PrintCurateResponse>(
      `/api/calendars/${encodeURIComponent(String(id))}/curate`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async exportCalendar(id: number, payload: CalendarExportRequest): Promise<CalendarExportResult> {
    return apiRequest<CalendarExportResult>(
      `/api/calendars/${encodeURIComponent(String(id))}/export`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async createCalendarFromShare(
    linkId: number,
    payload: CreateCalendarFromShareRequest = {},
  ): Promise<CalendarProjectOut> {
    return apiRequest<CalendarProjectOut>(
      `/api/calendars/from-share/${encodeURIComponent(String(linkId))}`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  // Photo Book AI Curator & Share Proofing Loop
  async curateBook(bookId: number, payload: PrintCurateRequest): Promise<PrintCurateResponse> {
    return apiRequest<PrintCurateResponse>(
      `/api/books/${encodeURIComponent(String(bookId))}/curate`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async createBookFromShare(
    linkId: number,
    payload: CreateBookFromShareRequest = {},
  ): Promise<PhotoBookDetailOut> {
    return apiRequest<PhotoBookDetailOut>(
      `/api/books/from-share/${encodeURIComponent(String(linkId))}`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async getShareNotes(linkId: number): Promise<ShareNotesResponse> {
    return apiRequest<ShareNotesResponse>(
      `/api/share/links/${encodeURIComponent(String(linkId))}/notes`,
    );
  },
};
