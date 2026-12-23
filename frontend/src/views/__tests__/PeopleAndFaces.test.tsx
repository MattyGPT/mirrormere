import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiClient } from '../../api/client';
import type {
  AssetDetail,
  AssetSummary,
  FaceDetectionOut,
  PeopleOverviewResponse,
  PersonDetailOut,
  PersonSummaryOut,
} from '../../api/types';
import { EMPTY_HYBRID_SEARCH, SearchCommandBar } from '../../components/SearchCommandBar';
import { useVimRouter } from '../../keyboard/useVimRouter';
import { LoupeView } from '../LoupeView';
import { PeopleView } from '../PeopleView';
import { useState } from 'react';

const PERSON_EVIE: PersonSummaryOut = {
  id: 1,
  name: 'Evie',
  face_count: 42,
  asset_count: 38,
  suggestion_count: 2,
  cover_face_id: 501,
  cover_crop_url: '/media/face/501',
  is_favorite: true,
  created_at: '2026-12-18T14:00:00Z',
};

const PERSON_MATT: PersonSummaryOut = {
  id: 2,
  name: 'Matt',
  face_count: 30,
  asset_count: 27,
  suggestion_count: 0,
  cover_face_id: 502,
  cover_crop_url: '/media/face/502',
  is_favorite: false,
  created_at: '2026-12-18T14:00:00Z',
};

const SAMPLE_FACE_CONFIRMED: FaceDetectionOut = {
  id: 501,
  asset_id: 900,
  bbox_x: 0.15,
  bbox_y: 0.2,
  bbox_w: 0.2,
  bbox_h: 0.25,
  det_score: 0.98,
  quality_score: 0.91,
  cluster_eligible: true,
  assignment_state: 'user_confirmed',
  person_id: 1,
  person_name: 'Evie',
  suggested_person_id: null,
  suggested_person_name: null,
  suggestion_confidence: null,
  cluster_id: null,
  crop_url: '/media/face/501',
  is_exemplar: true,
};

const SAMPLE_FACE_SUGGESTED: FaceDetectionOut = {
  ...SAMPLE_FACE_CONFIRMED,
  id: 503,
  bbox_x: 0.55,
  bbox_y: 0.22,
  assignment_state: 'auto_suggested',
  person_id: null,
  person_name: null,
  suggested_person_id: 1,
  suggested_person_name: 'Evie',
  suggestion_confidence: 0.58,
  crop_url: '/media/face/503',
  is_exemplar: false,
};

const SAMPLE_FACE_UNKNOWN: FaceDetectionOut = {
  ...SAMPLE_FACE_CONFIRMED,
  id: 504,
  bbox_x: 0.72,
  bbox_y: 0.3,
  assignment_state: 'unassigned',
  person_id: null,
  person_name: null,
  suggested_person_id: null,
  suggested_person_name: null,
  suggestion_confidence: null,
  crop_url: '/media/face/504',
  is_exemplar: false,
};

const SAMPLE_FACE_IGNORED: FaceDetectionOut = {
  ...SAMPLE_FACE_UNKNOWN,
  id: 505,
  assignment_state: 'ignored_non_face',
};

const SAMPLE_ASSET: AssetSummary = {
  id: 900,
  library_id: 1,
  rel_path: '2024/Germany/IMG_900.JPG',
  filename: 'IMG_900.JPG',
  media_type: 'photo',
  width: 6000,
  height: 4000,
  aspect_ratio: 1.5,
  captured_at: '2024-10-05T18:00:00Z',
  rating: 5,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Munich',
  scene_summary: 'Evening portrait',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/micro/900.webp',
  grid_url: '/media/grid/900.webp',
};

const SAMPLE_ASSET_DETAIL: AssetDetail = {
  ...SAMPLE_ASSET,
  loupe_url: '/media/loupe/900.webp',
  original_url: '/media/original/900.jpg',
  live_video_url: null,
  byte_size: 4_000_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: [SAMPLE_FACE_CONFIRMED, SAMPLE_FACE_SUGGESTED, SAMPLE_FACE_UNKNOWN, SAMPLE_FACE_IGNORED],
};

function PeopleWithCtrlZHarness() {
  const [undoSignal, setUndoSignal] = useState(0);
  useVimRouter({
    mode: 'grid',
    pipelineOpen: false,
    onUndo: () => setUndoSignal((s) => s + 1),
  });
  return <PeopleView undoSignal={undoSignal} onOpenLoupeWithAssets={vi.fn()} />;
}

