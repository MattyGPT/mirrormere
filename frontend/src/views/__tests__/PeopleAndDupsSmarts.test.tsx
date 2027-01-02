import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetDetail,
  AssetSummary,
  DuplicateGroupOut,
  FaceClusterOut,
  FaceDetectionOut,
  PeopleOverviewResponse,
  PersonDetailOut,
  PersonSummaryOut,
} from '../../api/types';
import { DuplicatesView } from '../DuplicatesView';
import { PeopleView } from '../PeopleView';

function makePerson(overrides: Partial<PersonSummaryOut> & { id: number; name: string }): PersonSummaryOut {
  return {
    entity_type: 'person',
    face_count: 20,
    asset_count: 18,
    suggestion_count: 0,
    cover_face_id: 500 + overrides.id,
    cover_crop_url: `/media/face/${500 + overrides.id}`,
    is_favorite: false,
    created_at: '2026-12-18T14:00:00Z',
    ...overrides,
  };
}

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
    captured_at: '2025-07-04T18:00:00Z',
    rating: 4,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Seattle',
    scene_summary: 'Outdoor portrait',
    blurhash_or_color: '#1a1b26',
    micro_url: `/media/micro/${id}.webp`,
    grid_url: `/media/grid/${id}.webp`,
    sharpness_score: 0.85,
    file_size: 4_500_000,
    ...overrides,
  };
}

function makeFace(id: number, overrides: Partial<FaceDetectionOut> = {}): FaceDetectionOut {
  return {
    id,
    asset_id: 1000 + id,
    bbox_x: 0.2,
    bbox_y: 0.2,
    bbox_w: 0.2,
    bbox_h: 0.25,
    det_score: 0.96,
    quality_score: 0.9,
    cluster_eligible: true,
    assignment_state: 'user_confirmed',
    person_id: 1,
    person_name: 'Evie',
    suggested_person_id: null,
    suggested_person_name: null,
    suggestion_confidence: null,
    cluster_id: null,
    crop_url: `/media/face/${id}`,
    is_exemplar: false,
    entity_type: 'person',
    ...overrides,
  };
}

function makeCluster(id: number, overrides: Partial<FaceClusterOut> = {}): FaceClusterOut {
  const faceId = 4000 + id;
  return {
    id,
    entity_type: 'person',
    face_count: 5,
    representative_face_id: faceId,
    sample_faces: [
      makeFace(faceId, {
        assignment_state: 'unassigned',
        person_id: null,
        person_name: null,
        cluster_id: id,
      }),
    ],
    suggested_person_id: null,
    suggested_person_name: null,
    suggestion_confidence: null,
    ...overrides,
  };
}

