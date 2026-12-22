import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type {
  AssetDetail,
  FaceClusterOut,
  FaceDetectionOut,
  PeopleOverviewResponse,
  PersonDetailOut,
  PersonSummaryOut,
} from '../../api/types';
import { PeopleView } from '../PeopleView';

const PERSON_EVIE: PersonSummaryOut = {
  id: 1,
  name: 'Evie',
  entity_type: 'person',
  face_count: 14,
  asset_count: 12,
  suggestion_count: 1,
  cover_face_id: 501,
  cover_crop_url: '/media/face/501',
  is_favorite: true,
  created_at: '2026-12-18T14:00:00Z',
};

const FACE_1: FaceDetectionOut = {
  id: 601,
  asset_id: 1001,
  bbox_x: 0.12,
  bbox_y: 0.18,
  bbox_w: 0.22,
  bbox_h: 0.3,
  det_score: 0.97,
  quality_score: 0.92,
  cluster_eligible: true,
  assignment_state: 'unassigned',
  person_id: null,
  person_name: null,
  suggested_person_id: null,
  suggested_person_name: null,
  suggestion_confidence: null,
  cluster_id: 85197,
  crop_url: '/media/face/601',
  is_exemplar: false,
  entity_type: 'person',
};

const FACE_2: FaceDetectionOut = {
  ...FACE_1,
  id: 602,
  asset_id: 1002,
  bbox_x: 0.45,
  bbox_y: 0.25,
  bbox_w: 0.18,
  bbox_h: 0.24,
  crop_url: '/media/face/602',
};

const FACE_3: FaceDetectionOut = {
  ...FACE_1,
  id: 603,
  asset_id: 1003,
  bbox_x: 0.68,
  bbox_y: 0.15,
  bbox_w: 0.2,
  bbox_h: 0.28,
  crop_url: '/media/face/603',
};

const OTHER_FACE_EVIE: FaceDetectionOut = {
  ...FACE_1,
  id: 701,
  asset_id: 1002,
  bbox_x: 0.1,
  bbox_y: 0.2,
  bbox_w: 0.16,
  bbox_h: 0.22,
  assignment_state: 'user_confirmed',
  person_id: 1,
  person_name: 'Evie',
  cluster_id: null,
  crop_url: '/media/face/701',
};

const OTHER_FACE_MATT: FaceDetectionOut = {
  ...OTHER_FACE_EVIE,
  id: 702,
  bbox_x: 0.72,
  bbox_y: 0.24,
  person_id: 2,
  person_name: 'Matt',
  crop_url: '/media/face/702',
};

const ASSET_1001: AssetDetail = {
  id: 1001,
  library_id: 1,
  rel_path: '2024/Summer/IMG_1001.JPG',
  filename: 'IMG_1001.JPG',
  media_type: 'photo',
  width: 4000,
  height: 3000,
  aspect_ratio: 1.333,
  captured_at: '2024-07-14T15:30:00Z',
  rating: 4,
  flag: 'pick',
  has_live_photo: false,
  has_raw_pair: false,
  location_short: 'Seattle, WA',
  scene_summary: 'Picnic at the park',
  blurhash_or_color: '#1a1b26',
  micro_url: '/media/proxy/1001/micro_320',
  grid_url: '/media/proxy/1001/grid_640',
  loupe_url: '/media/proxy/1001/loupe_2560',
  original_url: '/media/original/1001',
  live_video_url: null,
  byte_size: 3_500_000,
  metadata: null,
  location: {
    country: 'USA',
    region: 'WA',
    city: 'Seattle',
    locality: 'Gas Works Park',
    source: 'gps',
  },
  vlm: null,
  pairs: [],
  user_caption: null,
  faces: [FACE_1],
};

const ASSET_1002: AssetDetail = {
  ...ASSET_1001,
  id: 1002,
  rel_path: '2024/Autumn/PORTRAIT_1002.JPG',
  filename: 'PORTRAIT_1002.JPG',
  width: 3000,
  height: 4500,
  aspect_ratio: 0.667,
  captured_at: '2024-10-05T18:00:00Z',
  location_short: 'Munich, Germany',
  micro_url: '/media/proxy/1002/micro_320',
  grid_url: '/media/proxy/1002/grid_640',
  loupe_url: '/media/proxy/1002/loupe_2560',
  original_url: '/media/original/1002',
  location: {
    country: 'Germany',
    region: 'Bavaria',
    city: 'Munich',
    locality: null,
    source: 'gps',
  },
  faces: [FACE_2, OTHER_FACE_EVIE, OTHER_FACE_MATT],
};

