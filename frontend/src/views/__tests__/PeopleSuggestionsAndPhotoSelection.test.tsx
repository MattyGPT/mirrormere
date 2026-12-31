import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetSummary,
  CollectionOut,
  FaceDetectionOut,
  PersonDetailOut,
  PersonSummaryOut,
} from '../../api/types';
import { PeopleView } from '../PeopleView';

function makePerson(overrides: Partial<PersonSummaryOut> & { id: number; name: string }): PersonSummaryOut {
  return {
    entity_type: 'person',
    face_count: 10,
    asset_count: 8,
    suggestion_count: 0,
    cover_face_id: 500 + overrides.id,
    cover_crop_url: `/media/face/${500 + overrides.id}`,
    is_favorite: false,
    created_at: '2026-12-18T14:00:00Z',
    ...overrides,
  };
}

function makeSuggestion(
  id: number,
  personId: number,
  personName: string,
  confidence: number,
): FaceDetectionOut {
  return {
    id,
    asset_id: 7000 + id,
    bbox_x: 0.2,
    bbox_y: 0.2,
    bbox_w: 0.2,
    bbox_h: 0.25,
    det_score: 0.96,
    quality_score: 0.88,
    cluster_eligible: true,
    assignment_state: 'auto_suggested',
    person_id: null,
    person_name: null,
    suggested_person_id: personId,
    suggested_person_name: personName,
    suggestion_confidence: confidence,
    cluster_id: null,
    crop_url: `/media/face/${id}`,
    is_exemplar: false,
    entity_type: 'person',
  };
}