function LoupeWithFaceShortcutHarness() {
  const [facesOpen, setFacesOpen] = useState(false);
  useVimRouter({
    mode: 'loupe',
    pipelineOpen: false,
    onToggleFaces: () => setFacesOpen((v) => !v),
  });
  return (
    <LoupeView
      summary={SAMPLE_ASSET}
      detail={SAMPLE_ASSET_DETAIL}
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
      facesOverlayOpen={facesOpen}
      onToggleFacesOverlay={() => setFacesOpen((v) => !v)}
      peopleList={[PERSON_EVIE, PERSON_MATT]}
    />
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Milestone 3 People & Face Management UI', () => {
  it('names an unnamed cluster, merges two people, and triggers Ctrl+Z undo via POST /api/people/undo', async () => {
    const overview: PeopleOverviewResponse = {
      people: [PERSON_EVIE, PERSON_MATT],
      clusters: [
        {
          id: 30,
          face_count: 6,
          sample_faces: [SAMPLE_FACE_UNKNOWN],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
      ],
      latest_undo_batch_uuid: 'batch-merge-999',
      stats: {
        total_faces: 78,
        assigned_faces: 72,
        suggested_faces: 2,
        unnamed_clusters: 1,
        named_people: 2,
      },
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(overview);
    const nameClusterSpy = vi.spyOn(apiClient, 'nameCluster').mockResolvedValue({
      person: { ...PERSON_MATT, id: 3, name: 'Grandpa' },
      batch_uuid: 'batch-name-30',
    });
    const mergeSpy = vi.spyOn(apiClient, 'mergePeople').mockResolvedValue({
      target_person: PERSON_EVIE,
      batch_uuid: 'batch-merge-999',
    });
    const undoSpy = vi.spyOn(apiClient, 'undoFaceAction').mockResolvedValue({
      undone_batch_uuid: 'batch-merge-999',
      action_type: 'merge_people',
      affected_faces: 30,
      affected_people: 2,
    });

    render(<PeopleWithCtrlZHarness />);

    // 1. Name unnamed cluster #30
    const clusterInput = await screen.findByLabelText('Name cluster 30');
    fireEvent.change(clusterInput, { target: { value: 'Grandpa' } });
    fireEvent.submit(clusterInput.closest('form')!);

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(30, {
        name: 'Grandpa',
        sample_face_ids: [504],
      });
    });

    // 2. Select Evie & Matt and merge into Evie
    fireEvent.click(screen.getByLabelText('Select Evie for merge'));
    fireEvent.click(screen.getByLabelText('Select Matt for merge'));

    const mergeBar = await screen.findByTestId('merge-selected-bar');
    fireEvent.click(within(mergeBar).getByRole('button', { name: 'Merge Selected' }));

    await waitFor(() => {
      expect(mergeSpy).toHaveBeenCalledWith({
        source_person_ids: [2],
        target_person_id: 1,
      });
    });

    // 3. Trigger Ctrl+Z undo
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true });

    await waitFor(() => {
      expect(undoSpy).toHaveBeenCalledWith('batch-merge-999');
    });
    expect(await screen.findByTestId('people-toast')).toHaveTextContent(/Undid person merge/i);
  });

  it('confirms & rejects suggestions on Person Detail and splits selected faces into a new person', async () => {
    const personDetail: PersonDetailOut = {
      ...PERSON_EVIE,
      prototypes: [{ id: 1, prototype_type: 'primary_centroid', source_face_id: 501, face_count: 42 }],
      suggestions: [
        SAMPLE_FACE_SUGGESTED,
        { ...SAMPLE_FACE_SUGGESTED, id: 506, crop_url: '/media/face/506' },
      ],
      recent_faces: [
        SAMPLE_FACE_CONFIRMED,
        { ...SAMPLE_FACE_CONFIRMED, id: 507, is_exemplar: false, crop_url: '/media/face/507' },
      ],
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [PERSON_EVIE],
      clusters: [],
      latest_undo_batch_uuid: 'batch-1',
      stats: {
        total_faces: 44,
        assigned_faces: 42,
        suggested_faces: 2,
        unnamed_clusters: 0,
        named_people: 1,
      },
    });
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue(personDetail);
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: [SAMPLE_ASSET],
      next_cursor: null,
      total_count: 1,
    });

    const confirmSpy = vi.spyOn(apiClient, 'confirmFace').mockResolvedValue({
      face: { ...SAMPLE_FACE_SUGGESTED, assignment_state: 'user_confirmed', person_id: 1 },
      batch_uuid: 'b-confirm',
    });
    const rejectSpy = vi.spyOn(apiClient, 'rejectFace').mockResolvedValue({
      face: { ...SAMPLE_FACE_SUGGESTED, id: 506, assignment_state: 'unassigned' },
      batch_uuid: 'b-reject',
    });
    const splitSpy = vi.spyOn(apiClient, 'splitPerson').mockResolvedValue({
      new_person: { ...PERSON_EVIE, id: 9, name: 'Evie Twin' },
      batch_uuid: 'b-split',
    });

    render(<PeopleView initialPersonId={1} onOpenLoupeWithAssets={vi.fn()} />);

    expect(await screen.findByTestId('suggestions-ribbon')).toBeInTheDocument();

    // Confirm suggestion 503
    fireEvent.click(screen.getByLabelText('Confirm suggestion 503'));
    await waitFor(() => {
      expect(confirmSpy).toHaveBeenCalledWith(503);
    });

    // Reject suggestion 506 ("Not This Person")
    fireEvent.click(screen.getByLabelText('Not This Person 506'));
    await waitFor(() => {
      expect(rejectSpy).toHaveBeenCalledWith(506, { person_id: 1 });
    });

    // Switch to Faces tab & split face 507 into "Evie Twin"
    fireEvent.click(screen.getByRole('tab', { name: 'faces' }));
    const selectFace507 = await screen.findByLabelText('Select face 507 for split');
    fireEvent.click(selectFace507);

    const splitInput = screen.getByLabelText('Split new person name');
    fireEvent.change(splitInput, { target: { value: 'Evie Twin' } });
    fireEvent.submit(splitInput.closest('form')!);

    await waitFor(() => {
      expect(splitSpy).toHaveBeenCalledWith(1, {
        face_ids: [507],
        new_person_name: 'Evie Twin',
        add_negative_constraint: true,
      });
    });
  });

  it('Loupe f shortcut toggles face bounding-box overlay and assigns/ignores faces via popover', async () => {
    const assignSpy = vi.spyOn(apiClient, 'assignFace').mockResolvedValue({
      face: {
        ...SAMPLE_FACE_UNKNOWN,
        assignment_state: 'user_confirmed',
        person_id: 2,
        person_name: 'Matt',
      },
      batch_uuid: 'b-assign',
    });
    const ignoreSpy = vi.spyOn(apiClient, 'ignoreFace').mockResolvedValue({
      face: { ...SAMPLE_FACE_SUGGESTED, assignment_state: 'ignored_non_face' },
      batch_uuid: 'b-ignore',
    });

    render(<LoupeWithFaceShortcutHarness />);

    expect(screen.queryByTestId('loupe-face-overlay')).not.toBeInTheDocument();

    // Press 'f' to show face overlay
    fireEvent.keyDown(window, { key: 'f' });

    expect(await screen.findByTestId('loupe-face-overlay')).toBeInTheDocument();
    const evieBox = screen.getByTestId('face-box-501');
    expect(evieBox).toBeInTheDocument();
    expect(evieBox).toHaveTextContent('Evie');
    expect(screen.getByTestId('face-box-503')).toBeInTheDocument();
    expect(screen.getByTestId('face-box-504')).toBeInTheDocument();
    // Ignored non-face box must remain hidden
    expect(screen.queryByTestId('face-box-505')).not.toBeInTheDocument();

    // Click unknown face #504 and assign to existing person "Matt"
    fireEvent.click(screen.getByTestId('face-box-504'));
    const assignInput = await screen.findByLabelText('Assign face to person');
    fireEvent.change(assignInput, { target: { value: 'Matt' } });
    fireEvent.submit(assignInput.closest('form')!);

    await waitFor(() => {
      expect(assignSpy).toHaveBeenCalledWith(504, { person_id: 2 });
    });

    // Click suggested face #503 and click Not a Face
    fireEvent.click(screen.getByTestId('face-box-503'));
    const popover = await screen.findByTestId('face-popover');
    fireEvent.click(within(popover).getByRole('button', { name: /Not a Face/i }));

    await waitFor(() => {
      expect(ignoreSpy).toHaveBeenCalledWith(503);
      expect(screen.queryByTestId('face-box-503')).not.toBeInTheDocument();
    });
  });

  it('SearchCommandBar supports multi-person person_ids AND filtering', async () => {
    vi.spyOn(apiClient, 'getSearchFacets').mockResolvedValue({
      cameras: [],
      lenses: [],
      countries: ['Germany'],
      regions: [],
      cities: [],
      tags: [],
      years: [2024],
      media_types: ['photo'],
      people: [
        { id: 1, name: 'Evie', asset_count: 38 },
        { id: 2, name: 'Matt', asset_count: 27 },
      ],
    });

    const searchSpy = vi.spyOn(apiClient, 'search').mockResolvedValue({
      items: [SAMPLE_ASSET],
      total_count: 5,
      mode: 'hybrid',
      query_ms: 9.2,
      next_cursor: null,
    });

    render(
      <SearchCommandBar
        open
        initialSearch={EMPTY_HYBRID_SEARCH}
        libraryId={null}
        onClose={vi.fn()}
        onApplySearch={vi.fn()}
      />,
    );

    const peopleSection = await screen.findByTestId('search-people-facets');
    fireEvent.click(within(peopleSection).getByRole('button', { name: /Evie/i }));
    fireEvent.click(within(peopleSection).getByRole('button', { name: /Matt/i }));

    await waitFor(() => {
      expect(searchSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          person_ids: [1, 2],
        }),
      );
    });
  });

  it('paginates 60+ unnamed face groups to 24 initially, loads more on click, and sets loading="lazy" on face portraits', async () => {
    const manyClusters = Array.from({ length: 62 }, (_, idx) => {
      const cid = idx + 1;
      const fid = 1000 + cid;
      return {
        id: cid,
        face_count: 5,
        sample_faces: [
          {
            ...SAMPLE_FACE_UNKNOWN,
            id: fid,
            cluster_id: cid,
            crop_url: `/media/face/${fid}`,
          },
        ],
        suggested_person_id: null,
        suggested_person_name: null,
        suggestion_confidence: null,
      };
    });

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [PERSON_EVIE],
      clusters: manyClusters,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 352,
        assigned_faces: 42,
        suggested_faces: 0,
        unnamed_clusters: 62,
        named_people: 1,
      },
    });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    // First page renders exactly 24 unnamed cluster cards
    expect(await screen.findByTestId('cluster-card-1')).toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-24')).toBeInTheDocument();
    expect(screen.queryByTestId('cluster-card-25')).not.toBeInTheDocument();
    expect(screen.getByTestId('unnamed-groups-progress')).toHaveTextContent('Showing 24 of 62');

    // Named person cover + unnamed cluster face images all have loading="lazy" & decoding="async"
    const evieImg = screen.getByAltText('Evie');
    expect(evieImg).toHaveAttribute('loading', 'lazy');
    expect(evieImg).toHaveAttribute('decoding', 'async');

    const clusterFaceImg = screen.getByAltText('Cluster 1 face 1001');
    expect(clusterFaceImg).toHaveAttribute('loading', 'lazy');
    expect(clusterFaceImg).toHaveAttribute('decoding', 'async');

    // Clicking "Load More Groups" reveals the next 24 (48 total)
    const loadMoreBtn = screen.getByTestId('load-more-clusters-btn');
    expect(loadMoreBtn).toHaveTextContent(/Load More Groups/i);
    fireEvent.click(loadMoreBtn);

    expect(await screen.findByTestId('cluster-card-48')).toBeInTheDocument();
    expect(screen.queryByTestId('cluster-card-49')).not.toBeInTheDocument();
    expect(screen.getByTestId('unnamed-groups-progress')).toHaveTextContent('Showing 48 of 62');

    // Clicking again reveals the remaining 14 (62 total) and removes the button
    fireEvent.click(screen.getByTestId('load-more-clusters-btn'));
    expect(await screen.findByTestId('cluster-card-62')).toBeInTheDocument();
    expect(screen.queryByTestId('load-more-clusters-btn')).not.toBeInTheDocument();
  });

  it('immediately displays newly named person in Named People & Pets from POST response without blocking on getPeople refetch', async () => {
    const getPeopleSpy = vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [],
      clusters: [
        {
          id: 1,
          entity_type: 'person',
          face_count: 700,
          sample_faces: [SAMPLE_FACE_UNKNOWN],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
        {
          id: 2,
          entity_type: 'person',
          face_count: 15,
          sample_faces: [{ ...SAMPLE_FACE_UNKNOWN, id: 599 }],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
      ],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 715,
        assigned_faces: 0,
        suggested_faces: 0,
        unnamed_clusters: 2,
        named_people: 0,
      },
    });

    const elena: PersonSummaryOut = {
      id: 42,
      name: 'Elena',
      entity_type: 'person',
      face_count: 700,
      asset_count: 685,
      suggestion_count: 0,
      cover_face_id: 504,
      cover_crop_url: '/media/face/504',
      is_favorite: false,
      created_at: '2026-12-22T17:00:00Z',
    };

    const nameClusterSpy = vi.spyOn(apiClient, 'nameCluster').mockResolvedValue({
      person: elena,
      batch_uuid: 'batch-elena-700',
    });
    const ignoreClusterSpy = vi.spyOn(apiClient, 'ignoreCluster').mockResolvedValue({
      batch_uuid: 'batch-ignore-2',
    });
    const onPeopleChanged = vi.fn();

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} onPeopleChanged={onPeopleChanged} />);

    // Initial mount fetches once
    const clusterInput = await screen.findByLabelText('Name cluster 1');
    expect(getPeopleSpy).toHaveBeenCalledTimes(1);

    // Name the 700-face cluster
    fireEvent.change(clusterInput, { target: { value: 'Elena' } });
    fireEvent.submit(clusterInput.closest('form')!);

    // Elena appears immediately in Named People & Pets and cluster #1 disappears — with ZERO extra getPeople() calls!
    const elenaCard = await screen.findByTestId('person-card-42');
    expect(elenaCard).toHaveTextContent('Elena');
    expect(elenaCard).toHaveTextContent('685 photos');
    expect(screen.queryByTestId('cluster-card-1')).not.toBeInTheDocument();
    expect(nameClusterSpy).toHaveBeenCalledWith(1, {
      name: 'Elena',
      sample_face_ids: [504],
    });
    expect(onPeopleChanged).toHaveBeenLastCalledWith([elena]);
    expect(getPeopleSpy).toHaveBeenCalledTimes(1);

    // Ignoring cluster #2 also removes it immediately without calling getPeople()
    const cluster2Card = screen.getByTestId('cluster-card-2');
    fireEvent.click(within(cluster2Card).getByRole('button', { name: /Ignore/i }));

    await waitFor(() => {
      expect(ignoreClusterSpy).toHaveBeenCalledWith(2, { sample_face_ids: [599] });
      expect(screen.queryByTestId('cluster-card-2')).not.toBeInTheDocument();
    });
    expect(getPeopleSpy).toHaveBeenCalledTimes(1);
  });

  it('optimistically moves named cluster into Named People & Pets at 0ms with saving indicator and rolls back cleanly on error', async () => {
    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [],
      clusters: [
        {
          id: 7,
          entity_type: 'person',
          face_count: 61,
          sample_faces: [SAMPLE_FACE_UNKNOWN],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
        {
          id: 8,
          entity_type: 'person',
          face_count: 14,
          sample_faces: [{ ...SAMPLE_FACE_UNKNOWN, id: 590 }],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
      ],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 75,
        assigned_faces: 0,
        suggested_faces: 0,
        unnamed_clusters: 2,
        named_people: 0,
      },
    });

    let resolveFirst!: (value: { person: PersonSummaryOut; batch_uuid: string }) => void;
    let rejectSecond!: (reason?: unknown) => void;
    const firstPromise = new Promise<{ person: PersonSummaryOut; batch_uuid: string }>((res) => {
      resolveFirst = res;
    });
    const secondPromise = new Promise<{ person: PersonSummaryOut; batch_uuid: string }>((_, rej) => {
      rejectSecond = rej;
    });

    vi.spyOn(apiClient, 'nameCluster')
      .mockReturnValueOnce(firstPromise)
      .mockReturnValueOnce(secondPromise);

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    const input7 = await screen.findByLabelText('Name cluster 7');
    fireEvent.change(input7, { target: { value: 'Nadia' } });
    fireEvent.submit(input7.closest('form')!);

    // 0ms optimistic: Nadia appears IMMEDIATELY with Saving… badge before POST resolves!
    expect(screen.queryByTestId('cluster-card-7')).not.toBeInTheDocument();
    expect(screen.getByText('Nadia')).toBeInTheDocument();
    expect(screen.getByTestId('person-saving-indicator')).toHaveTextContent('Saving…');

    // Resolve POST -> replaces temp card with authoritative server card & removes Saving…
    resolveFirst({
      person: {
        id: 77,
        name: 'Nadia',
        entity_type: 'person',
        face_count: 61,
        asset_count: 58,
        suggestion_count: 0,
        cover_face_id: 504,
        cover_crop_url: '/media/face/504',
        is_favorite: false,
        created_at: '2026-12-22T17:45:00Z',
      },
      batch_uuid: 'batch-nadia',
    });

    const authoritativeCard = await screen.findByTestId('person-card-77');
    expect(authoritativeCard).toHaveTextContent('58 photos');
    expect(screen.queryByTestId('person-saving-indicator')).not.toBeInTheDocument();

    // Now test failure rollback on cluster 8
    const input8 = screen.getByLabelText('Name cluster 8');
    fireEvent.change(input8, { target: { value: 'BrokenSave' } });
    fireEvent.submit(input8.closest('form')!);

    expect(screen.queryByTestId('cluster-card-8')).not.toBeInTheDocument();
    expect(screen.getByText('BrokenSave')).toBeInTheDocument();

    rejectSecond(new Error('500 Server Error'));

    // Rolls back cleanly: cluster 8 returns with draft preserved, optimistic card removed, error toast shown
    const restoredInput8 = await screen.findByLabelText('Name cluster 8');
    expect(restoredInput8).toHaveValue('BrokenSave');
    expect(screen.queryByText('BrokenSave')).not.toBeInTheDocument();
    expect(screen.getByTestId('people-toast')).toHaveTextContent(/Failed to name "BrokenSave"/i);
  });

  it('sends sample_face_ids, preserves typing across silent refreshes, and shows plain-English recovery on stale cluster errors', async () => {
    const initialOverview: PeopleOverviewResponse = {
      people: [PERSON_EVIE],
      clusters: [
        {
          id: 72301,
          entity_type: 'person',
          face_count: 12,
          representative_face_id: 901,
          sample_faces: [SAMPLE_FACE_UNKNOWN],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
      ],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 54,
        assigned_faces: 42,
        suggested_faces: 0,
        unnamed_clusters: 1,
        named_people: 1,
      },
    };

    const renumberedOverview: PeopleOverviewResponse = {
      ...initialOverview,
      clusters: [
        {
          id: 72999,
          entity_type: 'person',
          face_count: 15,
          representative_face_id: 901,
          sample_faces: [SAMPLE_FACE_UNKNOWN],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
      ],
    };

    const getPeopleSpy = vi
      .spyOn(apiClient, 'getPeople')
      .mockResolvedValueOnce(initialOverview)
      .mockResolvedValueOnce(renumberedOverview)
      .mockResolvedValueOnce({
        ...initialOverview,
        clusters: [],
        stats: { ...initialOverview.stats, unnamed_clusters: 0 },
      });

    const nameClusterSpy = vi
      .spyOn(apiClient, 'nameCluster')
      .mockRejectedValueOnce(new ApiError(404, 'Face cluster 72999 not found'));

    const { rerender } = render(
      <PeopleView refreshSignal={0} onOpenLoupeWithAssets={vi.fn()} />,
    );

    // User starts typing into cluster 72301
    const input = await screen.findByLabelText('Name cluster 72301');
    fireEvent.change(input, { target: { value: 'Luke Evankovich' } });
    expect(input).toHaveValue('Luke Evankovich');

    // Background SSE refreshSignal arrives while user is typing (cluster renumbered 72301 -> 72999)
    rerender(<PeopleView refreshSignal={1} onOpenLoupeWithAssets={vi.fn()} />);

    // Typed draft migrates cleanly to the updated cluster card without clobbering user input!
    const migratedInput = await screen.findByLabelText('Name cluster 72999');
    expect(migratedInput).toHaveValue('Luke Evankovich');

    // Submit Name: sends deduplicated sample_face_ids (including representative_face_id)
    fireEvent.submit(migratedInput.closest('form')!);

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenCalledWith(72999, {
        name: 'Luke Evankovich',
        sample_face_ids: [504, 901],
      });
    });

    // Stale 404 shows plain-English message (never raw "ApiError: Face cluster ... not found") and auto-refreshes
    const toast = await screen.findByTestId('people-toast');
    expect(toast.textContent).not.toMatch(/ApiError|Face cluster 72999 not found/i);
    expect(toast.textContent).toMatch(/refreshed/i);
    await waitFor(() => {
      expect(getPeopleSpy).toHaveBeenCalledTimes(3);
      expect(screen.queryByTestId('cluster-card-72999')).not.toBeInTheDocument();
    });
  });

  it('toggles Hidden Groups panel, increments count on Ignore, restores optimistically with rollback on error, names hidden groups, and paginates', async () => {
    const hiddenCluster1 = {
      id: 801,
      entity_type: 'person' as const,
      face_count: 5,
      representative_face_id: 8101,
      sample_faces: [
        {
          ...SAMPLE_FACE_IGNORED,
          id: 8101,
          cluster_id: 801,
          crop_url: '/media/face/8101',
        },
      ],
      suggested_person_id: null,
      suggested_person_name: null,
      suggestion_confidence: null,
    };
    const hiddenCluster2 = {
      id: 802,
      entity_type: 'person' as const,
      face_count: 3,
      representative_face_id: 8102,
      sample_faces: [
        {
          ...SAMPLE_FACE_IGNORED,
          id: 8102,
          cluster_id: 802,
          crop_url: '/media/face/8102',
        },
      ],
      suggested_person_id: null,
      suggested_person_name: null,
      suggestion_confidence: null,
    };
    const hiddenCluster3 = {
      id: 803,
      entity_type: 'person' as const,
      face_count: 2,
      representative_face_id: 8103,
      sample_faces: [
        {
          ...SAMPLE_FACE_IGNORED,
          id: 8103,
          cluster_id: 803,
          crop_url: '/media/face/8103',
        },
      ],
      suggested_person_id: null,
      suggested_person_name: null,
      suggestion_confidence: null,
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [PERSON_EVIE],
      clusters: [
        {
          id: 40,
          entity_type: 'person',
          face_count: 4,
          sample_faces: [{ ...SAMPLE_FACE_UNKNOWN, id: 4001, cluster_id: 40 }],
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
        },
      ],
      ignored_cluster_count: 2,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 46,
        assigned_faces: 42,
        suggested_faces: 0,
        unnamed_clusters: 1,
        named_people: 1,
        ignored_clusters: 2,
      },
    });

    const ignoreSpy = vi.spyOn(apiClient, 'ignoreCluster').mockResolvedValue({
      batch_uuid: 'batch-ignore-40',
      cluster_id: 40,
      resolved_cluster_id: 40,
    });

    const getIgnoredSpy = vi
      .spyOn(apiClient, 'getIgnoredClusters')
      .mockResolvedValueOnce({
        clusters: [hiddenCluster1, hiddenCluster2],
        total_count: 3,
        limit: 24,
        offset: 0,
      })
      .mockResolvedValueOnce({
        clusters: [hiddenCluster3],
        total_count: 3,
        limit: 24,
        offset: 2,
      });

    let resolveRestore!: (val: {
      cluster: typeof hiddenCluster1;
      batch_uuid: string;
      cluster_id: number;
      resolved_cluster_id: number;
      restored_faces: number;
    }) => void;
    const restorePromise = new Promise<{
      cluster: typeof hiddenCluster1;
      batch_uuid: string;
      cluster_id: number;
      resolved_cluster_id: number;
      restored_faces: number;
    }>((res) => {
      resolveRestore = res;
    });

    const unignoreSpy = vi
      .spyOn(apiClient, 'unignoreCluster')
      .mockReturnValueOnce(restorePromise)
      .mockRejectedValueOnce(new Error('500 Restore Failed'));

    const nameClusterSpy = vi.spyOn(apiClient, 'nameCluster').mockResolvedValue({
      person: {
        ...PERSON_MATT,
        id: 88,
        name: 'Sam',
        face_count: 2,
        asset_count: 2,
      },
      batch_uuid: 'batch-name-hidden-803',
      cluster_id: 803,
      resolved_cluster_id: 803,
    });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    // Initial Hidden Groups badge shows 2
    const toggleBtn = await screen.findByTestId('toggle-hidden-groups-btn');
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('2');

    // Ignoring unnamed cluster #40 optimistically bumps Hidden Groups count to 3
    const cluster40 = screen.getByTestId('cluster-card-40');
    fireEvent.click(within(cluster40).getByRole('button', { name: /Ignore/i }));
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('3');
    await waitFor(() => {
      expect(ignoreSpy).toHaveBeenCalledWith(40, { sample_face_ids: [4001] });
    });

    // Click Hidden Groups toggle -> loads page 1 of hidden groups with lazy portraits
    fireEvent.click(toggleBtn);
    const hiddenSection = await screen.findByTestId('hidden-groups-section');
    expect(getIgnoredSpy).toHaveBeenCalledWith({
      entityType: 'all',
      limit: 24,
      offset: 0,
    });
    const hiddenCard801 = within(hiddenSection).getByTestId('hidden-cluster-card-801');
    expect(hiddenCard801).toHaveTextContent('Hidden');
    const hiddenImg = within(hiddenCard801).getByAltText('Hidden cluster 801 face 8101');
    expect(hiddenImg).toHaveAttribute('loading', 'lazy');

    // Pagination button loads remaining hidden cluster 803
    fireEvent.click(screen.getByTestId('load-more-hidden-clusters-btn'));
    expect(await screen.findByTestId('hidden-cluster-card-803')).toBeInTheDocument();
    expect(getIgnoredSpy).toHaveBeenLastCalledWith({
      entityType: 'all',
      limit: 24,
      offset: 2,
    });

    // 0ms optimistic Restore on hidden cluster 801
    fireEvent.click(screen.getByTestId('restore-cluster-801'));
    expect(screen.queryByTestId('hidden-cluster-card-801')).not.toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-801')).toBeInTheDocument();
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('2');

    resolveRestore({
      cluster: {
        ...hiddenCluster1,
        sample_faces: [
          { ...hiddenCluster1.sample_faces[0]!, assignment_state: 'unassigned' },
        ],
      },
      batch_uuid: 'batch-unignore-801',
      cluster_id: 801,
      resolved_cluster_id: 801,
      restored_faces: 5,
    });
    await waitFor(() => {
      expect(unignoreSpy).toHaveBeenCalledWith(801, { sample_face_ids: [8101] });
      expect(screen.getByTestId('people-toast')).toHaveTextContent(/restored/i);
    });

    // Restore failure on hidden cluster 802 rolls back cleanly
    fireEvent.click(screen.getByTestId('restore-cluster-802'));
    expect(screen.queryByTestId('hidden-cluster-card-802')).not.toBeInTheDocument();
    expect(await screen.findByTestId('hidden-cluster-card-802')).toBeInTheDocument();
    expect(screen.queryByTestId('cluster-card-802')).not.toBeInTheDocument();
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('2');
    expect(screen.getByTestId('people-toast')).toHaveTextContent(/Failed to restore/i);

    // Name hidden cluster 803 directly in place
    const nameHiddenInput = screen.getByLabelText('Name hidden cluster 803');
    fireEvent.change(nameHiddenInput, { target: { value: 'Sam' } });
    fireEvent.submit(nameHiddenInput.closest('form')!);

    expect(await screen.findByTestId('person-card-88')).toHaveTextContent('Sam');
    expect(screen.queryByTestId('hidden-cluster-card-803')).not.toBeInTheDocument();
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('1');
    expect(nameClusterSpy).toHaveBeenCalledWith(803, {
      name: 'Sam',
      sample_face_ids: [8103],
    });
  });

  it('turns the Maybe <Name> pill into a 1-click optimistic assign button on Unnamed and Hidden groups with Ctrl+Z undo and error rollback', async () => {
    const overview: PeopleOverviewResponse = {
      people: [PERSON_EVIE, PERSON_MATT],
      clusters: [
        {
          id: 51,
          entity_type: 'person',
          face_count: 7,
          representative_face_id: 5102,
          sample_faces: [
            { ...SAMPLE_FACE_UNKNOWN, id: 5101, cluster_id: 51, crop_url: '/media/face/5101' },
          ],
          suggested_person_id: 1,
          suggested_person_name: 'Evie',
          suggestion_confidence: 0.74,
        },
        {
          id: 52,
          entity_type: 'person',
          face_count: 4,
          sample_faces: [
            { ...SAMPLE_FACE_UNKNOWN, id: 5201, cluster_id: 52, crop_url: '/media/face/5201' },
          ],
          suggested_person_id: 2,
          suggested_person_name: 'Matt',
          suggestion_confidence: 0.66,
        },
        {
          id: 53,
          entity_type: 'person',
          face_count: 2,
          sample_faces: [
            { ...SAMPLE_FACE_UNKNOWN, id: 5301, cluster_id: 53, crop_url: '/media/face/5301' },
          ],
          suggested_person_id: null,
          suggested_person_name: 'Evie',
          suggestion_confidence: 0.61,
        },
      ],
      ignored_cluster_count: 1,
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 85,
        assigned_faces: 72,
        suggested_faces: 2,
        unnamed_clusters: 3,
        named_people: 2,
        ignored_clusters: 1,
      },
    };

    const hiddenCluster = {
      id: 809,
      entity_type: 'person' as const,
      face_count: 3,
      representative_face_id: 8901,
      sample_faces: [
        { ...SAMPLE_FACE_IGNORED, id: 8901, cluster_id: 809, crop_url: '/media/face/8901' },
      ],
      suggested_person_id: 1,
      suggested_person_name: 'Evie',
      suggestion_confidence: 0.71,
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(overview);
    vi.spyOn(apiClient, 'getIgnoredClusters').mockResolvedValue({
      clusters: [hiddenCluster],
      total_count: 1,
      limit: 24,
      offset: 0,
    });

    let resolveUnnamed!: (val: { person: PersonSummaryOut; batch_uuid: string }) => void;
    const unnamedPromise = new Promise<{ person: PersonSummaryOut; batch_uuid: string }>((res) => {
      resolveUnnamed = res;
    });

    const nameClusterSpy = vi
      .spyOn(apiClient, 'nameCluster')
      .mockReturnValueOnce(unnamedPromise)
      .mockRejectedValueOnce(new Error('500 Assign Failed'))
      .mockResolvedValueOnce({
        person: {
          ...PERSON_EVIE,
          face_count: 52,
          asset_count: 47,
        },
        batch_uuid: 'batch-maybe-hidden-809',
      });

    const undoSpy = vi.spyOn(apiClient, 'undoFaceAction').mockResolvedValue({
      undone_batch_uuid: 'batch-maybe-51',
      action_type: 'name_cluster',
      affected_faces: 7,
      affected_people: 1,
    });

    render(<PeopleWithCtrlZHarness />);

    // 1. Cluster #51 renders an interactive Maybe Evie button; cluster #53 (null suggested_person_id) stays non-interactive
    const maybeEvieBtn = await screen.findByRole('button', {
      name: 'Assign all 7 faces to Evie',
    });
    expect(maybeEvieBtn).toHaveTextContent('Maybe Evie');
    expect(maybeEvieBtn).toHaveAttribute('title', 'Assign all 7 faces to Evie');
    expect(
      within(screen.getByTestId('cluster-card-53')).queryByRole('button', {
        name: /Assign all 2 faces to Evie/i,
      }),
    ).not.toBeInTheDocument();
    expect(screen.getByTestId('cluster-card-53')).toHaveTextContent('Maybe Evie');

    // Click Maybe Evie -> 0ms optimistic removal & count bump + Saving indicator
    fireEvent.click(maybeEvieBtn);
    expect(screen.queryByTestId('cluster-card-51')).not.toBeInTheDocument();
    const evieCard = screen.getByTestId('person-card-1');
    expect(evieCard).toHaveTextContent('45 photos');
    expect(within(evieCard).getByTestId('person-saving-indicator')).toHaveTextContent('Saving…');

    expect(nameClusterSpy).toHaveBeenCalledWith(51, {
      person_id: 1,
      sample_face_ids: [5101, 5102],
    });

    // Resolve server response -> authoritative count, clears Saving, enables Ctrl+Z undo
    resolveUnnamed({
      person: {
        ...PERSON_EVIE,
        face_count: 49,
        asset_count: 44,
      },
      batch_uuid: 'batch-maybe-51',
    });

    await waitFor(() => {
      expect(screen.getByTestId('person-card-1')).toHaveTextContent('44 photos');
      expect(screen.queryByTestId('person-saving-indicator')).not.toBeInTheDocument();
      expect(screen.getByTestId('people-toast')).toHaveTextContent('Added face group to "Evie"');
    });

    // Ctrl+Z triggers undo for batch-maybe-51
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
    await waitFor(() => {
      expect(undoSpy).toHaveBeenCalledWith('batch-maybe-51');
    });

    // 2. Click Maybe Matt on cluster #52 -> fails and rolls back cleanly without polluting dropdown draft
    const maybeMattBtn = await screen.findByRole('button', {
      name: 'Assign all 4 faces to Matt',
    });
    fireEvent.click(maybeMattBtn);
    expect(screen.queryByTestId('cluster-card-52')).not.toBeInTheDocument();
    expect(screen.getByTestId('person-card-2')).toHaveTextContent('31 photos');

    expect(await screen.findByTestId('cluster-card-52')).toBeInTheDocument();
    expect(screen.getByTestId('person-card-2')).toHaveTextContent('27 photos');
    expect(screen.getByLabelText('Assign cluster 52 to existing person')).toHaveValue('');
    expect(screen.getByTestId('people-toast')).toHaveTextContent(/Failed to assign group/i);

    // 3. Open Hidden Groups and 1-click assign via Maybe Evie button on hidden cluster #809
    fireEvent.click(screen.getByTestId('toggle-hidden-groups-btn'));
    const hiddenMaybeBtn = await screen.findByRole('button', {
      name: 'Assign all 3 faces to Evie',
    });
    expect(hiddenMaybeBtn).toHaveTextContent('Maybe Evie');

    fireEvent.click(hiddenMaybeBtn);
    expect(screen.queryByTestId('hidden-cluster-card-809')).not.toBeInTheDocument();
    expect(screen.getByTestId('hidden-groups-count')).toHaveTextContent('0');

    await waitFor(() => {
      expect(nameClusterSpy).toHaveBeenLastCalledWith(809, {
        person_id: 1,
        sample_face_ids: [8901],
      });
      expect(screen.getByTestId('person-card-1')).toHaveTextContent('47 photos');
    });
  });
});