const ASSET_1003: AssetDetail = {
  ...ASSET_1001,
  id: 1003,
  rel_path: '2024/Winter/SKI_1003.JPG',
  filename: 'SKI_1003.JPG',
  captured_at: '2024-12-20T11:00:00Z',
  location_short: 'Whistler, BC',
  micro_url: '/media/proxy/1003/micro_320',
  grid_url: '/media/proxy/1003/grid_640',
  loupe_url: '/media/proxy/1003/loupe_2560',
  original_url: '/media/original/1003',
  faces: [FACE_3],
};

const CLUSTER_85197: FaceClusterOut = {
  id: 85197,
  entity_type: 'person',
  face_count: 6,
  representative_face_id: 601,
  sample_faces: [FACE_1, FACE_2, FACE_3],
  suggested_person_id: null,
  suggested_person_name: null,
  suggestion_confidence: null,
};

const HIDDEN_CLUSTER_901: FaceClusterOut = {
  id: 901,
  entity_type: 'person',
  face_count: 2,
  representative_face_id: 9601,
  sample_faces: [
    {
      ...FACE_1,
      id: 9601,
      asset_id: 1001,
      cluster_id: 901,
      assignment_state: 'ignored_non_face',
      crop_url: '/media/face/9601',
    },
  ],
  suggested_person_id: null,
  suggested_person_name: null,
  suggestion_confidence: null,
};

