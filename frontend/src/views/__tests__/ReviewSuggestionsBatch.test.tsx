import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetDetail,
  FaceDetectionOut,
  PersonDetailOut,
  PersonSummaryOut,
} from '../../api/types';
import { PeopleView } from '../PeopleView';

function makeSuggestion(idx: number): FaceDetectionOut {
  const id = 2000 + idx;
  const assetId = 5000 + idx;
  return {
    id,
    asset_id: assetId,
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
    suggested_person_id: 1,
    suggested_person_name: 'Evie',
    suggestion_confidence: 0.78 - idx * 0.005,
    cluster_id: null,
    crop_url: `/media/face/${id}`,
    is_exemplar: false,
    entity_type: 'person',
  };
}

const PERSON_EVIE: PersonSummaryOut = {
  id: 1,
  name: 'Evie',
  entity_type: 'person',
  face_count: 10,
  asset_count: 10,
  suggestion_count: 45,
  cover_face_id: 501,
  cover_crop_url: '/media/face/501',
  is_favorite: true,
  created_at: '2026-12-18T14:00:00Z',
};

const SAMPLE_ASSET_DETAIL: AssetDetail = {
  id: 5000,
  library_id: 1,
  rel_path: '2024/Trip/IMG_5000.JPG',
  filename: 'IMG_5000.JPG',
  media_type: 'photo',
  width: 4000,
  height: 3000,
  aspect_ratio: 1.333,
  captured_at: '2024-08-12T10:00:00Z',
  rating: 4,
  flag: 'none',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Portland, OR',
  scene_summary: 'Outdoor portrait',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/proxy/5000/micro_320',
  grid_url: '/media/proxy/5000/grid_640',
  loupe_url: '/media/proxy/5000/loupe_2560',
  original_url: '/media/original/5000',
  live_video_url: null,
  byte_size: 2_400_000,
  metadata: null,
  location: null,
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: [],
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Review Suggestions Multi-Row Grid & Batch Selection/Actions', () => {
  it('renders multi-row grid showing 40 initially with Show All, supports checkbox & Shift+click range selection, Confirm Selected, Reject All, and opens FaceContextModal on face click', async () => {
    const suggestions = Array.from({ length: 45 }, (_, i) => makeSuggestion(i));
    const detail: PersonDetailOut = {
      ...PERSON_EVIE,
      prototypes: [],
      suggestions,
      recent_faces: [],
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [PERSON_EVIE],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 55,
        assigned_faces: 10,
        suggested_faces: 45,
        unnamed_clusters: 0,
        named_people: 1,
      },
    });
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue(detail);
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });
    vi.spyOn(apiClient, 'getAsset').mockResolvedValue(SAMPLE_ASSET_DETAIL);

    const confirmBatchSpy = vi.spyOn(apiClient, 'confirmPersonSuggestions').mockResolvedValue({
      confirmed_count: 4,
      confirmed_face_ids: [2000, 2001, 2002, 2003],
      batch_uuid: 'batch-confirm-sel',
      person: { ...PERSON_EVIE, face_count: 14, asset_count: 14, suggestion_count: 41 },
    });
    const rejectBatchSpy = vi.spyOn(apiClient, 'rejectPersonSuggestions').mockResolvedValue({
      rejected_count: 41,
      rejected_face_ids: suggestions.slice(4).map((f) => f.id),
      batch_uuid: 'batch-reject-all',
      person: { ...PERSON_EVIE, face_count: 14, asset_count: 14, suggestion_count: 0 },
    });

    render(<PeopleView initialPersonId={1} onOpenLoupeWithAssets={vi.fn()} />);

    // Renders multi-row grid with first 40 visible and Show All (45) button
    expect(await screen.findByTestId('suggestions-grid')).toBeInTheDocument();
    expect(screen.getByTestId('suggestion-face-2000')).toBeInTheDocument();
    expect(screen.getByTestId('suggestion-face-2039')).toBeInTheDocument();
    expect(screen.queryByTestId('suggestion-face-2040')).not.toBeInTheDocument();

    const showAllBtn = screen.getByTestId('suggestions-show-all-btn');
    expect(showAllBtn).toHaveTextContent('Show All (45)');
    fireEvent.click(showAllBtn);
    expect(screen.getByTestId('suggestion-face-2044')).toBeInTheDocument();
    expect(screen.queryByTestId('suggestions-show-all-btn')).not.toBeInTheDocument();

    // Clicking face thumbnail opens FaceContextModal stepping across all 45 suggestions
    fireEvent.click(screen.getByTestId('suggestion-face-thumb-2000'));
    expect(await screen.findByTestId('face-context-title')).toHaveTextContent(
      'Evie · Suggestions · Face 1 of 45',
    );
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();

    // Select first checkbox (#2000) -> does NOT open modal
    fireEvent.click(screen.getByTestId('suggestion-checkbox-2000'));
    expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();
    expect(screen.getByTestId('suggestions-selected-count')).toHaveTextContent('1 selected');

    // Shift+click #2003 -> selects range [2000, 2001, 2002, 2003] (4 selected)
    fireEvent.click(screen.getByTestId('suggestion-checkbox-2003'), { shiftKey: true });
    expect(screen.getByTestId('suggestions-selected-count')).toHaveTextContent('4 selected');
    expect(screen.getByTestId('confirm-selected-suggestions-btn')).toHaveTextContent(
      'Confirm Selected (4)',
    );
    expect(screen.getByTestId('reject-selected-suggestions-btn')).toHaveTextContent(
      'Reject Selected (4)',
    );

    // Click Confirm Selected (4) -> 0ms optimistic removal & single batch API call
    // Make subsequent background getPerson return updated 41 remaining suggestions
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue({
      ...detail,
      face_count: 14,
      asset_count: 14,
      suggestion_count: 41,
      suggestions: suggestions.slice(4),
    });

    fireEvent.click(screen.getByTestId('confirm-selected-suggestions-btn'));
    expect(screen.queryByTestId('suggestion-face-2000')).not.toBeInTheDocument();
    expect(screen.queryByTestId('suggestion-face-2003')).not.toBeInTheDocument();
    expect(screen.getByTestId('suggestion-face-2004')).toBeInTheDocument();

    await waitFor(() => {
      expect(confirmBatchSpy).toHaveBeenCalledWith(1, [2000, 2001, 2002, 2003]);
    });

    // Now click Reject All (41) -> 0ms optimistic removal of all remaining suggestions
    const rejectAllBtn = screen.getByTestId('reject-all-suggestions-btn');
    expect(rejectAllBtn).toHaveTextContent('Reject All (41)');
    fireEvent.click(rejectAllBtn);

    expect(screen.queryByTestId('suggestions-ribbon')).not.toBeInTheDocument();
    await waitFor(() => {
      expect(rejectBatchSpy).toHaveBeenCalledWith(1, undefined);
    });
  });

  it('supports Select All, Clear, Reject Selected, and rolls back cleanly on API error', async () => {
    const suggestions = Array.from({ length: 5 }, (_, i) => makeSuggestion(i));
    const detail: PersonDetailOut = {
      ...PERSON_EVIE,
      suggestion_count: 5,
      prototypes: [],
      suggestions,
      recent_faces: [],
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [{ ...PERSON_EVIE, suggestion_count: 5 }],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 15,
        assigned_faces: 10,
        suggested_faces: 5,
        unnamed_clusters: 0,
        named_people: 1,
      },
    });
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue(detail);
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });

    const rejectSpy = vi
      .spyOn(apiClient, 'rejectPersonSuggestions')
      .mockRejectedValueOnce(new Error('500 Database Busy'))
      .mockResolvedValueOnce({
        rejected_count: 2,
        rejected_face_ids: [2001, 2002],
        batch_uuid: 'batch-rej-2',
        person: { ...PERSON_EVIE, suggestion_count: 3 },
      });

    render(<PeopleView initialPersonId={1} onOpenLoupeWithAssets={vi.fn()} />);

    // Select All selects all 5, Clear resets to 0
    fireEvent.click(await screen.findByTestId('suggestions-select-all-btn'));
    expect(screen.getByTestId('suggestions-selected-count')).toHaveTextContent('5 selected');
    fireEvent.click(screen.getByTestId('suggestions-clear-selection-btn'));
    expect(screen.queryByTestId('suggestions-selected-count')).not.toBeInTheDocument();

    // Select 2 items and trigger Reject Selected -> first attempt fails and rolls back cleanly
    fireEvent.click(screen.getByTestId('suggestion-checkbox-2001'));
    fireEvent.click(screen.getByTestId('suggestion-checkbox-2002'));
    fireEvent.click(screen.getByTestId('reject-selected-suggestions-btn'));

    // Rolls back after rejection
    expect(await screen.findByTestId('suggestion-face-2001')).toBeInTheDocument();
    expect(screen.getByTestId('suggestion-face-2002')).toBeInTheDocument();
    expect(screen.getByTestId('suggestions-selected-count')).toHaveTextContent('2 selected');

    // Retry succeeds -> removes 2001 & 2002
    fireEvent.click(screen.getByTestId('reject-selected-suggestions-btn'));
    await waitFor(() => {
      expect(rejectSpy).toHaveBeenLastCalledWith(1, [2001, 2002]);
      expect(screen.queryByTestId('suggestion-face-2001')).not.toBeInTheDocument();
      expect(screen.queryByTestId('suggestion-face-2002')).not.toBeInTheDocument();
      expect(screen.getByTestId('suggestion-face-2000')).toBeInTheDocument();
    });
  });

  it('approves all face suggestions from People overview with inline confirmation, undo toast, and rollback on error', async () => {
    const personMatt: PersonSummaryOut = {
      id: 2,
      name: 'Matt',
      entity_type: 'person',
      face_count: 20,
      asset_count: 18,
      suggestion_count: 12,
      cover_face_id: 502,
      cover_crop_url: '/media/face/502',
      is_favorite: false,
      created_at: '2026-12-18T14:00:00Z',
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [PERSON_EVIE, personMatt],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 87,
        assigned_faces: 30,
        suggested_faces: 57,
        unnamed_clusters: 0,
        named_people: 2,
      },
    });

    const confirmAllGlobalSpy = vi
      .spyOn(apiClient, 'confirmAllSuggestions')
      .mockRejectedValueOnce(new Error('503 Busy'))
      .mockResolvedValueOnce({
        confirmed_count: 57,
        affected_people_count: 2,
        affected_person_ids: [1, 2],
        batch_uuid: 'batch-global-57',
        updated_people: [
          { ...PERSON_EVIE, face_count: 55, asset_count: 50, suggestion_count: 0 },
          { ...personMatt, face_count: 32, asset_count: 29, suggestion_count: 0 },
        ],
      });

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    const headerBtn = await screen.findByTestId('approve-all-suggestions-btn');
    expect(headerBtn).toHaveTextContent('Approve All Suggestions (57)');

    // Clicking opens inline two-step confirmation banner; Cancel dismisses without API call
    fireEvent.click(headerBtn);
    const confirmBanner = screen.getByTestId('approve-all-suggestions-confirm');
    expect(confirmBanner).toHaveTextContent('57 pending face suggestions across 2 people');
    fireEvent.click(screen.getByTestId('cancel-approve-all-suggestions-btn'));
    expect(screen.queryByTestId('approve-all-suggestions-confirm')).not.toBeInTheDocument();
    expect(confirmAllGlobalSpy).not.toHaveBeenCalled();

    // First attempt fails -> rolls back cleanly and shows error toast
    fireEvent.click(screen.getByTestId('approve-all-suggestions-btn'));
    fireEvent.click(screen.getByTestId('confirm-approve-all-suggestions-btn'));

    expect(await screen.findByTestId('people-toast')).toHaveTextContent(
      'Failed to approve all suggestions: 503 Busy',
    );
    expect(screen.getByTestId('approve-all-suggestions-btn')).toHaveTextContent(
      'Approve All Suggestions (57)',
    );

    // Second attempt succeeds -> clears suggestions, updates counts, exposes Undo
    fireEvent.click(screen.getByTestId('approve-all-suggestions-btn'));
    fireEvent.click(screen.getByTestId('confirm-approve-all-suggestions-btn'));

    await waitFor(() => {
      expect(confirmAllGlobalSpy).toHaveBeenLastCalledWith('all');
      expect(screen.queryByTestId('approve-all-suggestions-btn')).not.toBeInTheDocument();
    });
    expect(screen.getByTestId('people-toast')).toHaveTextContent(
      'Approved 57 suggestions across 2 people (Ctrl+Z to undo)',
    );
    expect(screen.getByText('Undo (Ctrl+Z)')).toBeInTheDocument();
    expect(screen.getByText('50 photos')).toBeInTheDocument();
    expect(screen.getByText('29 photos')).toBeInTheDocument();
  });
});
