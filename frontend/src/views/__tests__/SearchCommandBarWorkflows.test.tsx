import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { foldersApi } from '../../api/folders';
import {
  buildSmartAstFromSearch,
  EMPTY_HYBRID_SEARCH,
  SearchCommandBar,
} from '../../components/SearchCommandBar';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('SearchCommandBar v5 Workflows', () => {
  it('displays Matching Folders from semantic folder search and jumps directly into the clicked folder', async () => {
    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: ['ILCE-7M4'],
      lenses: ['FE 35mm F1.4 GM'],
      countries: ['USA'],
      regions: [],
      cities: [],
      tags: ['birthday'],
      years: [2026],
      media_types: ['photo'],
      people: [{ id: 12, name: 'Evie', asset_count: 85 }],
    });
    vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [],
      total_count: 0,
      mode: 'hybrid',
      query_ms: 3.1,
      next_cursor: null,
    });
    const folderSearchSpy = vi.spyOn(foldersApi, 'searchFolders').mockResolvedValue({
      query: "evie's birthday",
      items: [
        {
          library_id: 1,
          library_name: 'Main Photos',
          folder_path: "2026/Family/Evie's 11th birthday",
          leaf_name: "Evie's 11th birthday",
          asset_count: 42,
          direct_count: 42,
          cover_asset_id: 301,
          cover_url: '/media/proxy/301/micro_320',
          score: 0.95,
          match_reason: 'semantic',
        },
      ],
      total: 1,
      used_semantic: true,
    });

    const onOpenFolder = vi.fn();
    const onClose = vi.fn();

    render(
      <SearchCommandBar
        open={true}
        initialSearch={EMPTY_HYBRID_SEARCH}
        libraryId={1}
        onClose={onClose}
        onApplySearch={vi.fn()}
        onOpenFolder={onOpenFolder}
      />,
    );

    const queryInput = screen.getByLabelText('Search photos query');
    fireEvent.change(queryInput, { target: { value: "evie's birthday" } });

    const foldersSection = await screen.findByTestId('search-matching-folders');
    expect(folderSearchSpy).toHaveBeenCalledWith(
      "evie's birthday",
      expect.objectContaining({ libraryId: 1, limit: 6 }),
    );
    const hit = within(foldersSection).getByTestId(
      "search-folder-hit-1-2026/Family/Evie's 11th birthday",
    );
    expect(hit).toHaveTextContent("Evie's 11th birthday");
    expect(hit).toHaveTextContent('semantic');
    expect(hit).toHaveTextContent('42');

    fireEvent.click(hit);
    expect(onOpenFolder).toHaveBeenCalledWith(1, "2026/Family/Evie's 11th birthday");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('supports structured query-token autocomplete chips and emits clean numeric person IDs in Smart Collections', async () => {
    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: ['ILCE-7M4'],
      lenses: ['FE 35mm F1.4 GM'],
      countries: [],
      regions: [],
      cities: [],
      tags: [],
      years: [2025, 2026],
      media_types: ['photo'],
      people: [
        { id: 42, name: 'Evie', asset_count: 85 },
        { id: 7, name: 'Matt', asset_count: 40 },
      ],
    });
    vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [],
      total_count: 12,
      mode: 'hybrid',
      query_ms: 4.0,
      next_cursor: null,
    });
    vi.spyOn(foldersApi, 'searchFolders').mockResolvedValue({
      query: '',
      items: [],
      total: 0,
      used_semantic: false,
    });
    const createColSpy = vi.spyOn(apiClient, 'createCollection').mockResolvedValue({
      id: 99,
      name: 'Evie Favorites',
      description: null,
      kind: 'smart',
      asset_count: 12,
      cover_urls: [],
      updated_at: '2026-12-20T00:00:00Z',
    });

    // Verify AST helper coerces/deduplicates numeric person IDs cleanly
    const astCheck = buildSmartAstFromSearch({
      ...EMPTY_HYBRID_SEARCH,
      person_ids: ['42' as unknown as number, 42, 7],
    });
    const personRules = astCheck.rules.filter((r) => r.field === 'person');
    expect(personRules).toEqual([
      { field: 'person', op: 'eq', value: 42 },
      { field: 'person', op: 'eq', value: 7 },
    ]);
    expect(typeof personRules[0]!.value).toBe('number');

    render(
      <SearchCommandBar
        open={true}
        initialSearch={EMPTY_HYBRID_SEARCH}
        libraryId={1}
        onClose={vi.fn()}
        onApplySearch={vi.fn()}
      />,
    );

    // Wait for facets to load
    await screen.findByTestId('search-people-facets');

    // Click rating:4+ quick token chip -> sets min_rating: 4
    fireEvent.click(screen.getByTestId('search-token-chip-rating-4-'));
    // Click person: chip -> opens inline person autocomplete suggestions
    fireEvent.click(screen.getByTestId('search-token-chip-person-'));

    const autocomplete = await screen.findByTestId('search-token-autocomplete');
    fireEvent.click(within(autocomplete).getByRole('button', { name: /Evie/i }));

    // Save as Smart Collection -> sends clean integer person ID 42 + rating >= 4
    fireEvent.click(screen.getByRole('button', { name: /Save as Smart Collection/i }));
    const nameInput = screen.getByLabelText('Smart collection name');
    fireEvent.change(nameInput, { target: { value: 'Evie Favorites' } });
    fireEvent.submit(nameInput.closest('form')!);

    await waitFor(() => {
      expect(createColSpy).toHaveBeenCalledWith({
        name: 'Evie Favorites',
        kind: 'smart',
        smart_query_json: {
          match: 'all',
          rules: expect.arrayContaining([
            { field: 'rating', op: 'gte', value: 4 },
            { field: 'person', op: 'eq', value: 42 },
          ]),
        },
      });
    });

    const sentRules = createColSpy.mock.calls[0]![0].smart_query_json!.rules;
    const sentPerson = sentRules.find((r) => r.field === 'person');
    expect(sentPerson).toEqual({ field: 'person', op: 'eq', value: 42 });
    expect(typeof sentPerson?.value).toBe('number');
  });
});