function makeAsset(id: number, filename: string): AssetSummary {
  return {
    id,
    library_id: 1,
    rel_path: `2025/Trip/${filename}`,
    filename,
    media_type: 'photo',
    width: 4000,
    height: 3000,
    aspect_ratio: 1.333,
    captured_at: '2025-07-01T12:00:00Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Seattle, WA',
    scene_summary: 'Group portrait',
    blurhash_or_color: '#1a1b26',
    micro_url: `/media/proxy/${id}/micro_320`,
    grid_url: `/media/proxy/${id}/grid_640`,
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('All Suggestions global review panel & Person Detail photo selection/sharing', () => {
  it('opens All Suggestions review panel from header badge, filters/sorts, and batch confirms & rejects across people', async () => {
    const dave = makePerson({ id: 1, name: 'Dave Harkins', suggestion_count: 2 });
    const evie = makePerson({ id: 2, name: 'Evie', suggestion_count: 1 });

    const s1 = makeSuggestion(3001, 1, 'Dave Harkins', 0.91);
    const s2 = makeSuggestion(3002, 2, 'Evie', 0.84);
    const s3 = makeSuggestion(3003, 1, 'Dave Harkins', 0.62);

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [dave, evie],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 30,
        assigned_faces: 20,
        suggested_faces: 3,
        unnamed_clusters: 0,
        named_people: 2,
      },
    });

    const getAllSugsSpy = vi.spyOn(apiClient, 'getAllSuggestions').mockImplementation(async (opts) => {
      let list = [s1, s2, s3];
      if (opts?.personId === 1) list = [s1, s3];
      if (opts?.personId === 2) list = [s2];
      if (opts?.sort === 'confidence_asc') list = [...list].reverse();
      return {
        suggestions: list,
        people: [
          {
            person_id: 1,
            name: 'Dave Harkins',
            entity_type: 'person',
            cover_face_id: 501,
            cover_crop_url: '/media/face/501',
            suggestion_count: 2,
          },
          {
            person_id: 2,
            name: 'Evie',
            entity_type: 'person',
            cover_face_id: 502,
            cover_crop_url: '/media/face/502',
            suggestion_count: 1,
          },
        ],
        total_count: list.length,
        global_total_count: 3,
        limit: 60,
        offset: 0,
      };
    });

    const confirmGlobalSpy = vi.spyOn(apiClient, 'confirmGlobalSuggestions').mockResolvedValue({
      confirmed_count: 2,
      confirmed_face_ids: [3001, 3002],
      affected_people_count: 2,
      affected_person_ids: [1, 2],
      batch_uuid: 'batch-confirm-2',
      updated_people: [
        { ...dave, face_count: 11, suggestion_count: 1 },
        { ...evie, face_count: 11, suggestion_count: 0 },
      ],
    });

    const rejectGlobalSpy = vi.spyOn(apiClient, 'rejectGlobalSuggestions').mockResolvedValue({
      rejected_count: 1,
      rejected_face_ids: [3003],
      affected_people_count: 1,
      affected_person_ids: [1],
      batch_uuid: 'batch-reject-1',
      updated_people: [{ ...dave, face_count: 11, suggestion_count: 0 }],
    });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    const toggleBtn = await screen.findByTestId('toggle-all-suggestions-btn');
    expect(toggleBtn).toHaveTextContent('3 Suggestions');
    expect(screen.queryByTestId('all-suggestions-panel')).not.toBeInTheDocument();

    // Click the Suggestions pill -> opens review panel
    fireEvent.click(toggleBtn);
    expect(await screen.findByTestId('all-suggestions-grid')).toBeInTheDocument();
    expect(screen.getByTestId('global-suggestion-face-3001')).toBeInTheDocument();
    expect(screen.getByTestId('global-suggestion-face-3002')).toBeInTheDocument();
    expect(screen.getByTestId('global-suggestion-face-3003')).toBeInTheDocument();

    // Filter to Dave Harkins via chip
    fireEvent.click(screen.getByTestId('all-suggestions-filter-person-1'));
    await waitFor(() => {
      expect(getAllSugsSpy).toHaveBeenCalledWith(
        expect.objectContaining({ personId: 1, sort: 'confidence_desc' }),
      );
      expect(screen.queryByTestId('global-suggestion-face-3002')).not.toBeInTheDocument();
    });

    // Switch back to All and sort by lowest confidence
    fireEvent.click(screen.getByTestId('all-suggestions-filter-all'));
    fireEvent.change(screen.getByTestId('all-suggestions-sort-select'), {
      target: { value: 'confidence_asc' },
    });
    await waitFor(() => {
      expect(getAllSugsSpy).toHaveBeenCalledWith(
        expect.objectContaining({ personId: null, sort: 'confidence_asc' }),
      );
      expect(screen.getByTestId('global-suggestion-face-3002')).toBeInTheDocument();
    });

    // Select 3001 and 3002 (across Dave & Evie) and Confirm Selected
    fireEvent.click(screen.getByTestId('global-suggestion-checkbox-3001'));
    fireEvent.click(screen.getByTestId('global-suggestion-checkbox-3002'));
    expect(screen.getByTestId('all-suggestions-selected-count')).toHaveTextContent('2 selected');

    fireEvent.click(screen.getByTestId('all-suggestions-confirm-selected-btn'));
    // 0ms optimistic removal
    expect(screen.queryByTestId('global-suggestion-face-3001')).not.toBeInTheDocument();
    expect(screen.queryByTestId('global-suggestion-face-3002')).not.toBeInTheDocument();
    expect(screen.getByTestId('global-suggestion-face-3003')).toBeInTheDocument();

    await waitFor(() => {
      expect(confirmGlobalSpy).toHaveBeenCalledWith([3001, 3002]);
    });

    // Reject remaining suggestion #3003 via individual reject button
    fireEvent.click(screen.getByTestId('global-suggestion-reject-3003'));
    await waitFor(() => {
      expect(rejectGlobalSpy).toHaveBeenCalledWith([3003]);
      expect(screen.getByTestId('all-suggestions-empty')).toBeInTheDocument();
    });
  });

  it('supports selecting photos in Person Detail view and opening Share Sheet, bulk rating, flagging, and adding to collections', async () => {
    const dave = makePerson({ id: 1, name: 'Dave Harkins', asset_count: 3, face_count: 3 });
    const assets = [
      makeAsset(101, 'IMG_0101.JPG'),
      makeAsset(102, 'IMG_0102.JPG'),
      makeAsset(103, 'IMG_0103.JPG'),
    ];
    const detail: PersonDetailOut = {
      ...dave,
      prototypes: [],
      suggestions: [],
      recent_faces: [
        {
          id: 901,
          asset_id: 101,
          bbox_x: 0.1,
          bbox_y: 0.1,
          bbox_w: 0.2,
          bbox_h: 0.2,
          det_score: 0.95,
          quality_score: 0.9,
          cluster_eligible: true,
          assignment_state: 'user_confirmed',
          person_id: 1,
          person_name: 'Dave Harkins',
          suggested_person_id: null,
          suggested_person_name: null,
          suggestion_confidence: null,
          cluster_id: null,
          crop_url: '/media/face/901',
          is_exemplar: false,
        },
      ],
    };

    const collections: CollectionOut[] = [
      {
        id: 55,
        name: 'Holiday Favorites',
        kind: 'manual',
        description: null,
        asset_count: 4,
        cover_urls: [],
        updated_at: '2026-01-01T00:00:00Z',
      },
    ];

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [dave],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 3,
        assigned_faces: 3,
        suggested_faces: 0,
        unnamed_clusters: 0,
        named_people: 1,
      },
    });
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue(detail);
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: assets,
      next_cursor: null,
      total_count: 3,
    });
    const patchSpy = vi.spyOn(apiClient, 'patchAsset').mockResolvedValue({} as never);
    const addColSpy = vi.spyOn(apiClient, 'addCollectionItems').mockResolvedValue({
      added: 2,
      collection_id: 55,
    } as never);

    const onOpenLoupe = vi.fn();
    const onShareAssets = vi.fn();
    const onCompareAssets = vi.fn();

    render(
      <PeopleView
        initialPersonId={1}
        onOpenLoupeWithAssets={onOpenLoupe}
        onShareAssets={onShareAssets}
        onCompareAssets={onCompareAssets}
        manualCollections={collections}
      />,
    );

    expect(await screen.findByTestId('person-photo-tile-101')).toBeInTheDocument();

    // Regular click opens Loupe
    fireEvent.click(screen.getByTestId('person-photo-tile-101'));
    expect(onOpenLoupe).toHaveBeenCalledWith(assets, 0);

    // Click checkbox on #101 -> selects without opening Loupe
    onOpenLoupe.mockClear();
    fireEvent.click(screen.getByTestId('person-photo-select-101'));
    expect(onOpenLoupe).not.toHaveBeenCalled();
    expect(screen.getByTestId('person-bulk-selected-count')).toHaveTextContent('1 selected');

    // Shift+click on tile #103 -> range selects 101, 102, 103
    fireEvent.click(screen.getByTestId('person-photo-tile-103'), { shiftKey: true });
    expect(screen.getByTestId('person-bulk-selected-count')).toHaveTextContent('3 selected');

    // Deselect #102 via Ctrl+click -> 2 selected (101, 103)
    fireEvent.click(screen.getByTestId('person-photo-tile-102'), { ctrlKey: true });
    expect(screen.getByTestId('person-bulk-selected-count')).toHaveTextContent('2 selected');

    // Click Share in bulk action bar -> opens ShareModal with selected IDs & person-scoped title
    fireEvent.click(screen.getByTestId('person-bulk-share-btn'));
    expect(onShareAssets).toHaveBeenCalledTimes(1);
    expect(onShareAssets).toHaveBeenCalledWith([101, 103], 'Dave Harkins (2 photos)');

    // Header Share button also reflects current selection count
    expect(screen.getByTestId('person-detail-share-btn')).toHaveTextContent('Share (2)');

    // Compare selected opens compare callback with the 2 selected assets
    fireEvent.click(screen.getByTestId('person-bulk-compare-btn'));
    expect(onCompareAssets).toHaveBeenCalledWith([assets[0], assets[2]]);

    // Bulk rate 5 stars patches both selected assets and renders star badges
    fireEvent.click(screen.getByTestId('person-bulk-rate-5'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith(101, { rating: 5 });
      expect(patchSpy).toHaveBeenCalledWith(103, { rating: 5 });
      expect(screen.getByTestId('person-tile-stars-101')).toBeInTheDocument();
      expect(screen.getByTestId('person-tile-stars-103')).toBeInTheDocument();
    });

    // Add to Collection adds selected IDs to Holiday Favorites
    fireEvent.click(screen.getByTestId('person-bulk-add-collection-btn'));
    fireEvent.click(screen.getByTestId('person-bulk-collection-option-55'));
    await waitFor(() => {
      expect(addColSpy).toHaveBeenCalledWith(55, [101, 103]);
      expect(screen.getByTestId('person-bulk-feedback')).toHaveTextContent(
        'Added 2 to "Holiday Favorites"',
      );
    });

    // Escape clears selection
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('person-photo-bulk-bar')).not.toBeInTheDocument();
    expect(screen.getByTestId('person-detail-share-btn')).toHaveTextContent('Share');

    // Header Share with no selection shares all loaded photos
    onShareAssets.mockClear();
    fireEvent.click(screen.getByTestId('person-detail-share-btn'));
    expect(onShareAssets).toHaveBeenCalledWith([101, 102, 103], 'Dave Harkins (3 photos)');
  });
});
