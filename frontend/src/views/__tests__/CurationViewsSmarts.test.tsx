import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type { AssetSummary, CollectionOut, PhotoBookDetailOut } from '../../api/types';
import { AskDrawer } from '../../components/AskDrawer';
import { CollectionsView } from '../CollectionsView';
import { OnThisDayView } from '../OnThisDayView';
import { PhotoBookView } from '../PhotoBookView';
import { TripsView } from '../TripsView';

function makeAsset(id: number, overrides: Partial<AssetSummary> = {}): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2025/Album/IMG_${id}.JPG`,
    filename: `IMG_${id}.JPG`,
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2025-08-10T10:00:00Z',
    rating: 4,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Kyoto, Japan',
    scene_summary: 'Temple path in morning light',
    blurhash_or_color: '#1a1b26',
    micro_url: `/media/micro/${id}.webp`,
    grid_url: `/media/grid/${id}.webp`,
    ...overrides,
  };
}

const SAMPLE_SMART_COLLECTION: CollectionOut = {
  id: 31,
  name: 'Japan Highlights',
  description: 'Top Japan photos',
  kind: 'smart',
  smart_query_json: {
    match: 'all',
    rules: [{ field: 'country', op: 'eq', value: 'Japan' }],
  },
  asset_count: 150,
  cover_urls: ['/media/micro/1.webp'],
  updated_at: '2026-12-20T12:00:00Z',
};

const SAMPLE_TRIP: CollectionOut = {
  id: 51,
  name: 'Kyoto Autumn',
  description: null,
  kind: 'trip',
  asset_count: 200,
  cover_urls: ['/media/micro/10.webp'],
  trip_start_utc: '2025-11-01T08:00:00Z',
  trip_end_utc: '2025-11-10T20:00:00Z',
  trip_location_label: 'Kyoto, Japan',
  updated_at: '2026-12-20T12:00:00Z',
};

const SAMPLE_BOOK_DETAIL: PhotoBookDetailOut = {
  id: 88,
  title: 'Kyoto Photobook',
  subtitle: 'Autumn leaves',
  page_width_mm: 280,
  page_height_mm: 216,
  bleed_mm: 3,
  min_print_dpi: 240,
  source_collection_id: null,
  narrative_arc_summary: 'Quiet morning walks.',
  spread_count: 2,
  slot_count: 1,
  dpi_warning_count: 0,
  cover_url: '/media/grid/1.webp',
  created_at: '2026-12-20T12:00:00Z',
  updated_at: '2026-12-20T12:00:00Z',
  spreads: [
    {
      id: 881,
      book_id: 88,
      spread_index: 0,
      template: '1up_full_bleed',
      chapter_title: 'Empty Cover',
      caption: null,
      dominant_palette: [],
      has_dpi_warning: false,
      slots: [],
    },
    {
      id: 882,
      book_id: 88,
      spread_index: 1,
      template: '2up_asymmetric',
      chapter_title: 'Temple Gardens',
      caption: 'Morning mist',
      dominant_palette: ['#1a1b26', '#7aa2f7', '#9ece6a'],
      has_dpi_warning: false,
      slots: [
        {
          id: 8801,
          spread_id: 882,
          slot_index: 0,
          asset_id: 1,
          variant_id: null,
          crop_json: null,
          caption: null,
          micro_url: '/media/micro/1.webp',
          grid_url: '/media/grid/1.webp',
          variant_url: null,
          source_width: 6000,
          source_height: 4000,
          effective_dpi: 320,
          dpi_warning: false,
          filename: 'IMG_1.JPG',
        },
      ],
    },
  ],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Curation Views Smarts (Collections, Trips, Photo Books, Ask Drawer, On This Day)', () => {
  it('CollectionsView paginates large collections with cursor Load More and supports Vim/Arrow keyboard navigation + Enter to Loupe', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [SAMPLE_SMART_COLLECTION] });
    const getAssetsSpy = vi
      .spyOn(apiClient, 'getCollectionAssets')
      .mockResolvedValueOnce({
        items: [makeAsset(1), makeAsset(2), makeAsset(3)],
        next_cursor: 'cursor-page-2',
        total_count: 5,
      })
      .mockResolvedValueOnce({
        items: [makeAsset(4), makeAsset(5)],
        next_cursor: null,
        total_count: 5,
      });

    const onOpenLoupe = vi.fn();
    render(<CollectionsView onOpenLoupeWithAssets={onOpenLoupe} />);

    fireEvent.click(await screen.findByTestId('collection-card-31'));

    expect(await screen.findByTestId('collection-asset-tile-1')).toBeInTheDocument();
    expect(screen.getByTestId('collection-detail-count')).toHaveTextContent('3 of 5 photos');
    expect(getAssetsSpy).toHaveBeenCalledWith(31, { limit: 120 });

    // Click Load More to fetch page 2
    fireEvent.click(screen.getByTestId('collection-load-more-btn'));
    await waitFor(() => {
      expect(getAssetsSpy).toHaveBeenLastCalledWith(31, {
        cursor: 'cursor-page-2',
        limit: 120,
      });
      expect(screen.getByTestId('collection-asset-tile-5')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('collection-load-more-btn')).not.toBeInTheDocument();

    // Vim navigation: starts focused on tile 1 (idx 0) -> l moves to tile 2 (idx 1) -> ArrowRight moves to tile 3 (idx 2) -> h moves back to tile 2 (idx 1)
    expect(screen.getByTestId('collection-asset-tile-1')).toHaveAttribute('data-focused', 'true');
    fireEvent.keyDown(window, { key: 'l' });
    expect(screen.getByTestId('collection-asset-tile-2')).toHaveAttribute('data-focused', 'true');
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    expect(screen.getByTestId('collection-asset-tile-3')).toHaveAttribute('data-focused', 'true');
    fireEvent.keyDown(window, { key: 'h' });
    expect(screen.getByTestId('collection-asset-tile-2')).toHaveAttribute('data-focused', 'true');

    // Enter opens focused photo (idx 1) in Loupe
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(onOpenLoupe).toHaveBeenCalledTimes(1);
    expect(onOpenLoupe).toHaveBeenCalledWith(
      expect.arrayContaining([expect.objectContaining({ id: 1 }), expect.objectContaining({ id: 5 })]),
      1,
    );

    // Keypresses while an input is focused must be ignored
    const tempInput = document.createElement('input');
    document.body.appendChild(tempInput);
    tempInput.focus();
    fireEvent.keyDown(tempInput, { key: 'l' });
    fireEvent.keyDown(tempInput, { key: 'Enter' });
    expect(screen.getByTestId('collection-asset-tile-2')).toHaveAttribute('data-focused', 'true');
    expect(onOpenLoupe).toHaveBeenCalledTimes(1);
    tempInput.remove();
  });

  it('TripsView paginates trip assets with cursor Load More', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [SAMPLE_TRIP] });
    vi.spyOn(apiClient, 'getTripRoute').mockResolvedValue({
      collection_id: 51,
      points: [],
    });
    const getTripAssetsSpy = vi
      .spyOn(apiClient, 'getCollectionAssets')
      .mockResolvedValueOnce({
        items: [makeAsset(10), makeAsset(11)],
        next_cursor: 'trip-page-2',
        total_count: 3,
      })
      .mockResolvedValueOnce({
        items: [makeAsset(12)],
        next_cursor: null,
        total_count: 3,
      });

    render(<TripsView onOpenLoupeWithAssets={vi.fn()} />);

    fireEvent.click(await screen.findByTestId('trip-card-51'));
    expect(await screen.findByTestId('trip-asset-tile-10')).toBeInTheDocument();
    expect(screen.getByTestId('trip-detail-count')).toHaveTextContent('2 of 3 photos');

    fireEvent.click(screen.getByTestId('trip-load-more-btn'));
    await waitFor(() => {
      expect(getTripAssetsSpy).toHaveBeenLastCalledWith(51, {
        cursor: 'trip-page-2',
        limit: 120,
      });
      expect(screen.getByTestId('trip-asset-tile-12')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('trip-load-more-btn')).not.toBeInTheDocument();
  });

  it('CollectionsView Edit Rules populates Smart Collection rules, offers real facet pickers, supports aesthetic_score/exclude_blinks/exclude_clutter, and updates via updateCollection', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [SAMPLE_SMART_COLLECTION] });
    vi.spyOn(apiClient, 'getCollectionAssets').mockResolvedValue({
      items: [makeAsset(1)],
      next_cursor: null,
      total_count: 1,
    });
    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: ['ILCE-7M4'],
      lenses: ['FE 35mm F1.4 GM'],
      countries: ['Japan', 'Iceland'],
      regions: ['Kyoto'],
      cities: ['Kyoto', 'Tokyo'],
      tags: ['temple', 'autumn'],
      years: [2025, 2024],
      media_types: ['photo'],
      people: [
        { id: 7, name: 'Elena', asset_count: 42 },
        { id: 8, name: 'Marcus', asset_count: 18 },
      ],
    });
    const updateSpy = vi.spyOn(apiClient, 'updateCollection').mockResolvedValue({
      ...SAMPLE_SMART_COLLECTION,
      name: 'Japan Crisp Portraits',
      smart_query_json: {
        match: 'all',
        rules: [
          { field: 'country', op: 'eq', value: 'Iceland' },
          { field: 'person', op: 'eq', value: 'Elena' },
          { field: 'aesthetic_score', op: 'gte', value: 7.5 },
        ],
      },
    });

    render(<CollectionsView onOpenLoupeWithAssets={vi.fn()} />);
    fireEvent.click(await screen.findByTestId('collection-card-31'));

    // Click Edit Rules button in detail header
    fireEvent.click(await screen.findByTestId('collection-edit-rules-btn'));

    // Existing name and country rule should be populated
    const nameInput = screen.getByLabelText('Collection name') as HTMLInputElement;
    expect(nameInput.value).toBe('Japan Highlights');
    expect((screen.getByLabelText('Rule 1 value') as HTMLInputElement).value).toBe('Japan');

    // Facets datalist & suggestion picker should show Iceland
    await waitFor(() => {
      expect(screen.getByTestId('rule-datalist-0')).toBeInTheDocument();
    });
    const rule1Input = screen.getByLabelText('Rule 1 value');
    fireEvent.change(rule1Input, { target: { value: '' } });
    fireEvent.focus(rule1Input);
    const suggestions = await screen.findByTestId('rule-facet-suggestions-0');
    fireEvent.mouseDown(within(suggestions).getByText('Iceland'));
    expect((rule1Input as HTMLInputElement).value).toBe('Iceland');

    // Add Rule 2: Person picked from facets
    fireEvent.click(screen.getByRole('button', { name: /Add Rule/i }));
    fireEvent.change(screen.getByLabelText('Rule 2 field'), { target: { value: 'person' } });
    const rule2Input = screen.getByLabelText('Rule 2 value');
    fireEvent.focus(rule2Input);
    const personSuggestions = await screen.findByTestId('rule-facet-suggestions-1');
    fireEvent.mouseDown(within(personSuggestions).getByText('Elena (42)'));
    expect((rule2Input as HTMLInputElement).value).toBe('Elena');

    // Add Rule 3: Aesthetic Score (min_aesthetic)
    fireEvent.click(screen.getByRole('button', { name: /Add Rule/i }));
    fireEvent.change(screen.getByLabelText('Rule 3 field'), {
      target: { value: 'aesthetic_score' },
    });
    fireEvent.change(screen.getByLabelText('Rule 3 value'), { target: { value: '7.5' } });

    // Add Rule 4: Exclude Blinks & Rule 5: Exclude Clutter
    fireEvent.click(screen.getByRole('button', { name: /Add Rule/i }));
    fireEvent.change(screen.getByLabelText('Rule 4 field'), {
      target: { value: 'exclude_blinks' },
    });
    fireEvent.click(screen.getByRole('button', { name: /Add Rule/i }));
    fireEvent.change(screen.getByLabelText('Rule 5 field'), {
      target: { value: 'exclude_clutter' },
    });

    fireEvent.change(nameInput, { target: { value: 'Japan Crisp Portraits' } });
    fireEvent.submit(nameInput.closest('form')!);

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(31, {
        name: 'Japan Crisp Portraits',
        description: 'Top Japan photos',
        smart_query_json: {
          match: 'all',
          rules: [
            { field: 'country', op: 'eq', value: 'Iceland' },
            { field: 'person', op: 'eq', value: 'Elena' },
            { field: 'aesthetic_score', op: 'gte', value: 7.5 },
            { field: 'exclude_blinks', op: 'eq', value: true },
            { field: 'exclude_clutter', op: 'eq', value: true },
          ],
        },
      });
    });
  });

  it('CollectionsView and PhotoBookView use inline two-step delete confirmations (no window.confirm)', async () => {
    // 1. CollectionsView inline delete confirmation
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [SAMPLE_SMART_COLLECTION] });
    vi.spyOn(apiClient, 'getCollectionAssets').mockResolvedValue({
      items: [makeAsset(1)],
      next_cursor: null,
      total_count: 1,
    });
    const deleteColSpy = vi.spyOn(apiClient, 'deleteCollection').mockResolvedValue(undefined);

    const { unmount } = render(<CollectionsView onOpenLoupeWithAssets={vi.fn()} />);
    fireEvent.click(await screen.findByTestId('collection-card-31'));

    // First click reveals Confirm Delete / Cancel without calling API
    fireEvent.click(await screen.findByTestId('collection-delete-btn'));
    expect(deleteColSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId('collection-confirm-delete-btn')).toBeInTheDocument();

    // Cancel aborts delete
    fireEvent.click(screen.getByTestId('collection-cancel-delete-btn'));
    expect(screen.queryByTestId('collection-confirm-delete-btn')).not.toBeInTheDocument();
    expect(deleteColSpy).not.toHaveBeenCalled();

    // Second flow -> Confirm Delete executes API
    fireEvent.click(screen.getByTestId('collection-delete-btn'));
    fireEvent.click(screen.getByTestId('collection-confirm-delete-btn'));
    await waitFor(() => {
      expect(deleteColSpy).toHaveBeenCalledWith(31);
    });
    unmount();

    // 2. PhotoBookView book delete & spread delete inline confirmations
    vi.spyOn(apiClient, 'getBooks').mockResolvedValue({ items: [SAMPLE_BOOK_DETAIL] });
    vi.spyOn(apiClient, 'getBook').mockResolvedValue(SAMPLE_BOOK_DETAIL);
    const deleteBookSpy = vi.spyOn(apiClient, 'deleteBook').mockResolvedValue({ deleted: true });
    const deleteSpreadSpy = vi.spyOn(apiClient, 'deleteBookSpread').mockResolvedValue({
      ...SAMPLE_BOOK_DETAIL,
      spreads: [SAMPLE_BOOK_DETAIL.spreads[1]!],
    });

    render(<PhotoBookView onOpenCloudApproval={vi.fn()} />);

    // Overview book card delete requires confirmation
    fireEvent.click(await screen.findByLabelText('Delete Kyoto Photobook'));
    expect(deleteBookSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId('book-confirm-delete-88')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('book-cancel-delete-88'));
    expect(screen.queryByTestId('book-confirm-delete-88')).not.toBeInTheDocument();

    // Open book -> spread delete requires confirmation
    fireEvent.click(screen.getByTestId('book-card-88'));
    fireEvent.click(await screen.findByLabelText('Delete spread 1'));
    expect(deleteSpreadSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('spread-confirm-delete-881'));
    await waitFor(() => {
      expect(deleteSpreadSpy).toHaveBeenCalledWith(88, 881);
    });

    // Return to overview and confirm deleting the book
    fireEvent.click(screen.getByRole('button', { name: /Books/i }));
    fireEvent.click(await screen.findByLabelText('Delete Kyoto Photobook'));
    fireEvent.click(screen.getByTestId('book-confirm-delete-88'));
    await waitFor(() => {
      expect(deleteBookSpy).toHaveBeenCalledWith(88);
    });
  });

  it('AskDrawer renders dynamic cloud provider label, "View All in Grid" for cited photos, and "Open in Photo Books" for created book drafts', async () => {
    vi.spyOn(apiClient, 'askMirrormere').mockResolvedValue({
      answer: 'Here are your best golden-hour Kyoto photos.',
      provider_used: 'cloud_openai_compat',
      cited_assets: [makeAsset(101), makeAsset(102)],
      proposed_collection: null,
      proposed_book: {
        title: 'Kyoto Golden Hour',
        subtitle: 'Evening highlights',
        asset_ids: [101, 102],
      },
      tool_calls_summary: ['Searched library'],
    });
    vi.spyOn(apiClient, 'createBook').mockResolvedValue({
      ...SAMPLE_BOOK_DETAIL,
      id: 99,
      title: 'Kyoto Golden Hour',
    });

    const onCreatedBook = vi.fn();
    const onViewAssetsInGrid = vi.fn();

    render(
      <AskDrawer
        open
        cloudProvider="openai_compat"
        onClose={vi.fn()}
        onOpenAsset={vi.fn()}
        onCreatedBook={onCreatedBook}
        onViewAssetsInGrid={onViewAssetsInGrid}
      />,
    );

    // Provider-agnostic Cloud toggle label
    expect(screen.getByTestId('ask-provider-cloud')).toHaveTextContent(
      'Cloud AI (OpenAI-Compatible)',
    );

    // Ask question
    const input = screen.getByLabelText('Ask Mirrormere question');
    fireEvent.change(input, { target: { value: 'Best golden hour Kyoto shots' } });
    fireEvent.submit(input.closest('form')!);

    // Cited photos -> View All in Grid button
    const viewGridBtn = await screen.findByTestId('ask-view-all-in-grid');
    expect(screen.getByTestId('ask-assistant-message')).toHaveTextContent(
      'Cloud AI (OpenAI-Compatible)',
    );
    fireEvent.click(viewGridBtn);
    expect(onViewAssetsInGrid).toHaveBeenCalledWith([101, 102], 'Best golden hour Kyoto shots');

    // Create book draft -> shows Open in Photo Books button calling onCreatedBook(99)
    fireEvent.click(screen.getByRole('button', { name: /Create Photo Book Draft/i }));
    const openBookBtn = await screen.findByTestId('ask-open-book-99');
    expect(openBookBtn).toHaveTextContent('Open in Photo Books');
    expect(onCreatedBook).not.toHaveBeenCalled();

    fireEvent.click(openBookBtn);
    expect(onCreatedBook).toHaveBeenCalledWith(99);
  });

  it('PhotoBookView supports initialBookId deep-link, provider-agnostic curation label, hides empty spread color palette, and has Searchable Slot Picker with Load More', async () => {
    vi.spyOn(apiClient, 'getBooks').mockResolvedValue({ items: [SAMPLE_BOOK_DETAIL] });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [SAMPLE_SMART_COLLECTION] });
    const getBookSpy = vi.spyOn(apiClient, 'getBook').mockResolvedValue(SAMPLE_BOOK_DETAIL);
    const getAssetsSpy = vi
      .spyOn(apiClient, 'getAssets')
      .mockResolvedValueOnce({
        items: [makeAsset(201)],
        next_cursor: 'slot-page-2',
        total_count: 2,
      })
      .mockResolvedValueOnce({
        items: [makeAsset(202)],
        next_cursor: null,
        total_count: 2,
      })
      .mockResolvedValueOnce({
        items: [makeAsset(203, { rating: 5, filename: 'SHARP_TEMPLE.JPG' })],
        next_cursor: null,
        total_count: 1,
      });
    const getColAssetsSpy = vi.spyOn(apiClient, 'getCollectionAssets').mockResolvedValue({
      items: [makeAsset(301)],
      next_cursor: null,
      total_count: 1,
    });

    const onConsumedInitialBook = vi.fn();

    render(
      <PhotoBookView
        onOpenCloudApproval={vi.fn()}
        cloudProvider="openai_compat"
        initialBookId={88}
        onConsumedInitialBook={onConsumedInitialBook}
      />,
    );

    // Deep-linked straight into book 88
    expect(await screen.findByTestId('photo-book-composer')).toBeInTheDocument();
    expect(getBookSpy).toHaveBeenCalledWith(88);
    expect(onConsumedInitialBook).toHaveBeenCalledTimes(1);

    // Dynamic provider-agnostic curation label
    expect(screen.getByTestId('book-curate-cloud-btn')).toHaveTextContent(
      'Curate Draft with OpenAI-Compatible',
    );

    // Spread 1 has 0 photos -> Color Harmony Palette must be hidden (no dummy Tokyo Night swatches!)
    expect(screen.queryByTestId('spread-color-harmony')).not.toBeInTheDocument();

    // Switch to Spread 2 which has a placed photo & palette -> Color Harmony Palette appears
    fireEvent.click(screen.getByTestId('spread-item-882'));
    expect(await screen.findByTestId('spread-color-harmony')).toBeInTheDocument();
    expect(screen.getByTestId('spread-color-harmony')).toHaveTextContent('#7aa2f7');

    // Open searchable slot picker on Slot 1
    fireEvent.click(within(screen.getByTestId('spread-slot-1')).getByText('Assign Photo'));
    expect(await screen.findByTestId('slot-picker-asset-201')).toBeInTheDocument();

    // Load More inside slot picker
    fireEvent.click(screen.getByTestId('slot-picker-load-more'));
    await waitFor(() => {
      expect(getAssetsSpy).toHaveBeenCalledWith(
        expect.objectContaining({ cursor: 'slot-page-2', limit: 60 }),
      );
      expect(screen.getByTestId('slot-picker-asset-202')).toBeInTheDocument();
    });

    // Search + minimum rating filter in slot picker
    fireEvent.change(screen.getByTestId('slot-picker-min-rating'), { target: { value: '5' } });
    fireEvent.change(screen.getByTestId('slot-picker-search'), { target: { value: 'temple' } });
    await waitFor(() => {
      expect(getAssetsSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          q: 'temple',
          min_rating: 5,
          limit: 60,
        }),
      );
      expect(screen.getByTestId('slot-picker-asset-203')).toBeInTheDocument();
    });

    // Collection filter in slot picker
    fireEvent.change(screen.getByTestId('slot-picker-search'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('slot-picker-min-rating'), { target: { value: '0' } });
    fireEvent.change(screen.getByTestId('slot-picker-collection'), { target: { value: '31' } });
    await waitFor(() => {
      expect(getColAssetsSpy).toHaveBeenCalledWith(31, expect.objectContaining({ limit: 60 }));
      expect(screen.getByTestId('slot-picker-asset-301')).toBeInTheDocument();
    });
  });

  it('OnThisDayView supports Prev/Next Day stepper, Month/Day picker, Today reset, and Dismiss Undo toast', async () => {
    const getOtdSpy = vi
      .spyOn(apiClient, 'getOnThisDay')
      .mockResolvedValueOnce({
        month: 7,
        day: 15,
        groups: [
          {
            year: 2023,
            years_ago: 3,
            memory_key: '2023-07-15',
            assets: [makeAsset(401)],
            total_count: 1,
          },
        ],
      })
      .mockResolvedValueOnce({
        month: 7,
        day: 14,
        groups: [
          {
            year: 2022,
            years_ago: 4,
            memory_key: '2022-07-14',
            assets: [makeAsset(402)],
            total_count: 1,
          },
        ],
      })
      .mockResolvedValueOnce({
        month: 7,
        day: 15,
        groups: [],
      })
      .mockResolvedValueOnce({
        month: 10,
        day: 15,
        groups: [],
      })
      .mockResolvedValueOnce({
        month: 7,
        day: 15,
        groups: [],
      });

    const dismissSpy = vi.spyOn(apiClient, 'dismissMemory').mockResolvedValue({ ok: true });

    render(<OnThisDayView onOpenLoupeWithAssets={vi.fn()} />);

    expect(await screen.findByTestId('memory-group-2023-07-15')).toBeInTheDocument();

    // Dismiss memory -> Undo toast appears -> clicking Undo restores the memory cleanly
    fireEvent.click(screen.getByRole('button', { name: /Dismiss/i }));
    await waitFor(() => {
      expect(dismissSpy).toHaveBeenCalledWith('2023-07-15');
      expect(screen.queryByTestId('memory-group-2023-07-15')).not.toBeInTheDocument();
    });
    expect(screen.getByTestId('otd-dismiss-undo-toast')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('otd-undo-dismiss-btn'));
    expect(await screen.findByTestId('memory-group-2023-07-15')).toBeInTheDocument();
    expect(screen.queryByTestId('otd-dismiss-undo-toast')).not.toBeInTheDocument();

    // Prev Day -> July 14
    fireEvent.click(screen.getByTestId('otd-prev-day'));
    await waitFor(() => {
      expect(getOtdSpy).toHaveBeenCalledWith({ month: 7, day: 14 });
      expect(screen.getByTestId('memory-group-2022-07-14')).toBeInTheDocument();
    });

    // Next Day -> July 15
    fireEvent.click(screen.getByTestId('otd-next-day'));
    await waitFor(() => {
      expect(getOtdSpy).toHaveBeenCalledWith({ month: 7, day: 15 });
    });

    // Month picker -> Oct (10)
    fireEvent.change(screen.getByTestId('otd-month-select'), { target: { value: '10' } });
    await waitFor(() => {
      expect(getOtdSpy).toHaveBeenCalledWith({ month: 10, day: 15 });
    });

    // Today reset button calls getOnThisDay() with no args
    fireEvent.click(screen.getByTestId('otd-today-btn'));
    await waitFor(() => {
      expect(getOtdSpy).toHaveBeenLastCalledWith();
    });
  });
});