function makeDuplicateGroup(
  groupKey: string,
  groupType: 'exact' | 'near' | 'mixed',
  baseId: number,
  pairIds: number[],
): DuplicateGroupOut {
  return {
    group_key: groupKey,
    group_type: groupType,
    min_distance: groupType === 'exact' ? 0 : 2,
    recommended_best_id: baseId,
    pair_ids: pairIds,
    existing_synthesized_variants: [],
    members: [
      {
        ...makeAsset(baseId, { filename: `BEST_${baseId}.JPG`, flag: 'none' }),
        face_count: 1,
        is_recommended: true,
        recommended_reason: 'Original copy',
      },
      {
        ...makeAsset(baseId + 1, { filename: `COPY_${baseId + 1}.JPG`, flag: 'none' }),
        face_count: 1,
        is_recommended: false,
        recommended_reason: null,
      },
    ],
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('People & Pets UX Smarts (A3, A6, B4)', () => {
  it('supports Person Detail Load More cursor pagination and initialPersonId + onConsumedInitialPerson deep-linking', async () => {
    const evie = makePerson({ id: 1, name: 'Evie', asset_count: 150, face_count: 160 });
    const detail: PersonDetailOut = {
      ...evie,
      prototypes: [],
      suggestions: [],
      recent_faces: [makeFace(701)],
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [evie],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 160,
        assigned_faces: 160,
        suggested_faces: 0,
        unnamed_clusters: 0,
        named_people: 1,
      },
    });
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue(detail);
    const getAssetsSpy = vi
      .spyOn(apiClient, 'getPersonAssets')
      .mockResolvedValueOnce({
        items: [makeAsset(101), makeAsset(102)],
        next_cursor: 'cursor-page-2',
        total_count: 4,
      })
      .mockResolvedValueOnce({
        items: [makeAsset(102), makeAsset(103), makeAsset(104)],
        next_cursor: null,
        total_count: 4,
      });

    const onConsumedInitialPerson = vi.fn();

    render(
      <PeopleView
        initialPersonId={1}
        onConsumedInitialPerson={onConsumedInitialPerson}
        onOpenLoupeWithAssets={vi.fn()}
      />,
    );

    // Deep-linked straight into Evie's detail view and notified onConsumedInitialPerson
    expect(await screen.findByTestId('person-detail-view')).toBeInTheDocument();
    expect(onConsumedInitialPerson).toHaveBeenCalledTimes(1);
    expect(await screen.findByAltText('IMG_101.JPG')).toBeInTheDocument();
    expect(screen.getByTestId('person-assets-progress')).toHaveTextContent('Showing 2 of 4 photos');

    // Click Load More Photos -> requests cursor-page-2, deduplicates IMG_102, and clears button
    const loadMoreBtn = screen.getByTestId('load-more-person-assets-btn');
    fireEvent.click(loadMoreBtn);

    expect(await screen.findByAltText('IMG_104.JPG')).toBeInTheDocument();
    expect(getAssetsSpy).toHaveBeenNthCalledWith(2, 1, {
      cursor: 'cursor-page-2',
      limit: 120,
    });
    expect(screen.getAllByAltText('IMG_102.JPG')).toHaveLength(1);
    expect(screen.queryByTestId('load-more-person-assets-btn')).not.toBeInTheDocument();
  });

  it('toggles Favorite/Pin on Named Person card with 0ms optimistic sort reorder and in Person Detail header', async () => {
    const evie = makePerson({ id: 1, name: 'Evie', face_count: 50, is_favorite: false });
    const matt = makePerson({ id: 2, name: 'Matt', face_count: 20, is_favorite: false });

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [evie, matt],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 70,
        assigned_faces: 70,
        suggested_faces: 0,
        unnamed_clusters: 0,
        named_people: 2,
      },
    });

    let resolvePin!: (p: PersonSummaryOut) => void;
    const pinPromise = new Promise<PersonSummaryOut>((res) => {
      resolvePin = res;
    });
    const updatePersonSpy = vi
      .spyOn(apiClient, 'updatePerson')
      .mockReturnValueOnce(pinPromise)
      .mockResolvedValueOnce({ ...matt, is_favorite: false });

    vi.spyOn(apiClient, 'getPerson').mockResolvedValue({
      ...matt,
      is_favorite: true,
      prototypes: [],
      suggestions: [],
      recent_faces: [],
    });
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    const grid = await screen.findByTestId('named-people-grid');
    // Initially Evie (50 faces) comes before Matt (20 faces)
    let cards = within(grid).getAllByTestId(/^person-card-/);
    expect(cards.map((c) => c.getAttribute('data-testid'))).toEqual([
      'person-card-1',
      'person-card-2',
    ]);

    // Click Star/Pin on Matt -> 0ms optimistic reorder moves Matt FIRST!
    const pinMattBtn = screen.getByTestId('person-favorite-btn-2');
    fireEvent.click(pinMattBtn);

    cards = within(grid).getAllByTestId(/^person-card-/);
    expect(cards.map((c) => c.getAttribute('data-testid'))).toEqual([
      'person-card-2',
      'person-card-1',
    ]);
    expect(screen.getByTestId('person-favorite-btn-2')).toHaveAttribute('aria-pressed', 'true');
    expect(updatePersonSpy).toHaveBeenCalledWith(2, { is_favorite: true });

    resolvePin({ ...matt, is_favorite: true });
    expect(await screen.findByTestId('people-toast')).toHaveTextContent(/Pinned "Matt"/i);

    // Open Matt's detail view and unpin from Person Detail header
    fireEvent.click(within(screen.getByTestId('person-card-2')).getByText('Matt'));
    const detailFavBtn = await screen.findByTestId('person-detail-favorite-btn');
    expect(detailFavBtn).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(detailFavBtn);
    await waitFor(() => {
      expect(updatePersonSpy).toHaveBeenLastCalledWith(2, { is_favorite: false });
      expect(screen.getByTestId('person-detail-favorite-btn')).toHaveAttribute(
        'aria-pressed',
        'false',
      );
    });
  });

  it('filters Named People live via search input and assigns unnamed clusters via searchable combobox', async () => {
    const people = [
      makePerson({ id: 1, name: 'Evie', is_favorite: true }),
      makePerson({ id: 2, name: 'Matt' }),
      makePerson({ id: 3, name: 'Zachary' }),
    ];
    const cluster10 = makeCluster(10);

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people,
      clusters: [cluster10],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 65,
        assigned_faces: 60,
        suggested_faces: 0,
        unnamed_clusters: 1,
        named_people: 3,
      },
    });
    const nameClusterSpy = vi.spyOn(apiClient, 'nameCluster').mockResolvedValue({
      person: { ...people[2]!, face_count: 25, asset_count: 23 },
      batch_uuid: 'batch-assign-zach',
    });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    // 1. Live filter in Named People header
    const searchInput = await screen.findByTestId('people-search-input');
    fireEvent.change(searchInput, { target: { value: 'zac' } });

    expect(screen.getByTestId('person-card-3')).toBeInTheDocument();
    expect(screen.queryByTestId('person-card-1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('person-card-2')).not.toBeInTheDocument();

    // No-match state + Clear filter
    fireEvent.change(searchInput, { target: { value: 'nobody-here' } });
    expect(screen.getByTestId('people-search-empty')).toBeInTheDocument();
    fireEvent.click(within(screen.getByTestId('people-search-empty')).getByRole('button', { name: /Clear filter/i }));
    expect(screen.getByTestId('person-card-1')).toBeInTheDocument();
    expect(screen.getByTestId('person-card-3')).toBeInTheDocument();

    // 2. Unified smart combobox on cluster #10 (single input filters existing people & creates new)
    const clusterCard = screen.getByTestId('cluster-card-10');
    expect(clusterCard.querySelectorAll('input[type="text"]')).toHaveLength(1);
    expect(
      within(clusterCard).queryByLabelText('Assign cluster 10 to existing person'),
    ).not.toBeInTheDocument();
    const combo = within(clusterCard).getByLabelText('Name cluster 10');
    fireEvent.focus(combo);
    fireEvent.change(combo, { target: { value: 'za' } });

    const listbox = within(clusterCard).getByRole('listbox');
    expect(within(listbox).getByRole('option', { name: /Zachary/i })).toBeInTheDocument();
    expect(within(listbox).queryByRole('option', { name: /Evie/i })).not.toBeInTheDocument();

    // Selecting Zachary from the unified combobox immediately assigns cluster #10
    fireEvent.mouseDown(within(listbox).getByRole('option', { name: /Zachary/i }));

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(10, {
        person_id: 3,
        sample_face_ids: [4010],
      });
      expect(screen.queryByTestId('cluster-card-10')).not.toBeInTheDocument();
    });
  });

  it('batch-hides selected Unnamed Face Groups with Shift+click range selection and Clear', async () => {
    const clusters = [makeCluster(11), makeCluster(12), makeCluster(13), makeCluster(14)];
    const overview: PeopleOverviewResponse = {
      people: [makePerson({ id: 1, name: 'Evie' })],
      clusters,
      ignored_cluster_count: 0,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 40,
        assigned_faces: 20,
        suggested_faces: 0,
        unnamed_clusters: 4,
        named_people: 1,
        ignored_clusters: 0,
      },
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(overview);
    const ignoreSpy = vi.spyOn(apiClient, 'ignoreCluster').mockImplementation(async (id) => ({
      batch_uuid: `batch-ignore-${id}`,
      cluster_id: id,
      resolved_cluster_id: id,
    }));

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    // Select #11, then Shift+click #13 -> selects #11, #12, #13 (3 selected)
    fireEvent.click(await screen.findByTestId('select-cluster-checkbox-11'));
    fireEvent.click(screen.getByTestId('select-cluster-checkbox-13'), { shiftKey: true });

    const bulkBar = screen.getByTestId('batch-clusters-bar');
    expect(bulkBar).toHaveTextContent('3 selected');
    expect(screen.getByTestId('hide-selected-clusters-btn')).toHaveTextContent(
      'Hide Selected Groups (3)',
    );

    // Clear resets selection
    fireEvent.click(screen.getByTestId('clear-cluster-selection-btn'));
    expect(screen.queryByTestId('batch-clusters-bar')).not.toBeInTheDocument();

    // Re-select #11..#13 and click Hide Selected Groups (3)
    fireEvent.click(screen.getByTestId('select-cluster-checkbox-11'));
    fireEvent.click(screen.getByTestId('select-cluster-checkbox-13'), { shiftKey: true });
    fireEvent.click(screen.getByTestId('hide-selected-clusters-btn'));

    // 0ms optimistic removal of 11, 12, 13 while #14 remains
    expect(screen.queryByTestId('cluster-card-11')).not.toBeInTheDocument();
    expect(screen.queryByTestId('cluster-card-12')).not.toBeInTheDocument();
    expect(screen.queryByTestId('cluster-card-13')).not.toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-14')).toBeInTheDocument();
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('3');

    await waitFor(() => {
      expect(ignoreSpy).toHaveBeenCalledTimes(3);
      expect(ignoreSpy).toHaveBeenCalledWith(11, { sample_face_ids: [4011] });
      expect(ignoreSpy).toHaveBeenCalledWith(12, { sample_face_ids: [4012] });
      expect(ignoreSpy).toHaveBeenCalledWith(13, { sample_face_ids: [4013] });
    });
  });

  it('supports Shift+click range selection on Faces tab split checkboxes in Person Detail', async () => {
    const evie = makePerson({ id: 1, name: 'Evie' });
    const faces = [makeFace(801), makeFace(802), makeFace(803), makeFace(804), makeFace(805)];

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [evie],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 5,
        assigned_faces: 5,
        suggested_faces: 0,
        unnamed_clusters: 0,
        named_people: 1,
      },
    });
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue({
      ...evie,
      prototypes: [],
      suggestions: [],
      recent_faces: faces,
    });
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });
    const splitSpy = vi.spyOn(apiClient, 'splitPerson').mockResolvedValue({
      new_person: makePerson({ id: 9, name: 'Cousin' }),
      batch_uuid: 'batch-split-range',
    });

    render(<PeopleView initialPersonId={1} onOpenLoupeWithAssets={vi.fn()} />);

    fireEvent.click(await screen.findByRole('tab', { name: 'faces' }));
    const cb802 = await screen.findByTestId('face-split-checkbox-802');
    const cb804 = screen.getByTestId('face-split-checkbox-804');

    // Click 802, then Shift+click 804 -> selects [802, 803, 804]
    fireEvent.click(cb802);
    fireEvent.click(cb804, { shiftKey: true });

    expect(screen.getByTestId('face-split-checkbox-802')).toBeChecked();
    expect(screen.getByTestId('face-split-checkbox-803')).toBeChecked();
    expect(screen.getByTestId('face-split-checkbox-804')).toBeChecked();
    expect(screen.getByTestId('face-split-checkbox-801')).not.toBeChecked();
    expect(screen.getByText('3 faces selected')).toBeInTheDocument();

    const splitInput = screen.getByLabelText('Split new person name');
    fireEvent.change(splitInput, { target: { value: 'Cousin' } });
    fireEvent.submit(splitInput.closest('form')!);

    await waitFor(() => {
      expect(splitSpy).toHaveBeenCalledWith(1, {
        face_ids: [802, 803, 804],
        new_person_name: 'Cousin',
        add_negative_constraint: true,
      });
    });
  });
});

