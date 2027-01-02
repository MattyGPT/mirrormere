import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import {
  buildCalendarMonthSequence,
  buildSlotCropJson,
  formatCustomEventLabel,
  parseSlotCropJson,
  printStudioApi,
  type CalendarProjectOut,
  type PrintCurateResponse,
} from '../../api/printStudio';
import * as sharingApiModule from '../../api/sharing';
import type { AssetSummary, PhotoBookDetailOut } from '../../api/types';
import { PrintCuratorModal } from '../../components/PrintCuratorModal';
import { CalendarBuilderView } from '../CalendarBuilderView';
import { PhotoBookView } from '../PhotoBookView';
import { SharedLinksView } from '../SharedLinksView';

vi.mock('../../api/sharing', async () => {
  const actual = await vi.importActual<typeof import('../../api/sharing')>('../../api/sharing');
  return {
    ...actual,
    listShareLinks: vi.fn(),
    getShareLinkFavorites: vi.fn(),
    revokeShareLink: vi.fn(),
    syncShareLinkEdge: vi.fn(),
  };
});

const mockedListShareLinks = vi.mocked(sharingApiModule.listShareLinks);
const mockedGetShareLinkFavorites = vi.mocked(sharingApiModule.getShareLinkFavorites);

function makeAsset(id: number, overrides: Partial<AssetSummary> = {}): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2026/Family/IMG_${id}.JPG`,
    filename: `IMG_${id}.JPG`,
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2026-06-15T14:00:00Z',
    rating: 5,
    flag: 'pick',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Boulder, CO',
    scene_summary: 'Sunny mountain hike',
    blurhash_or_color: '#1a1b26',
    micro_url: `/media/proxy/${id}/micro_320`,
    grid_url: `/media/proxy/${id}/grid_640`,
    ...overrides,
  };
}

function makeSampleCalendar(overrides: Partial<CalendarProjectOut> = {}): CalendarProjectOut {
  return {
    id: 41,
    title: 'Garland Family 2027',
    year: 2027,
    start_month: 1,
    format_preset: 'wall_11x17',
    vendor_profile: 'blurb',
    theme: 'editorial_paper',
    week_start: 'sunday',
    holidays_country: 'US',
    include_liturgical: false,
    custom_events: [],
    cover_asset_id: 101,
    cover_title: 'Garland Family 2027',
    cover_caption: 'Year of adventures',
    cover_crop_x: 0.5,
    cover_crop_y: 0.5,
    cover_zoom: 1,
    months: Array.from({ length: 12 }, (_, idx) => ({
      month: idx + 1,
      year: 2027,
      asset_id: idx === 0 ? 102 : null,
      title: null,
      caption: idx === 0 ? 'Winter snow in the Rockies' : null,
      crop_x: 0.5,
      crop_y: 0.5,
      zoom: 1,
      rationale: null,
      runner_ups: [],
    })),
    created_at: '2026-12-28T10:00:00Z',
    updated_at: '2026-12-28T10:00:00Z',
    ...overrides,
  };
}

const SAMPLE_BOOK: PhotoBookDetailOut = {
  id: 77,
  title: 'Colorado Seasons',
  subtitle: 'Family moments',
  page_width_mm: 280,
  page_height_mm: 216,
  bleed_mm: 3,
  min_print_dpi: 240,
  source_collection_id: null,
  narrative_arc_summary: 'Four seasons in the foothills.',
  spread_count: 1,
  slot_count: 1,
  dpi_warning_count: 0,
  cover_url: '/media/proxy/201/grid_640',
  created_at: '2026-12-28T12:00:00Z',
  updated_at: '2026-12-28T12:00:00Z',
  spreads: [
    {
      id: 771,
      book_id: 77,
      spread_index: 0,
      template: '2up_asymmetric',
      chapter_title: 'Spring Hike',
      caption: 'Morning trailhead',
      dominant_palette: ['#1a1b26', '#7aa2f7'],
      has_dpi_warning: false,
      slots: [
        {
          id: 7701,
          spread_id: 771,
          slot_index: 0,
          asset_id: 201,
          variant_id: null,
          crop_json: null,
          caption: 'Trail start',
          micro_url: '/media/proxy/201/micro_320',
          grid_url: '/media/proxy/201/grid_640',
          variant_url: null,
          source_width: 6000,
          source_height: 4000,
          effective_dpi: 340,
          dpi_warning: false,
          filename: 'IMG_201.JPG',
        },
      ],
    },
  ],
};

function makeDataTransfer(initial: Record<string, string> = {}) {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    effectAllowed: 'copy',
    setData: (type: string, val: string) => store.set(type, val),
    getData: (type: string) => store.get(type) ?? '',
  };
}

describe('Print Studio Helpers, AI Curator, Calendar Builder, Photo Book Overhaul & Share Proofing Loop', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('formats turning ages/anniversaries, rolling 12-month sequences, and focal-point crop JSON accurately', () => {
    expect(
      formatCustomEventLabel({ label: "Evie's Birthday", origin_year: 2015 }, 2027),
    ).toBe("Evie's 12th Birthday");
    expect(
      formatCustomEventLabel({ label: "Sam's Birthday", origin_year: 2026 }, 2027),
    ).toBe("Sam's 1st Birthday");
    expect(
      formatCustomEventLabel({ label: "Mom & Dad's Anniversary", origin_year: 2006 }, 2027),
    ).toBe("Mom & Dad's 21st Anniversary");
    expect(formatCustomEventLabel({ label: 'Family Reunion', origin_year: null }, 2027)).toBe(
      'Family Reunion',
    );

    const seq = buildCalendarMonthSequence(2027, 10);
    expect(seq).toHaveLength(12);
    expect(seq[0]).toEqual({ year: 2027, month: 10 });
    expect(seq[2]).toEqual({ year: 2027, month: 12 });
    expect(seq[3]).toEqual({ year: 2028, month: 1 });
    expect(seq[11]).toEqual({ year: 2028, month: 9 });

    const crop = buildSlotCropJson(0.25, 0.75, 2.0);
    expect(crop.crop_x).toBe(0.25);
    expect(crop.crop_y).toBe(0.75);
    expect(crop.zoom).toBe(2);
    expect(crop.w).toBe(0.5);
    expect(crop.h).toBe(0.5);
    expect(crop.x).toBe(0);
    expect(crop.y).toBe(0.5);
    expect(parseSlotCropJson(crop)).toEqual({ crop_x: 0.25, crop_y: 0.75, zoom: 2 });
  });

  it('PrintCuratorModal supports Local vs Cloud engines, starter chips, Preview -> Runner-Up Swap -> Apply', async () => {
    const previewRes: PrintCurateResponse = {
      engine_used: 'cloud',
      model_name: 'gemini-2.5-pro',
      candidate_count: 148,
      applied: false,
      title_suggestion: 'Year in Review 2026',
      narrative_summary: 'Crisp candid family highlights across all four seasons.',
      picks: [
        {
          slot_key: 'spread_0_slot_0',
          spread_index: 0,
          template: '1up_full_bleed',
          title: 'Autumn Peak',
          caption: 'Golden aspen grove',
          asset_id: 301,
          rationale: 'High sharpness (0.94), warm golden-hour palette, zero blinks.',
          score: 0.96,
          runner_ups: [
            {
              asset_id: 302,
              score: 0.91,
              rationale: 'Candid laughter with clean foreground framing.',
            },
          ],
        },
      ],
    };

    const curateBookSpy = vi
      .spyOn(printStudioApi, 'curateBook')
      .mockResolvedValueOnce(previewRes)
      .mockResolvedValueOnce({ ...previewRes, applied: true });

    const onApplied = vi.fn();
    const onClose = vi.fn();

    render(
      <PrintCuratorModal
        open={true}
        mode="book"
        projectId={77}
        projectTitle="Colorado Seasons"
        cloudProvider="gemini"
        onClose={onClose}
        onApplied={onApplied}
      />,
    );

    // Switch to Cloud AI Director & click a 1-click starter prompt chip
    fireEvent.click(screen.getByTestId('curator-engine-cloud'));
    expect(screen.getByTestId('curator-pseudonymize-checkbox')).toBeChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Seasonal Outdoor Adventures' }));
    expect(screen.getByTestId('curator-prompt-input')).toHaveValue('Seasonal Outdoor Adventures');

    // Step 1 -> Generate Preview (apply: false)
    fireEvent.click(screen.getByTestId('curator-generate-preview-btn'));
    await waitFor(() => {
      expect(curateBookSpy).toHaveBeenCalledWith(
        77,
        expect.objectContaining({
          prompt: 'Seasonal Outdoor Adventures',
          engine: 'cloud',
          apply: false,
          pseudonymize_people: true,
          exclude_clutter: true,
          exclude_blinks: true,
          exclude_scans: true,
        }),
      );
    });

    // Step 2 -> Rationale badge & 1-click Swap with Runner-Up (#302 replaces #301)
    expect(await screen.findByTestId('curator-preview-step')).toBeInTheDocument();
    expect(screen.getByTestId('curator-rationale-spread_0_slot_0')).toHaveTextContent(
      'Why this shot?',
    );
    expect(screen.getByTestId('curator-rationale-spread_0_slot_0')).toHaveTextContent(
      'High sharpness (0.94)',
    );

    fireEvent.click(screen.getByTestId('curator-swap-spread_0_slot_0-302'));
    expect(screen.getByTestId('curator-swapped-badge-spread_0_slot_0')).toHaveTextContent(
      'Swapped',
    );
    expect(screen.getByTestId('curator-pick-spread_0_slot_0')).toHaveTextContent('#302');

    // Apply -> sends apply: true and hands swapped asset #302 to onApplied
    fireEvent.click(screen.getByTestId('curator-apply-btn'));
    await waitFor(() => {
      expect(curateBookSpy).toHaveBeenNthCalledWith(
        2,
        77,
        expect.objectContaining({
          apply: true,
          selected_overrides: { spread_0_slot_0: 302 },
        }),
      );
      expect(onApplied).toHaveBeenCalledWith(
        expect.objectContaining({ applied: true }),
        expect.arrayContaining([
          expect.objectContaining({
            slot_key: 'spread_0_slot_0',
            asset_id: 302,
          }),
        ]),
      );
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('CalendarBuilderView renders live holidays (US + Catholic Liturgical toggle), turning-age family milestones, drag-and-drop filmstrip, AI auto-fill, and PDF/ZIP exports', async () => {
    const initialCal = makeSampleCalendar();
    vi.spyOn(printStudioApi, 'listCalendars').mockResolvedValue({ items: [initialCal] });
    vi.spyOn(printStudioApi, 'getCalendar').mockResolvedValue(initialCal);
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [makeAsset(101), makeAsset(102), makeAsset(103)],
      next_cursor: null,
      total_count: 3,
    });

    const previewHolidaysSpy = vi
      .spyOn(printStudioApi, 'previewHolidays')
      .mockImplementation(async ({ include_liturgical }) => ({
        year: 2027,
        holidays: include_liturgical
          ? [
              { date: '2027-01-01', name: "New Year's Day", kind: 'civic', is_holy_day: false },
              {
                date: '2027-01-06',
                name: 'Epiphany of the Lord',
                kind: 'liturgical',
                is_holy_day: true,
              },
            ]
          : [{ date: '2027-01-01', name: "New Year's Day", kind: 'civic', is_holy_day: false }],
      }));

    let currentCal = initialCal;
    const updateCalendarSpy = vi
      .spyOn(printStudioApi, 'updateCalendar')
      .mockImplementation(async (_id, patch) => {
        currentCal = {
          ...currentCal,
          ...patch,
          custom_events: patch.custom_events ?? currentCal.custom_events,
          months: patch.months ?? currentCal.months,
        };
        return currentCal;
      });

    const exportCalendarSpy = vi
      .spyOn(printStudioApi, 'exportCalendar')
      .mockResolvedValueOnce({
        calendar_id: 41,
        format: 'pdf',
        filename: 'garland_2027.pdf',
        output_path: '/var/lib/mirrormere/exports/calendars/41/garland_2027.pdf',
        download_url: '/api/calendars/41/exports/garland_2027.pdf',
        page_count: 13,
        byte_size: 4_200_000,
      })
      .mockResolvedValueOnce({
        calendar_id: 41,
        format: 'jpeg_zip',
        filename: 'garland_2027_spreads.zip',
        output_path: '/var/lib/mirrormere/exports/calendars/41/garland_2027_spreads.zip',
        download_url: '/api/calendars/41/exports/garland_2027_spreads.zip',
        page_count: 13,
        byte_size: 9_800_000,
      });

    render(<CalendarBuilderView />);

    // Open calendar from overview
    fireEvent.click(await screen.findByTestId('calendar-card-41'));
    expect(await screen.findByTestId('calendar-studio-workspace')).toBeInTheDocument();

    // Select January to view the live monthly grid + loupe_2560 photo
    fireEvent.click(screen.getByTestId('calendar-month-tab-1'));
    const photoImg = screen.getByTestId('calendar-active-photo-img');
    expect(photoImg).toHaveAttribute('src', '/media/proxy/102/loupe_2560');

    // Verify fallback from loupe_2560 -> grid_640 on image error
    fireEvent.error(photoImg);
    expect(screen.getByTestId('calendar-active-photo-img')).toHaveAttribute(
      'src',
      '/media/proxy/102/grid_640',
    );

    // Civic holiday appears in Jan 1 cell
    await waitFor(() => {
      expect(screen.getByTestId('calendar-day-cell-1')).toHaveTextContent("New Year's Day");
    });

    // Enable Catholic Liturgical Calendar -> Epiphany appears on Jan 6
    fireEvent.click(screen.getByTestId('calendar-liturgical-toggle'));
    await waitFor(() => {
      expect(previewHolidaysSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          year: 2027,
          holidays_country: 'US',
          include_liturgical: true,
        }),
      );
      expect(screen.getByTestId('calendar-day-cell-6')).toHaveTextContent('Epiphany of the Lord');
    });

    // Add Family Birthday with origin_year=2015 -> renders "Evie's 12th Birthday" on Jan 14!
    fireEvent.change(screen.getByTestId('milestone-month-select'), { target: { value: '1' } });
    fireEvent.change(screen.getByTestId('milestone-day-input'), { target: { value: '14' } });
    fireEvent.change(screen.getByTestId('milestone-label-input'), {
      target: { value: "Evie's Birthday" },
    });
    fireEvent.change(screen.getByTestId('milestone-origin-year-input'), {
      target: { value: '2015' },
    });
    fireEvent.click(screen.getByTestId('calendar-add-event-btn'));

    await waitFor(() => {
      expect(updateCalendarSpy).toHaveBeenCalledWith(
        41,
        expect.objectContaining({
          custom_events: [
            expect.objectContaining({
              month: 1,
              day: 14,
              label: "Evie's Birthday",
              origin_year: 2015,
            }),
          ],
        }),
      );
      expect(screen.getByTestId('calendar-day-cell-14')).toHaveTextContent("Evie's 12th Birthday");
    });

    // Filmstrip Unused Only filter hides #101 (cover) & #102 (Jan), keeping #103 -> drag-drop #103 onto canvas!
    expect(await screen.findByTestId('calendar-filmstrip-asset-103')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('calendar-filmstrip-unused-only'));
    expect(screen.queryByTestId('calendar-filmstrip-asset-101')).not.toBeInTheDocument();
    expect(screen.queryByTestId('calendar-filmstrip-asset-102')).not.toBeInTheDocument();
    expect(screen.getByTestId('calendar-filmstrip-asset-103')).toBeInTheDocument();

    const dt = makeDataTransfer({ 'application/x-mirrormere-asset-id': '103' });
    fireEvent.drop(screen.getByTestId('calendar-photo-dropzone'), { dataTransfer: dt });
    await waitFor(() => {
      expect(updateCalendarSpy).toHaveBeenLastCalledWith(
        41,
        expect.objectContaining({
          months: expect.arrayContaining([
            expect.objectContaining({ month: 1, asset_id: 103 }),
          ]),
        }),
      );
    });

    // Export 300-DPI Print PDF & Spread JPEGs (.zip)
    fireEvent.click(screen.getByTestId('calendar-export-pdf-btn'));
    await waitFor(() => {
      expect(exportCalendarSpy).toHaveBeenCalledWith(41, { format: 'pdf', dpi: 300 });
      expect(screen.getByTestId('calendar-export-download-link')).toHaveAttribute(
        'href',
        '/api/calendars/41/exports/garland_2027.pdf',
      );
    });

    fireEvent.click(screen.getByTestId('calendar-export-zip-btn'));
    await waitFor(() => {
      expect(exportCalendarSpy).toHaveBeenCalledWith(41, { format: 'jpeg_zip', dpi: 300 });
      expect(screen.getByTestId('calendar-export-download-link')).toHaveAttribute(
        'href',
        '/api/calendars/41/exports/garland_2027_spreads.zip',
      );
    });
  });

  it('PhotoBookView switches to Photo Calendars mode, renders physical aspect-ratio canvas with loupe_2560, bleed/trim guides, focal crop, drag-drop filmstrip, and AI curator', async () => {
    vi.spyOn(apiClient, 'getBooks').mockResolvedValue({ items: [SAMPLE_BOOK] });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getBook').mockResolvedValue(SAMPLE_BOOK);
    vi.spyOn(printStudioApi, 'listCalendars').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [makeAsset(201), makeAsset(202)],
      next_cursor: null,
      total_count: 2,
    });
    const assignSlotSpy = vi.spyOn(apiClient, 'assignBookSlot').mockResolvedValue(SAMPLE_BOOK);

    render(<PhotoBookView onOpenCloudApproval={vi.fn()} />);

    // 1. Switch Print Studio Mode -> Photo Calendars and back to Photo Books
    await screen.findByTestId('book-card-77');
    fireEvent.click(screen.getByTestId('print-studio-mode-calendars'));
    expect(await screen.findByTestId('calendar-builder-overview')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('print-studio-mode-books'));
    fireEvent.click(await screen.findByTestId('book-card-77'));
    expect(await screen.findByTestId('photo-book-composer')).toBeInTheDocument();

    // 2. True physical spread aspect ratio + loupe_2560 with fallback to grid_640
    const canvas = screen.getByTestId('spread-canvas');
    expect(canvas).toHaveAttribute('data-physical-aspect', '280/216');
    const slot0Img = screen.getByTestId('spread-slot-img-0');
    expect(slot0Img).toHaveAttribute('src', '/media/proxy/201/loupe_2560');
    fireEvent.error(slot0Img);
    expect(screen.getByTestId('spread-slot-img-0')).toHaveAttribute(
      'src',
      '/media/proxy/201/grid_640',
    );

    // 3. Toggleable Bleed / Trim / Spine Safety Guides overlay
    expect(screen.queryByTestId('spread-print-guides-overlay')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('toggle-print-guides'));
    const guides = screen.getByTestId('spread-print-guides-overlay');
    expect(guides).toHaveTextContent('BLEED 3mm');
    expect(guides).toHaveTextContent('TRIM');
    expect(guides).toHaveTextContent('Spine');

    // 4. Interactive per-slot Focal-Point Pan & Zoom controls
    fireEvent.click(screen.getByTestId('slot-crop-btn-0'));
    expect(screen.getByTestId('slot-crop-controls')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('slot-crop-x-slider'), { target: { value: '0.3' } });
    fireEvent.change(screen.getByTestId('slot-crop-y-slider'), { target: { value: '0.7' } });
    fireEvent.change(screen.getByTestId('slot-crop-zoom-slider'), { target: { value: '2' } });
    fireEvent.click(screen.getByTestId('slot-crop-save-btn'));

    await waitFor(() => {
      expect(assignSlotSpy).toHaveBeenCalledWith(
        77,
        771,
        expect.objectContaining({
          slot_index: 0,
          asset_id: 201,
          crop_json: expect.objectContaining({
            crop_x: 0.3,
            crop_y: 0.7,
            zoom: 2,
            w: 0.5,
            h: 0.5,
          }),
        }),
      );
    });

    // 5. Bottom Photo Filmstrip Tray with "Unused Only" toggle + HTML5 Drag-and-Drop onto Slot 1
    fireEvent.click(screen.getByTestId('book-filmstrip-toggle'));
    expect(await screen.findByTestId('book-filmstrip-asset-201')).toBeInTheDocument();
    expect(screen.getByTestId('book-filmstrip-asset-202')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('book-filmstrip-unused-only'));
    expect(screen.queryByTestId('book-filmstrip-asset-201')).not.toBeInTheDocument();
    expect(screen.getByTestId('book-filmstrip-asset-202')).toBeInTheDocument();

    const dt = makeDataTransfer({ 'application/x-mirrormere-asset-id': '202' });
    fireEvent.drop(screen.getByTestId('spread-slot-1'), { dataTransfer: dt });
    await waitFor(() => {
      expect(assignSlotSpy).toHaveBeenCalledWith(
        77,
        771,
        expect.objectContaining({
          slot_index: 1,
          asset_id: 202,
        }),
      );
    });

    // 6. AI Curate Book (Local / Cloud) modal launches alongside legacy Cloud button
    expect(screen.getByTestId('book-curate-cloud-btn')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('book-ai-curator-btn'));
    expect(await screen.findByTestId('print-curator-modal')).toBeInTheDocument();
  });

  it('SharedLinksView displays Guest Proofing Progress bar, grouped Guest Proofing Notes, and 1-click Create Photo Book & Calendar from Guest Picks', async () => {
    mockedListShareLinks.mockResolvedValue({
      links: [
        {
          id: 91,
          token: 'tok_proofing_wedding',
          slug: 'wedding-proofing',
          title: 'Wedding Proofing Gallery',
          provider: 'oci_edge',
          status: 'active',
          share_url: 'https://mirrormere.app/s/wedding-proofing',
          asset_count: 120,
          cover_asset_id: 501,
          strip_metadata: true,
          bake_edits: true,
          size_preset: '2k',
          allow_download: false,
          allow_favorites: true,
          has_password: false,
          expires_at: null,
          view_count: 25,
          favorite_count: 18,
          created_at: '2026-12-20T10:00:00Z',
          revoked_at: null,
          pick_goal_count: 30,
        } as sharingApiModule.ShareLink & { pick_goal_count: number },
      ],
    });

    mockedGetShareLinkFavorites.mockResolvedValue({
      link_id: 91,
      total_favorites: 18,
      items: [
        {
          asset_id: 501,
          filename: 'CEREMONY_01.JPG',
          stem: 'CEREMONY_01',
          captured_at_utc: '2026-10-12T17:00:00Z',
          count: 3,
          visitors: ['Bride', 'Groom', 'Mom'],
        },
      ],
    });

    const getShareNotesSpy = vi.spyOn(printStudioApi, 'getShareNotes').mockResolvedValue({
      link_id: 91,
      pick_goal_count: 30,
      notes: [
        {
          id: 1,
          share_link_id: 91,
          asset_id: 501,
          guest_name: 'Mom',
          note_text: 'Please make this the full-bleed cover!',
          created_at: '2026-12-21T15:30:00Z',
          filename: 'CEREMONY_01.JPG',
        },
        {
          id: 2,
          share_link_id: 91,
          asset_id: 501,
          guest_name: 'Bride',
          note_text: 'Love the warm lighting on this one.',
          created_at: '2026-12-21T16:00:00Z',
          filename: 'CEREMONY_01.JPG',
        },
      ],
    });

    const createBookSpy = vi.spyOn(printStudioApi, 'createBookFromShare').mockResolvedValue({
      ...SAMPLE_BOOK,
      id: 305,
      title: 'Wedding Proofing Gallery — Guest Picks',
      slot_count: 18,
    });
    const createCalSpy = vi.spyOn(printStudioApi, 'createCalendarFromShare').mockResolvedValue(
      makeSampleCalendar({ id: 405, title: 'Wedding Proofing Gallery Calendar', year: 2027 }),
    );

    const onOpenBook = vi.fn();
    const onCreatedBook = vi.fn();
    const onOpenCalendar = vi.fn();
    const onCreatedCalendar = vi.fn();

    render(
      <SharedLinksView
        onOpenBook={onOpenBook}
        onCreatedBook={onCreatedBook}
        onOpenCalendar={onOpenCalendar}
        onCreatedCalendar={onCreatedCalendar}
      />,
    );

    // 1. Guest Proofing Progress bar ("18 / 30 picks selected")
    const goalBar = await screen.findByTestId('shared-link-pick-goal-91');
    expect(goalBar).toHaveTextContent('18 / 30 picks selected');
    expect(within(goalBar).getByRole('progressbar')).toHaveAttribute('aria-valuenow', '18');
    expect(within(goalBar).getByRole('progressbar')).toHaveAttribute('aria-valuemax', '30');

    // 2. Expand favorites & guest proofing notes grouped per photo
    fireEvent.click(screen.getByTestId('shared-link-favs-btn-91'));
    await waitFor(() => {
      expect(getShareNotesSpy).toHaveBeenCalledWith(91);
    });
    const noteGroup = await screen.findByTestId('shared-link-note-group-91-501');
    expect(noteGroup).toHaveTextContent('CEREMONY_01.JPG');
    expect(noteGroup).toHaveTextContent('Mom');
    expect(noteGroup).toHaveTextContent('Please make this the full-bleed cover!');
    expect(noteGroup).toHaveTextContent('Bride');
    expect(noteGroup).toHaveTextContent('Love the warm lighting on this one.');

    // 3. 1-click Create Photo Book from Guest Picks
    fireEvent.click(screen.getByTestId('shared-link-create-book-91'));
    await waitFor(() => {
      expect(createBookSpy).toHaveBeenCalledWith(91, {
        title: 'Wedding Proofing Gallery — Guest Picks',
        include_guest_notes: true,
      });
      expect(onCreatedBook).toHaveBeenCalledWith(expect.objectContaining({ id: 305 }));
      expect(onOpenBook).toHaveBeenCalledWith(305);
    });

    // 4. 1-click Create Calendar from Guest Picks
    fireEvent.click(screen.getByTestId('shared-link-create-calendar-91'));
    await waitFor(() => {
      expect(createCalSpy).toHaveBeenCalledWith(
        91,
        expect.objectContaining({
          title: 'Wedding Proofing Gallery Calendar',
          start_month: 1,
        }),
      );
      expect(onCreatedCalendar).toHaveBeenCalledWith(expect.objectContaining({ id: 405 }));
      expect(onOpenCalendar).toHaveBeenCalledWith(405);
    });
  });

  it('creates a new calendar, switches to Monday week start, and applies AI Auto-Fill with runner-up swaps on both modal and live canvas', async () => {
    const createdCal = makeSampleCalendar({
      id: 55,
      title: 'Mountain Desk 2027',
      format_preset: 'desk_8x6',
      cover_asset_id: null,
      months: Array.from({ length: 12 }, (_, idx) => ({
        month: idx + 1,
        year: 2027,
        asset_id: null,
      })),
    });

    vi.spyOn(printStudioApi, 'listCalendars').mockResolvedValue({ items: [] });
    const createCalSpy = vi.spyOn(printStudioApi, 'createCalendar').mockResolvedValue(createdCal);
    vi.spyOn(printStudioApi, 'previewHolidays').mockResolvedValue({ year: 2027, holidays: [] });
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });

    let currentCal = createdCal;
    vi.spyOn(printStudioApi, 'getCalendar').mockImplementation(async () => currentCal);
    const updateCalSpy = vi
      .spyOn(printStudioApi, 'updateCalendar')
      .mockImplementation(async (_id, patch) => {
        currentCal = {
          ...currentCal,
          ...patch,
          months: patch.months ?? currentCal.months,
        };
        return currentCal;
      });

    const curatePreview: PrintCurateResponse = {
      engine_used: 'local',
      model_name: 'local-clip-smart',
      candidate_count: 84,
      applied: false,
      title_suggestion: 'Mountain Desk 2027',
      narrative_summary: 'Seasonal highlights across 12 months.',
      picks: [
        {
          slot_key: 'cover',
          month: null,
          year: 2027,
          asset_id: 601,
          rationale: 'Crisp panoramic alpine vista.',
          score: 0.95,
          runner_ups: [{ asset_id: 602, score: 0.9, rationale: 'Golden sunset silhouette.' }],
        },
        {
          slot_key: 'month_1',
          month: 1,
          year: 2027,
          asset_id: 610,
          rationale: 'Fresh January snowfall in the trees.',
          score: 0.93,
          runner_ups: [{ asset_id: 611, score: 0.89, rationale: 'Sledding morning candid.' }],
        },
      ],
    };

    const curateCalSpy = vi
      .spyOn(printStudioApi, 'curateCalendar')
      .mockResolvedValueOnce(curatePreview)
      .mockResolvedValueOnce({ ...curatePreview, applied: true });

    render(<CalendarBuilderView />);

    // Create new calendar via modal
    fireEvent.click(await screen.findByTestId('new-calendar-btn'));
    fireEvent.change(screen.getByTestId('new-calendar-title-input'), {
      target: { value: 'Mountain Desk 2027' },
    });
    fireEvent.click(screen.getByTestId('create-calendar-submit-btn'));

    await waitFor(() => {
      expect(createCalSpy).toHaveBeenCalledWith(
        expect.objectContaining({ title: 'Mountain Desk 2027' }),
      );
      expect(screen.getByTestId('calendar-studio-workspace')).toBeInTheDocument();
    });

    // Switch to January and toggle Week Starts -> Monday
    fireEvent.click(screen.getByTestId('calendar-month-tab-1'));
    fireEvent.change(screen.getByTestId('calendar-week-start-select'), {
      target: { value: 'monday' },
    });
    await waitFor(() => {
      const weekdayLabels = screen
        .getAllByTestId(/^calendar-weekday-/)
        .map((el) => el.textContent);
      expect(weekdayLabels[0]).toBe('Mon');
      expect(weekdayLabels[6]).toBe('Sun');
    });

    // Open AI Auto-Fill Calendar -> Generate Preview -> Swap month_1 to runner-up #611 -> Apply
    fireEvent.click(screen.getByTestId('calendar-ai-autofill-btn'));
    fireEvent.click(await screen.findByTestId('curator-generate-preview-btn'));
    await waitFor(() => {
      expect(curateCalSpy).toHaveBeenCalledWith(
        55,
        expect.objectContaining({ engine: 'local', apply: false }),
      );
    });

    fireEvent.click(await screen.findByTestId('curator-swap-month_1-611'));
    fireEvent.click(screen.getByTestId('curator-apply-btn'));

    await waitFor(() => {
      expect(updateCalSpy).toHaveBeenCalledWith(
        55,
        expect.objectContaining({
          cover_asset_id: 601,
          months: expect.arrayContaining([
            expect.objectContaining({ month: 1, asset_id: 611 }),
          ]),
        }),
      );
    });

    // Runner-up chip (#610, the original pick moved to runner-ups) is clickable right on the live canvas!
    const canvasRunnerUpBtn = await screen.findByTestId('calendar-runnerup-610');
    fireEvent.click(canvasRunnerUpBtn);
    await waitFor(() => {
      expect(updateCalSpy).toHaveBeenLastCalledWith(
        55,
        expect.objectContaining({
          months: expect.arrayContaining([
            expect.objectContaining({ month: 1, asset_id: 610 }),
          ]),
        }),
      );
    });
  });
});
