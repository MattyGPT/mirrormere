import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type { AssetSummary, BurstGroupDetail } from '../../api/types';
import {
  EMPTY_HYBRID_SEARCH,
  SearchCommandBar,
} from '../../components/SearchCommandBar';
import { CollectionsView } from '../CollectionsView';
import { DuplicatesView } from '../DuplicatesView';
import { LoupeView } from '../LoupeView';
import { OnThisDayView } from '../OnThisDayView';
import { TripsView } from '../TripsView';

const BASE_ASSET: AssetSummary = {
  id: 201,
  library_id: 1,
  rel_path: '2024/Japan/BURST_001.JPG',
  filename: 'BURST_001.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2024-11-12T09:15:00Z',
  rating: 4,
  flag: 'none',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Tokyo',
  scene_summary: 'Street runner',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/201.webp',
  grid_url: '/media/grid/201.webp',
  burst_group_id: 9,
  burst_count: 2,
  sharpness_score: 0.72,
  file_size: 4_500_000,
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Milestone 2 Views & Components', () => {
  it('SearchCommandBar switches mode, sends facet filter params, displays latency pill, and saves Smart Collection', async () => {
    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: ['ILCE-7M4'],
      lenses: ['FE 35mm F1.4 GM'],
      countries: ['Japan', 'Germany'],
      regions: ['Tokyo'],
      cities: ['Shibuya'],
      tags: ['neon', 'rain'],
      years: [2024, 2023],
      media_types: ['photo', 'video'],
    });

    const searchSpy = vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [BASE_ASSET],
      total_count: 14,
      mode: 'semantic',
      query_ms: 8.4,
      next_cursor: null,
    });

    const createColSpy = vi.spyOn(apiClient, 'createCollection').mockResolvedValue({
      id: 77,
      name: 'Rainy Tokyo',
      description: null,
      kind: 'smart',
      asset_count: 14,
      cover_urls: [],
      updated_at: '2026-12-18T14:00:00Z',
    });

    render(
      <SearchCommandBar
        open
        initialSearch={EMPTY_HYBRID_SEARCH}
        libraryId={1}
        onClose={vi.fn()}
        onApplySearch={vi.fn()}
      />,
    );

    const queryInput = screen.getByLabelText('Search photos query');
    fireEvent.change(queryInput, { target: { value: 'moody rainy neon street' } });
    fireEvent.click(screen.getByRole('button', { name: 'Meaning' }));

    const countrySelect = await screen.findByLabelText('Facet Country');
    await waitFor(() => {
      expect(within(countrySelect).getByText('Japan')).toBeInTheDocument();
    });
    fireEvent.change(countrySelect, { target: { value: 'Japan' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sharp' }));
    fireEvent.click(screen.getByRole('button', { name: 'Well-Exposed' }));

    await waitFor(() => {
      expect(searchSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          q: 'moody rainy neon street',
          mode: 'semantic',
          country: 'Japan',
          quality_sharpness: 'sharp',
          quality_exposure: 'balanced',
          library_id: 1,
        }),
      );
    });

    expect(await screen.findByTestId('search-result-count')).toHaveTextContent('14 results');
    expect(screen.getByTestId('search-latency-pill')).toHaveTextContent('8.4 ms · Meaning');

    // Save as Smart Collection
    fireEvent.click(screen.getByRole('button', { name: /Save as Smart Collection/i }));
    const smartNameInput = screen.getByLabelText('Smart collection name');
    fireEvent.change(smartNameInput, { target: { value: 'Rainy Tokyo' } });
    fireEvent.submit(smartNameInput.closest('form')!);

    await waitFor(() => {
      expect(createColSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Rainy Tokyo',
          kind: 'smart',
          smart_query_json: {
            match: 'all',
            rules: expect.arrayContaining([
              { field: 'text', op: 'contains', value: 'moody rainy neon street' },
              { field: 'country', op: 'eq', value: 'Japan' },
              { field: 'quality_sharpness', op: 'eq', value: 'sharp' },
            ]),
          },
        }),
      );
    });
  });

  it('CollectionsView Smart Collection Rule Builder constructs exact SmartQueryAst payload', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    const createSpy = vi.spyOn(apiClient, 'createCollection').mockResolvedValue({
      id: 10,
      name: 'Best of Japan',
      description: '4+ stars in Japan',
      kind: 'smart',
      asset_count: 25,
      cover_urls: [],
      updated_at: '2026-12-18T14:00:00Z',
    });

    render(<CollectionsView onOpenLoupeWithAssets={vi.fn()} />);

    fireEvent.click(await screen.findByRole('button', { name: /New Collection/i }));
    fireEvent.click(screen.getByRole('button', { name: /Smart Collection/i }));

    fireEvent.change(screen.getByLabelText('Collection name'), {
      target: { value: 'Best of Japan' },
    });
    fireEvent.change(screen.getByLabelText('Smart rule match mode'), {
      target: { value: 'any' },
    });

    // Add 2nd rule: switching field from rating (gte) -> country auto-resets op to 'eq'
    fireEvent.click(screen.getByRole('button', { name: /Add Rule/i }));
    fireEvent.change(screen.getByLabelText('Rule 2 field'), {
      target: { value: 'country' },
    });
    expect((screen.getByLabelText('Rule 2 operator') as HTMLSelectElement).value).toBe('eq');
    fireEvent.change(screen.getByLabelText('Rule 2 value'), {
      target: { value: 'Japan' },
    });

    fireEvent.submit(screen.getByLabelText('Collection name').closest('form')!);

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith({
        name: 'Best of Japan',
        description: undefined,
        kind: 'smart',
        smart_query_json: {
          match: 'any',
          rules: [
            { field: 'rating', op: 'gte', value: 4 },
            { field: 'country', op: 'eq', value: 'Japan' },
          ],
        },
      });
    });

    expect(await screen.findByTestId('collection-card-10')).toBeInTheDocument();
  });

  it('LoupeView renders Burst Filmstrip and picks burst winner via POST /api/bursts/{id}/pick', async () => {
    const initialBurst: BurstGroupDetail = {
      group: {
        id: 9,
        best_asset_id: 201,
        frame_count: 2,
        captured_start_utc: '2024-11-12T09:15:00Z',
        captured_end_utc: '2024-11-12T09:15:02Z',
      },
      frames: [
        { ...BASE_ASSET, id: 201, filename: 'BURST_001.JPG', sharpness_score: 0.72, is_best: true },
        { ...BASE_ASSET, id: 202, filename: 'BURST_002.JPG', sharpness_score: 0.94, is_best: false },
      ],
    };

    const updatedBurst: BurstGroupDetail = {
      group: { ...initialBurst.group, best_asset_id: 202 },
      frames: [
        { ...initialBurst.frames[0]!, is_best: false },
        { ...initialBurst.frames[1]!, is_best: true },
      ],
    };

    vi.spyOn(apiClient, 'getBurstGroup').mockResolvedValue(initialBurst);
    const pickSpy = vi.spyOn(apiClient, 'pickBurstWinner').mockResolvedValue(updatedBurst);

    render(
      <LoupeView
        summary={BASE_ASSET}
        detail={null}
        loadingDetail={false}
        index={0}
        totalCount={1}
        hasPrev={false}
        hasNext={false}
        inspectorOpen={false}
        playToggleSeq={0}
        onClose={vi.fn()}
        onPrev={vi.fn()}
        onNext={vi.fn()}
        onToggleInspector={vi.fn()}
        onRate={vi.fn()}
        onFlag={vi.fn()}
        onSaveCaption={vi.fn()}
        onRetagVlm={vi.fn()}
      />,
    );

    expect(await screen.findByTestId('burst-filmstrip')).toBeInTheDocument();
    expect(screen.getByTestId('burst-best-crown-201')).toBeInTheDocument();
    expect(screen.getByText('0.94')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('burst-frame-202'));
    fireEvent.click(screen.getByRole('button', { name: /Set as Best Shot/i }));

    await waitFor(() => {
      expect(pickSpy).toHaveBeenCalledWith(9, 202);
      expect(screen.getByTestId('burst-best-crown-202')).toBeInTheDocument();
    });
  });

  it('DuplicatesView shows non-destructive banner and resolves multi-photo groups with Keep This One and Keep All', async () => {
    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({
      total_count: 2,
      items: [
        {
          group_key: 'exact-55',
          group_type: 'exact',
          min_distance: 0,
          recommended_best_id: 301,
          pair_ids: [55],
          existing_synthesized_variants: [],
          members: [
            {
              ...BASE_ASSET,
              id: 301,
              filename: 'IMG_301.JPG',
              width: 6000,
              height: 4000,
              file_size: 5_000_000,
              face_count: 1,
              is_recommended: true,
              recommended_reason: 'Highest resolution & sharpest',
            },
            {
              ...BASE_ASSET,
              id: 302,
              filename: 'IMG_302.JPG',
              width: 3000,
              height: 2000,
              file_size: 2_100_000,
              face_count: 1,
              is_recommended: false,
              recommended_reason: null,
            },
          ],
        },
        {
          group_key: 'near-56',
          group_type: 'near',
          min_distance: 4,
          recommended_best_id: 303,
          pair_ids: [56],
          existing_synthesized_variants: [],
          members: [
            {
              ...BASE_ASSET,
              id: 303,
              filename: 'IMG_303.JPG',
              face_count: 0,
              is_recommended: true,
              recommended_reason: 'Sharpest frame',
            },
            {
              ...BASE_ASSET,
              id: 304,
              filename: 'IMG_304.JPG',
              face_count: 0,
              is_recommended: false,
              recommended_reason: null,
            },
          ],
        },
      ],
    });
    const pickSpy = vi.spyOn(apiClient, 'pickBestInDuplicateGroup').mockResolvedValue({
      best_asset_id: 301,
      hidden_asset_ids: [302],
      resolved_pair_count: 1,
    });
    const resolveSpy = vi.spyOn(apiClient, 'resolveDuplicate').mockResolvedValue({
      pair_id: 56,
      status: 'resolved',
    });

    render(<DuplicatesView />);

    expect(
      screen.getByText(/Originals on disk are never deleted or modified/i),
    ).toBeInTheDocument();

    const group55 = await screen.findByTestId('duplicate-group-exact-55');
    expect(within(group55).getByText('Recommended Best')).toBeInTheDocument();

    const member301 = within(group55).getByTestId('duplicate-member-301');
    fireEvent.click(within(member301).getByRole('button', { name: /Keep This One/i }));
    await waitFor(() => {
      expect(pickSpy).toHaveBeenCalledWith({
        asset_ids: [301, 302],
        best_asset_id: 301,
        hide_others: true,
        mark_pick: true,
      });
      expect(screen.queryByTestId('duplicate-group-exact-55')).not.toBeInTheDocument();
    });

    const group56 = screen.getByTestId('duplicate-group-near-56');
    fireEvent.click(within(group56).getByRole('button', { name: /Keep All/i }));
    await waitFor(() => {
      expect(resolveSpy).toHaveBeenCalledWith(56, 'keep_both');
      expect(screen.queryByTestId('duplicate-group-near-56')).not.toBeInTheDocument();
    });
  });

  it('OnThisDayView renders year groups and dismisses a memory via POST /api/memories/dismiss', async () => {
    vi.spyOn(apiClient, 'getOnThisDay').mockResolvedValue({
      month: 12,
      day: 18,
      groups: [
        {
          year: 2023,
          years_ago: 3,
          memory_key: '2023-12-18',
          assets: [BASE_ASSET],
          total_count: 1,
        },
      ],
    });
    const dismissSpy = vi.spyOn(apiClient, 'dismissMemory').mockResolvedValue({ ok: true });

    render(<OnThisDayView onOpenLoupeWithAssets={vi.fn()} />);

    expect(await screen.findByText(/3 years ago — Dec 18, 2023/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Dismiss/i }));

    await waitFor(() => {
      expect(dismissSpy).toHaveBeenCalledWith('2023-12-18');
      expect(screen.queryByTestId('memory-group-2023-12-18')).not.toBeInTheDocument();
    });
  });

  it('TripsView triggers Detect Trips and renders detected trip cards', async () => {
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    const detectSpy = vi.spyOn(apiClient, 'detectTrips').mockResolvedValue({
      detected_count: 1,
      trips: [
        {
          id: 91,
          name: 'Munich & Bavaria',
          description: null,
          kind: 'trip',
          asset_count: 88,
          cover_urls: ['/media/micro/201.webp'],
          trip_start_utc: '2024-06-10T08:00:00Z',
          trip_end_utc: '2024-06-16T20:00:00Z',
          trip_location_label: 'Munich & Bavaria',
          updated_at: '2026-12-18T14:00:00Z',
        },
      ],
    });

    render(<TripsView onOpenLoupeWithAssets={vi.fn()} />);

    const detectButtons = await screen.findAllByRole('button', { name: /Detect Trips/i });
    fireEvent.click(detectButtons[0]!);

    await waitFor(() => {
      expect(detectSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('trip-card-91')).toBeInTheDocument();
      expect(screen.getByText('Munich & Bavaria')).toBeInTheDocument();
    });
  });
});