describe('DuplicatesView UX Smarts (A3, B4)', () => {
  it('supports offset pagination with Load More Groups button', async () => {
    const page1 = [
      makeDuplicateGroup('dup-1', 'exact', 100, [1]),
      makeDuplicateGroup('dup-2', 'near', 200, [2]),
    ];
    const page2 = [makeDuplicateGroup('dup-3', 'near', 300, [3])];

    const getGroupsSpy = vi
      .spyOn(apiClient, 'getDuplicateGroups')
      .mockResolvedValueOnce({ items: page1, total_count: 3 })
      .mockResolvedValueOnce({ items: page2, total_count: 3 });

    render(<DuplicatesView />);

    expect(await screen.findByTestId('duplicate-group-dup-1')).toBeInTheDocument();
    expect(screen.getByTestId('duplicate-group-dup-2')).toBeInTheDocument();
    expect(screen.getByTestId('duplicates-progress')).toHaveTextContent('Showing 2 of 3 groups');

    const loadMoreBtn = screen.getByTestId('load-more-duplicates-btn');
    fireEvent.click(loadMoreBtn);

    expect(await screen.findByTestId('duplicate-group-dup-3')).toBeInTheDocument();
    expect(getGroupsSpy).toHaveBeenNthCalledWith(2, {
      type: 'all',
      limit: 30,
      offset: 2,
    });
    expect(screen.queryByTestId('load-more-duplicates-btn')).not.toBeInTheDocument();
  });

  it('auto-keeps recommended best strictly for Exact Copies with inline confirmation and supports batch Undo', async () => {
    const exact1 = makeDuplicateGroup('dup-exact-1', 'exact', 100, [11]);
    const exact2 = makeDuplicateGroup('dup-exact-2', 'exact', 200, [12]);
    const near1 = makeDuplicateGroup('dup-near-1', 'near', 300, [13]);

    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({
      items: [exact1, exact2, near1],
      total_count: 3,
    });

    const pickBestSpy = vi
      .spyOn(apiClient, 'pickBestInDuplicateGroup')
      .mockImplementation(async (payload) => ({
        best_asset_id: payload.best_asset_id,
        hidden_asset_ids: payload.asset_ids.filter((id) => id !== payload.best_asset_id),
        resolved_pair_count: 1,
      }));
    const patchAssetSpy = vi
      .spyOn(apiClient, 'patchAsset')
      .mockResolvedValue({} as AssetDetail);
    const resolveDupSpy = vi
      .spyOn(apiClient, 'resolveDuplicate')
      .mockResolvedValue({ pair_id: 11, status: 'kept_both' });

    render(<DuplicatesView />);

    const autoKeepBtn = await screen.findByTestId('auto-keep-exact-btn');
    expect(autoKeepBtn).toHaveTextContent('Auto-Keep Recommended (Exact Copies · 2)');

    // Clicking opens inline confirmation without immediately mutating
    fireEvent.click(autoKeepBtn);
    const confirmBar = screen.getByTestId('auto-keep-exact-confirm');
    expect(confirmBar).toHaveTextContent(/2 exact copy groups/i);
    expect(confirmBar).toHaveTextContent(/Near duplicates will not be touched/i);
    expect(pickBestSpy).not.toHaveBeenCalled();

    // Confirm executes ONLY on the 2 exact groups, never touching near1
    fireEvent.click(screen.getByTestId('confirm-auto-keep-exact-btn'));

    await waitFor(() => {
      expect(pickBestSpy).toHaveBeenCalledTimes(2);
      expect(screen.queryByTestId('duplicate-group-dup-exact-1')).not.toBeInTheDocument();
      expect(screen.queryByTestId('duplicate-group-dup-exact-2')).not.toBeInTheDocument();
    });
    expect(pickBestSpy).toHaveBeenCalledWith({
      asset_ids: [100, 101],
      best_asset_id: 100,
      hide_others: true,
      mark_pick: true,
    });
    expect(pickBestSpy).toHaveBeenCalledWith({
      asset_ids: [200, 201],
      best_asset_id: 200,
      hide_others: true,
      mark_pick: true,
    });
    // Near duplicate group MUST remain untouched
    expect(screen.getByTestId('duplicate-group-dup-near-1')).toBeInTheDocument();

    // Undo toast reverses the batch and restores both exact groups
    const undoBtn = screen.getByTestId('duplicates-undo-btn');
    fireEvent.click(undoBtn);

    await waitFor(() => {
      expect(patchAssetSpy).toHaveBeenCalledWith(101, { is_hidden: false });
      expect(patchAssetSpy).toHaveBeenCalledWith(201, { is_hidden: false });
      expect(patchAssetSpy).toHaveBeenCalledWith(100, { flag: 'none' });
      expect(patchAssetSpy).toHaveBeenCalledWith(200, { flag: 'none' });
      expect(resolveDupSpy).toHaveBeenCalledWith(11, 'keep_both');
      expect(resolveDupSpy).toHaveBeenCalledWith(12, 'keep_both');
      expect(screen.getByTestId('duplicate-group-dup-exact-1')).toBeInTheDocument();
      expect(screen.getByTestId('duplicate-group-dup-exact-2')).toBeInTheDocument();
    });
  });

  it('shows Undo toast on single Keep This One and Ignore Group actions and cleanly restores state', async () => {
    const group = makeDuplicateGroup('dup-single', 'near', 400, [41, 42]);

    vi.spyOn(apiClient, 'getDuplicateGroups').mockResolvedValue({
      items: [group],
      total_count: 1,
    });
    vi.spyOn(apiClient, 'pickBestInDuplicateGroup').mockResolvedValue({
      best_asset_id: 400,
      hidden_asset_ids: [401],
      resolved_pair_count: 2,
    });
    const patchSpy = vi.spyOn(apiClient, 'patchAsset').mockResolvedValue({} as AssetDetail);
    const resolveSpy = vi
      .spyOn(apiClient, 'resolveDuplicate')
      .mockResolvedValue({ pair_id: 41, status: 'kept_both' });

    render(<DuplicatesView />);

    const card = await screen.findByTestId('duplicate-group-dup-single');
    fireEvent.click(
      within(within(card).getByTestId('duplicate-member-400')).getByRole('button', {
        name: /Keep This One/i,
      }),
    );

    await waitFor(() => {
      expect(screen.queryByTestId('duplicate-group-dup-single')).not.toBeInTheDocument();
    });

    // Click Undo on Keep This One
    fireEvent.click(screen.getByTestId('duplicates-undo-btn'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(401, { is_hidden: false });
      expect(patchSpy).toHaveBeenCalledWith(400, { flag: 'none' });
      expect(resolveSpy).toHaveBeenCalledWith(41, 'keep_both');
      expect(resolveSpy).toHaveBeenCalledWith(42, 'keep_both');
      expect(screen.getByTestId('duplicate-group-dup-single')).toBeInTheDocument();
    });

    // Now test Ignore Group + Undo
    resolveSpy.mockClear();
    fireEvent.click(
      within(screen.getByTestId('duplicate-group-dup-single')).getByRole('button', {
        name: /Ignore Group/i,
      }),
    );
    await waitFor(() => {
      expect(resolveSpy).toHaveBeenCalledWith(41, 'ignore_pair');
      expect(resolveSpy).toHaveBeenCalledWith(42, 'ignore_pair');
      expect(screen.queryByTestId('duplicate-group-dup-single')).not.toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('duplicates-undo-btn'));
    await waitFor(() => {
      expect(resolveSpy).toHaveBeenCalledWith(41, 'keep_both');
      expect(resolveSpy).toHaveBeenCalledWith(42, 'keep_both');
      expect(screen.getByTestId('duplicate-group-dup-single')).toBeInTheDocument();
    });
  });
});