const BASE_OVERVIEW: PeopleOverviewResponse = {
  people: [PERSON_EVIE],
  clusters: [CLUSTER_85197],
  ignored_cluster_count: 1,
  latest_undo_batch_uuid: null,
  stats: {
    total_faces: 20,
    assigned_faces: 14,
    suggested_faces: 1,
    unnamed_clusters: 1,
    named_people: 1,
    ignored_clusters: 1,
  },
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('FaceContextModal & PeopleView Photo Context Lightbox', () => {
  it('opens lightbox on unnamed cluster face click without losing draft input, renders highlight box & context clues, steps Prev/Next, toggles highlight, and closes on Escape or backdrop', async () => {
    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(BASE_OVERVIEW);
    const getAssetSpy = vi.spyOn(apiClient, 'getAsset').mockImplementation(async (id: number) => {
      if (id === 1001) return ASSET_1001;
      if (id === 1002) return ASSET_1002;
      if (id === 1003) return ASSET_1003;
      throw new Error(`Unexpected asset id ${id}`);
    });
    const onOpenLoupeWithAssets = vi.fn();

    render(<PeopleView onOpenLoupeWithAssets={onOpenLoupeWithAssets} />);

    // Type a half-finished name in cluster #85197 before clicking a face thumbnail
    const nameInput = await screen.findByLabelText('Name cluster 85197');
    fireEvent.change(nameInput, { target: { value: 'Uncle Dav' } });
    expect(nameInput).toHaveValue('Uncle Dav');

    // Face thumbnail is an accessible button with tooltip
    const thumb2 = screen.getByTestId('cluster-face-thumb-85197-602');
    expect(thumb2.tagName).toBe('BUTTON');
    expect(thumb2).toHaveAttribute('title', 'Click to view full photo in context');

    // Click the 2nd sample face
    fireEvent.click(thumb2);

    const modal = await screen.findByTestId('face-context-modal');
    expect(modal).toBeInTheDocument();
    expect(screen.getByTestId('face-context-title')).toHaveTextContent(
      'Group #85197 · Face 2 of 3',
    );

    // Displays crisp loupe_2560 photo
    const photo = screen.getByTestId('face-context-photo');
    expect(photo).toHaveAttribute('src', '/media/proxy/1002/loupe_2560');

    // Primary highlight box matches normalized bbox coordinates of FACE_2
    const highlightBox = screen.getByTestId('face-context-highlight-box');
    expect(highlightBox.style.left).toBe('45%');
    expect(highlightBox.style.top).toBe('25%');
    expect(highlightBox.style.width).toBe('18%');
    expect(highlightBox.style.height).toBe('24%');

    // Async asset details populate capture date, location, filename, and other named people
    await waitFor(() => {
      expect(getAssetSpy).toHaveBeenCalledWith(1002);
    });
    expect(await screen.findByTestId('face-context-date')).toHaveTextContent('Oct 5, 2024');
    expect(screen.getByTestId('face-context-location')).toHaveTextContent('Munich, Germany');
    expect(screen.getByTestId('face-context-filename')).toHaveTextContent('PORTRAIT_1002.JPG');
    const otherPeople = screen.getByTestId('face-context-other-people');
    expect(otherPeople).toHaveTextContent('Evie');
    expect(otherPeople).toHaveTextContent('Matt');
    expect(screen.getByTestId('face-context-other-box-701')).toBeInTheDocument();
    expect(screen.getByTestId('face-context-other-box-702')).toBeInTheDocument();

    // Step Next via button -> Face 3 of 3
    fireEvent.click(screen.getByTestId('face-context-next-btn'));
    expect(screen.getByTestId('face-context-title')).toHaveTextContent(
      'Group #85197 · Face 3 of 3',
    );
    expect(screen.getByTestId('face-context-photo')).toHaveAttribute(
      'src',
      '/media/proxy/1003/loupe_2560',
    );
    expect(screen.getByTestId('face-context-highlight-box').style.left).toBe('68%');
    expect(await screen.findByTestId('face-context-location')).toHaveTextContent('Whistler, BC');
    expect(screen.getByTestId('face-context-next-btn')).toBeDisabled();

    // Step Prev via keyboard ('h') -> back to Face 2 of 3 (served from cache, no duplicate fetch)
    const callsBeforePrev = getAssetSpy.mock.calls.length;
    fireEvent.keyDown(window, { key: 'h' });
    expect(screen.getByTestId('face-context-title')).toHaveTextContent(
      'Group #85197 · Face 2 of 3',
    );
    expect(screen.getByTestId('face-context-location')).toHaveTextContent('Munich, Germany');
    expect(getAssetSpy.mock.calls.length).toBe(callsBeforePrev);

    // Step Prev via ArrowLeft -> Face 1 of 3
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    expect(screen.getByTestId('face-context-title')).toHaveTextContent(
      'Group #85197 · Face 1 of 3',
    );
    expect(await screen.findByTestId('face-context-location')).toHaveTextContent('Seattle, WA');
    expect(screen.getByTestId('face-context-prev-btn')).toBeDisabled();

    // Toggle highlight box off & back on via 'f' key and button
    expect(screen.getByTestId('face-context-overlay')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'f' });
    expect(screen.queryByTestId('face-context-overlay')).not.toBeInTheDocument();
    expect(screen.getByTestId('face-context-toggle-box')).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(screen.getByTestId('face-context-toggle-box'));
    expect(screen.getByTestId('face-context-overlay')).toBeInTheDocument();
    expect(screen.getByTestId('face-context-toggle-box')).toHaveAttribute('aria-pressed', 'true');

    // Escape closes modal without losing the half-typed cluster name
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Name cluster 85197')).toHaveValue('Uncle Dav');

    // Re-open and close by clicking backdrop (clicking inner image frame does NOT close)
    fireEvent.click(screen.getByTestId('cluster-face-thumb-85197-601'));
    const reopenedModal = await screen.findByTestId('face-context-modal');
    fireEvent.click(screen.getByTestId('face-context-image-frame'));
    expect(screen.getByTestId('face-context-modal')).toBeInTheDocument();

    fireEvent.click(reopenedModal);
    expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Name cluster 85197')).toHaveValue('Uncle Dav');
  });

  it('opens photo in Loupe from the lightbox and supports clicking faces in Hidden Groups & Person Detail', async () => {
    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(BASE_OVERVIEW);
    vi.spyOn(apiClient, 'getIgnoredClusters').mockResolvedValue({
      clusters: [HIDDEN_CLUSTER_901],
      total_count: 1,
      limit: 24,
      offset: 0,
    });
    vi.spyOn(apiClient, 'getAsset').mockImplementation(async (id: number) => {
      if (id === 1001) return ASSET_1001;
      if (id === 1002) return ASSET_1002;
      return ASSET_1003;
    });

    const onOpenLoupeWithAssets = vi.fn();
    render(<PeopleView onOpenLoupeWithAssets={onOpenLoupeWithAssets} />);

    // 1. Open Hidden Groups and click face thumbnail in Hidden Group #901
    fireEvent.click(await screen.findByTestId('toggle-hidden-groups-btn'));
    const hiddenThumb = await screen.findByTestId('hidden-cluster-face-thumb-901-9601');
    fireEvent.click(hiddenThumb);

    expect(await screen.findByTestId('face-context-title')).toHaveTextContent(
      'Hidden Group #901 · Face 1 of 1',
    );
    await waitFor(() => {
      expect(screen.getByTestId('face-context-filename')).toHaveTextContent('IMG_1001.JPG');
    });

    // Click "Open in Loupe" -> delegates to onOpenLoupeWithAssets and closes modal
    fireEvent.click(screen.getByTestId('face-context-open-loupe'));
    await waitFor(() => {
      expect(onOpenLoupeWithAssets).toHaveBeenCalledWith([ASSET_1001], 0);
      expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();
    });
  });

  it('opens lightbox from Person Detail suggestions & Faces tab without interfering with split checkboxes', async () => {
    const personDetail: PersonDetailOut = {
      ...PERSON_EVIE,
      prototypes: [],
      suggestions: [
        {
          ...FACE_2,
          id: 503,
          assignment_state: 'auto_suggested',
          suggested_person_id: 1,
          suggested_person_name: 'Evie',
          suggestion_confidence: 0.72,
        },
      ],
      recent_faces: [
        {
          ...OTHER_FACE_EVIE,
          id: 501,
          asset_id: 1002,
          crop_url: '/media/face/501',
        },
      ],
    };

    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(BASE_OVERVIEW);
    vi.spyOn(apiClient, 'getPerson').mockResolvedValue(personDetail);
    vi.spyOn(apiClient, 'getPersonAssets').mockResolvedValue({
      items: [ASSET_1002],
      next_cursor: null,
      total_count: 1,
    });
    vi.spyOn(apiClient, 'getAsset').mockResolvedValue(ASSET_1002);

    render(<PeopleView initialPersonId={1} onOpenLoupeWithAssets={vi.fn()} />);

    // Click suggestion face thumbnail -> opens lightbox
    const sugThumb = await screen.findByTestId('suggestion-face-thumb-503');
    fireEvent.click(sugThumb);
    expect(await screen.findByTestId('face-context-title')).toHaveTextContent(
      'Evie · Suggestions · Face 1 of 1',
    );
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();

    // Switch to Faces tab
    fireEvent.click(screen.getByRole('tab', { name: 'faces' }));
    const faceCard = await screen.findByTestId('person-face-card-501');

    // Toggling split checkbox does NOT open the lightbox
    const splitCheckbox = within(faceCard).getByLabelText('Select face 501 for split');
    fireEvent.click(splitCheckbox);
    expect(splitCheckbox).toBeChecked();
    expect(screen.queryByTestId('face-context-modal')).not.toBeInTheDocument();

    // Clicking the face thumbnail DOES open the lightbox
    fireEvent.click(screen.getByTestId('person-face-thumb-501'));
    expect(await screen.findByTestId('face-context-title')).toHaveTextContent(
      'Evie · Face 1 of 1',
    );
  });

  it('does not hijack keyboard shortcuts when an editable input has focus', async () => {
    vi.spyOn(apiClient, 'getPeople').mockResolvedValue(BASE_OVERVIEW);
    vi.spyOn(apiClient, 'getAsset').mockResolvedValue(ASSET_1001);

    render(<PeopleView onOpenLoupeWithAssets={vi.fn()} />);

    const thumb1 = await screen.findByTestId('cluster-face-thumb-85197-601');
    fireEvent.click(thumb1);
    expect(await screen.findByTestId('face-context-modal')).toBeInTheDocument();

    // Focus the underlying input and dispatch 'l' and 'f' -> modal should ignore them while input is focused
    const input = screen.getByLabelText('Name cluster 85197');
    input.focus();
    fireEvent.keyDown(input, { key: 'l' });
    fireEvent.keyDown(input, { key: 'f' });

    expect(screen.getByTestId('face-context-title')).toHaveTextContent(
      'Group #85197 · Face 1 of 3',
    );
    expect(screen.getByTestId('face-context-overlay')).toBeInTheDocument();
  });
});
