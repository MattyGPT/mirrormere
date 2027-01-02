import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { foldersApi, type FolderTreeResponse } from '../../api/folders';
import * as inboxApiModule from '../../api/inbox';
import type {
  InboxEventGroup,
  InboxItemsResponse,
  InboxLibrary,
  SuggestFoldersResponse,
} from '../../api/inbox';
import type { AssetSummary } from '../../api/types';
import { InboxView } from '../InboxView';

vi.mock('../../api/inbox', async () => {
  const actual = await vi.importActual<typeof import('../../api/inbox')>('../../api/inbox');
  return {
    ...actual,
    getInboxLibraries: vi.fn(),
    upsertInboxLibrary: vi.fn(),
    getInboxItems: vi.fn(),
    suggestInboxFolders: vi.fn(),
    fileInboxItems: vi.fn(),
    trashInboxItems: vi.fn(),
  };
});

const mockedUpsertInboxLibrary = vi.mocked(inboxApiModule.upsertInboxLibrary);
const mockedGetInboxItems = vi.mocked(inboxApiModule.getInboxItems);
const mockedSuggestInboxFolders = vi.mocked(inboxApiModule.suggestInboxFolders);
const mockedFileInboxItems = vi.mocked(inboxApiModule.fileInboxItems);
const mockedTrashInboxItems = vi.mocked(inboxApiModule.trashInboxItems);

const MAIN_LIB: InboxLibrary = {
  id: 1,
  name: 'Main Photos',
  root_path: '/catalog/photos',
  role: 'main',
  asset_count: 2500,
  indexed_count: 2500,
};

const INBOX_LIB: InboxLibrary = {
  id: 2,
  name: 'Camera Uploads',
  root_path: '/sync/camera-uploads',
  role: 'inbox',
  asset_count: 3,
  indexed_count: 3,
};

function makeAsset(
  overrides: Partial<AssetSummary> & { id: number; filename: string },
): AssetSummary {
  return {
    library_id: INBOX_LIB.id,
    rel_path: overrides.filename,
    media_type: 'photo',
    width: 4032,
    height: 3024,
    aspect_ratio: 1.33,
    captured_at: '2026-12-20T15:30:00Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: 'Seattle, WA',
    scene_summary: 'Winter walk at the park',
    blurhash_or_color: '#1e2433',
    micro_url: `/media/proxy/${overrides.id}/micro_320`,
    grid_url: `/media/proxy/${overrides.id}/grid_640`,
    ...overrides,
  };
}

const SAMPLE_GROUPS: InboxEventGroup[] = [
  {
    group_id: '2026-12-20_0',
    title: 'Dec 20, 2026 · Seattle',
    date_label: '2026-12-20',
    location_label: 'Seattle, WA',
    people_names: ['Alex', 'Jordan'],
    item_count: 3,
    items: [
      {
        asset: makeAsset({
          id: 501,
          filename: 'IMG_501.JPG',
          rating: 5,
          flag: 'pick',
        }),
        library_id: INBOX_LIB.id,
        rel_path: 'IMG_501.JPG',
        people_names: ['Alex'],
        location_label: 'Seattle, WA',
        vlm_tags: ['park', 'family'],
        has_edits: true,
        has_variants: true,
        duplicate_in_main: null,
      },
      {
        asset: makeAsset({
          id: 502,
          filename: 'IMG_502.JPG',
          rating: 3,
        }),
        library_id: INBOX_LIB.id,
        rel_path: 'IMG_502.JPG',
        people_names: ['Jordan'],
        location_label: 'Seattle, WA',
        vlm_tags: ['park'],
        has_edits: false,
        has_variants: false,
        duplicate_in_main: {
          asset_id: 99,
          rel_path: '2026/Family/December 2026/IMG_502.JPG',
          match_type: 'exact',
        },
      },
      {
        asset: makeAsset({
          id: 503,
          filename: 'IMG_503.JPG',
          flag: 'reject',
        }),
        library_id: INBOX_LIB.id,
        rel_path: 'IMG_503.JPG',
        people_names: [],
        location_label: 'Seattle, WA',
        vlm_tags: ['blurry'],
        has_edits: false,
        has_variants: false,
        duplicate_in_main: null,
      },
    ],
  },
];

const POPULATED_RESPONSE: InboxItemsResponse = {
  inbox_libraries: [INBOX_LIB],
  main_libraries: [MAIN_LIB],
  total_items: 3,
  indexed_summary: {
    total: 3,
    thumbs_done: 3,
    exif_done: 3,
    faces_done: 2,
    vlm_done: 2,
    duplicates_in_main: 1,
  },
  groups: SAMPLE_GROUPS,
  has_more: false,
  next_offset: null,
};

const EMPTY_ONBOARDING_RESPONSE: InboxItemsResponse = {
  inbox_libraries: [],
  main_libraries: [MAIN_LIB],
  total_items: 0,
  indexed_summary: {
    total: 0,
    thumbs_done: 0,
    exif_done: 0,
    faces_done: 0,
    vlm_done: 0,
    duplicates_in_main: 0,
  },
  groups: [],
  has_more: false,
  next_offset: null,
};

const SAMPLE_SUGGESTIONS: SuggestFoldersResponse = {
  target_library_id: MAIN_LIB.id,
  existing_folders: ['2026/Family/November 2026', '2026/Trips/Coast', '2025/Holidays'],
  suggestions: [
    {
      asset_id: 501,
      suggested_folder: '2026/Family/December 2026',
      is_new_folder: true,
      confidence: 0.94,
      reason: 'Matches existing family photos + Dec 2026',
      alternatives: [
        {
          folder: '2026/Trips/Coast',
          is_new_folder: false,
          confidence: 0.62,
          reason: 'Existing trip folder',
        },
      ],
    },
    {
      asset_id: 502,
      suggested_folder: '2026/Family/December 2026',
      is_new_folder: true,
      confidence: 0.9,
      reason: 'Matches existing family photos + Dec 2026',
      alternatives: [],
    },
    {
      asset_id: 503,
      suggested_folder: '2026/Family/December 2026',
      is_new_folder: true,
      confidence: 0.86,
      reason: 'Matches existing family photos + Dec 2026',
      alternatives: [],
    },
  ],
};

const SAMPLE_FOLDER_TREE: FolderTreeResponse = {
  libraries: [
    {
      library_id: MAIN_LIB.id,
      library_name: MAIN_LIB.name,
      root_path: MAIN_LIB.root_path,
      direct_count: 12,
      total_count: 235,
      cover_asset_id: null,
      children: [
        {
          path: '2026',
          name: '2026',
          direct_count: 0,
          total_count: 155,
          cover_asset_id: null,
          children: [
            {
              path: '2026/Family',
              name: 'Family',
              direct_count: 0,
              total_count: 90,
              cover_asset_id: null,
              children: [
                {
                  path: '2026/Family/November 2026',
                  name: 'November 2026',
                  direct_count: 90,
                  total_count: 90,
                  cover_asset_id: null,
                  children: [],
                },
              ],
            },
            {
              path: '2026/Trips',
              name: 'Trips',
              direct_count: 15,
              total_count: 50,
              cover_asset_id: null,
              children: [
                {
                  path: '2026/Trips/Coast',
                  name: 'Coast',
                  direct_count: 35,
                  total_count: 35,
                  cover_asset_id: null,
                  children: [],
                },
              ],
            },
            {
              path: '2026/Business Travel 2026',
              name: 'Business Travel 2026',
              direct_count: 15,
              total_count: 15,
              cover_asset_id: null,
              children: [],
            },
          ],
        },
        {
          path: '2025',
          name: '2025',
          direct_count: 0,
          total_count: 80,
          cover_asset_id: null,
          children: [
            {
              path: '2025/Holidays',
              name: 'Holidays',
              direct_count: 80,
              total_count: 80,
              cover_asset_id: null,
              children: [],
            },
          ],
        },
      ],
    },
  ],
};

describe('InboxView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    try {
      window.localStorage.removeItem('mm_inbox_immediate_trash');
    } catch {
      // ignore if localStorage unavailable
    }
    mockedGetInboxItems.mockResolvedValue(POPULATED_RESPONSE);
    mockedSuggestInboxFolders.mockResolvedValue(SAMPLE_SUGGESTIONS);
    vi.spyOn(foldersApi, 'getFolderTree').mockResolvedValue(SAMPLE_FOLDER_TREE);
    vi.spyOn(foldersApi, 'searchFolders').mockResolvedValue({
      query: '',
      items: [],
      total: 0,
      used_semantic: false,
    });
  });

  it('shows onboarding empty state when no inbox library exists and adds one via native picker', async () => {
    mockedGetInboxItems
      .mockResolvedValueOnce(EMPTY_ONBOARDING_RESPONSE)
      .mockResolvedValueOnce(POPULATED_RESPONSE);

    const pickSpy = vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'selected',
      path: '/sync/camera-uploads',
      suggested_name: 'Camera Uploads',
      backend: 'zenity',
    });

    mockedUpsertInboxLibrary.mockResolvedValue(INBOX_LIB);
    const onLibraryChanged = vi.fn();

    render(
      <InboxView onOpenAsset={vi.fn()} onLibraryChanged={onLibraryChanged} />,
    );

    const card = await screen.findByTestId('inbox-onboarding-card');
    expect(card).toHaveTextContent(/Camera Uploads/i);
    expect(card).toHaveTextContent(/zero re-indexing/i);

    fireEvent.click(screen.getByTestId('choose-inbox-folder-btn'));

    await waitFor(() => {
      expect(pickSpy).toHaveBeenCalledTimes(1);
      expect(mockedUpsertInboxLibrary).toHaveBeenCalledWith({
        root_path: '/sync/camera-uploads',
        name: 'Camera Uploads',
        role: 'inbox',
        auto_scan: true,
      });
    });

    expect(onLibraryChanged).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId('inbox-group-2026-12-20_0')).toBeInTheDocument();
    pickSpy.mockRestore();
  });

  it('falls back to FolderPickerModal when native directory picker is unavailable', async () => {
    mockedGetInboxItems.mockResolvedValueOnce(EMPTY_ONBOARDING_RESPONSE);
    const pickSpy = vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'unavailable',
      path: null,
      suggested_name: null,
      backend: null,
      message: 'headless',
    });
    const browseSpy = vi.spyOn(apiClient, 'browseDirectory').mockResolvedValue({
      current_path: '/sync',
      parent_path: '/',
      home_path: '/sync',
      entries: [
        {
          name: 'Camera Uploads',
          path: '/sync/Camera Uploads',
          is_dir: true,
          readable: true,
          has_children: false,
        },
      ],
      quick_links: [],
      native_picker_available: false,
    });

    render(<InboxView onOpenAsset={vi.fn()} />);

    await screen.findByTestId('inbox-onboarding-card');
    fireEvent.click(screen.getByTestId('choose-inbox-folder-btn'));

    expect(await screen.findByText('Choose Phone Inbox Folder')).toBeInTheDocument();
    pickSpy.mockRestore();
    browseSpy.mockRestore();
  });

  it('renders event groups, readiness pills, edited/AI/duplicate badges, and opens Loupe on click', async () => {
    const onOpenAsset = vi.fn();
    const scanSpy = vi
      .spyOn(apiClient, 'scanLibrary')
      .mockResolvedValue({ status: 'queued', queued: 1 });

    render(<InboxView onOpenAsset={onOpenAsset} />);

    const groupCard = await screen.findByTestId('inbox-group-2026-12-20_0');
    expect(groupCard).toHaveTextContent('Dec 20, 2026 · Seattle');
    expect(groupCard).toHaveTextContent('Alex, Jordan');
    expect(groupCard).toHaveTextContent('3 items');

    // Readiness pills
    const readiness = screen.getByTestId('inbox-readiness-bar');
    expect(readiness).toHaveTextContent('Thumbs 3/3');
    expect(readiness).toHaveTextContent('EXIF 3/3');
    expect(readiness).toHaveTextContent('Faces 2/3');
    expect(readiness).toHaveTextContent('AI Tags 2/3');
    expect(screen.getByTestId('duplicates-in-main-pill')).toHaveTextContent(
      '1 Already in Main Library',
    );

    // Tile badges
    expect(screen.getByTestId('inbox-edited-badge-501')).toHaveTextContent('Edited');
    expect(screen.getByTestId('inbox-variant-badge-501')).toHaveTextContent('AI Cleanup');
    expect(screen.getByTestId('inbox-rating-501')).toHaveTextContent('5');
    expect(screen.getByTestId('duplicate-in-main-badge-502')).toHaveTextContent(
      'Duplicate in Main',
    );

    // Lazy thumbnail URL
    const img = within(screen.getByTestId('inbox-tile-501')).getByRole('img', {
      name: 'IMG_501.JPG',
    });
    expect(img).toHaveAttribute('src', '/media/proxy/501/grid_640');
    expect(img).toHaveAttribute('loading', 'lazy');

    // Open in Loupe
    const firstGroup = SAMPLE_GROUPS[0]!;
    const firstItem = firstGroup.items[0]!;
    fireEvent.click(screen.getByTestId('inbox-open-asset-501'));
    expect(onOpenAsset).toHaveBeenCalledTimes(1);
    expect(onOpenAsset).toHaveBeenCalledWith(
      firstItem.asset,
      firstGroup.items.map((item) => item.asset),
    );

    // Rescan Inbox
    fireEvent.click(screen.getByTestId('rescan-inbox-btn'));
    await waitFor(() => {
      expect(scanSpy).toHaveBeenCalledWith(INBOX_LIB.id);
    });
    scanSpy.mockRestore();
  });

  it('supports Shift+click range selection and Share Selected', async () => {
    const onShareAssets = vi.fn();
    render(<InboxView onOpenAsset={vi.fn()} onShareAssets={onShareAssets} />);

    await screen.findByTestId('inbox-tile-501');

    // Click first checkbox, then Shift+click third checkbox -> selects 501, 502, 503
    fireEvent.click(screen.getByTestId('inbox-checkbox-501'));
    fireEvent.click(screen.getByTestId('inbox-checkbox-503'), { shiftKey: true });

    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('3 selected');

    fireEvent.click(screen.getByTestId('share-selected-btn'));
    expect(onShareAssets).toHaveBeenCalledTimes(1);
    expect(onShareAssets).toHaveBeenCalledWith([501, 502, 503], 'Dec 20, 2026 · Seattle');
  });

  it('toggles selection when clicking anywhere on photo thumbnails and opens Loupe via Open Full Size pill or double-click without toggling selection', async () => {
    const onOpenAsset = vi.fn();
    render(<InboxView onOpenAsset={onOpenAsset} />);

    await screen.findByTestId('inbox-tile-501');

    // Single-clicking photo surface selects it and syncs checkbox without calling onOpenAsset
    fireEvent.click(screen.getByTestId('inbox-select-surface-501'));
    expect(screen.getByTestId('inbox-checkbox-501')).toBeChecked();
    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('1 selected');
    expect(onOpenAsset).not.toHaveBeenCalled();

    // Shift+clicking third photo surface selects contiguous range 501..503
    fireEvent.click(screen.getByTestId('inbox-select-surface-503'), { shiftKey: true });
    expect(screen.getByTestId('inbox-checkbox-502')).toBeChecked();
    expect(screen.getByTestId('inbox-checkbox-503')).toBeChecked();
    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('3 selected');

    // Clicking "Open Full Size" pill opens Loupe without toggling selection
    const openBtn = screen.getByTestId('inbox-open-asset-502');
    expect(openBtn).toHaveTextContent('Open Full Size');
    fireEvent.click(openBtn);
    expect(onOpenAsset).toHaveBeenCalledTimes(1);
    expect(onOpenAsset.mock.calls[0]![0]).toEqual(SAMPLE_GROUPS[0]!.items[1]!.asset);
    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('3 selected');

    // Double-clicking a photo thumbnail opens Loupe without altering selection
    fireEvent.doubleClick(screen.getByTestId('inbox-select-surface-503'));
    expect(onOpenAsset).toHaveBeenCalledTimes(2);
    expect(onOpenAsset.mock.calls[1]![0]).toEqual(SAMPLE_GROUPS[0]!.items[2]!.asset);
    expect(screen.getByTestId('inbox-selection-toolbar')).toHaveTextContent('3 selected');
  });

  it('runs Auto-Suggest Folders, supports 1-click Accept, group folder override, and per-photo override', async () => {
    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-group-2026-12-20_0');

    fireEvent.click(screen.getByTestId('auto-suggest-folders-btn'));

    await waitFor(() => {
      expect(mockedSuggestInboxFolders).toHaveBeenCalledWith({
        asset_ids: [501, 502, 503],
        target_library_id: MAIN_LIB.id,
      });
    });

    // Suggestion bar displays proposed folder, New folder badge, confidence %, and reason
    expect(screen.getByTestId('group-suggested-folder-2026-12-20_0')).toHaveTextContent(
      '2026/Family/December 2026',
    );
    expect(screen.getByTestId('group-new-folder-pill-2026-12-20_0')).toHaveTextContent(
      'New folder',
    );
    expect(screen.getByTestId('group-confidence-2026-12-20_0')).toHaveTextContent('90%');
    expect(screen.getByTestId('group-reason-2026-12-20_0')).toHaveTextContent(
      'Matches existing family photos + Dec 2026',
    );

    // 1-click Accept stages all 3 photos for filing
    fireEvent.click(screen.getByTestId('accept-suggestion-btn-2026-12-20_0'));
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('3 Ready to File');
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent(
      '2026/Family/December 2026',
    );

    // Override entire group folder via visual Library Folder Picker (no manual path typing)
    fireEvent.click(screen.getByTestId('group-folder-picker-btn-2026-12-20_0'));
    const picker = await screen.findByTestId('library-folder-picker-modal');
    const tripsToggle = await within(picker).findByTestId('library-picker-toggle-2026/Trips');
    fireEvent.click(tripsToggle);
    fireEvent.click(within(picker).getByTestId('library-picker-node-2026/Trips/Coast'));
    fireEvent.click(within(picker).getByTestId('library-picker-confirm-btn'));

    expect(screen.queryByTestId('library-folder-picker-modal')).not.toBeInTheDocument();
    expect(screen.getByTestId('group-folder-picker-btn-2026-12-20_0')).toHaveTextContent(
      '2026/Trips/Coast',
    );
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('2026/Trips/Coast');
    expect(screen.getByTestId('staged-file-pill-502')).toHaveTextContent('2026/Trips/Coast');

    // Per-photo folder override for asset 501 via visual Library Folder Picker (+ New Folder)
    fireEvent.click(screen.getByTestId('photo-override-btn-501'));
    const photoPicker = await screen.findByTestId('library-folder-picker-modal');
    fireEvent.click(within(photoPicker).getByTestId('library-picker-node-2026'));
    fireEvent.click(within(photoPicker).getByTestId('library-picker-new-folder-btn'));
    const newFolderInput = within(photoPicker).getByTestId('library-picker-new-folder-input');
    expect(newFolderInput).toHaveAttribute('spellcheck', 'false');
    fireEvent.change(newFolderInput, { target: { value: 'Favorites' } });
    fireEvent.click(within(photoPicker).getByTestId('library-picker-new-folder-confirm'));

    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('2026/Favorites');
    expect(screen.getByTestId('staged-file-pill-502')).toHaveTextContent('2026/Trips/Coast');

    // Apply to Entire Group still resets all photos back to the group's chosen folder
    fireEvent.click(screen.getByTestId('apply-group-folder-btn-2026-12-20_0'));
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('2026/Trips/Coast');
  });

  it('defaults filename normalization to OFF and executes atomic File to Main Library', async () => {
    const onLibraryChanged = vi.fn();
    mockedFileInboxItems.mockResolvedValue({
      moved_count: 3,
      failed_count: 0,
      results: [
        {
          asset_id: 501,
          status: 'moved',
          target_rel_path: '2026/Family/December 2026/IMG_501.JPG',
          error: null,
        },
        {
          asset_id: 502,
          status: 'moved',
          target_rel_path: '2026/Family/December 2026/IMG_502.JPG',
          error: null,
        },
        {
          asset_id: 503,
          status: 'moved',
          target_rel_path: '2026/Family/December 2026/IMG_503.JPG',
          error: null,
        },
      ],
    });

    render(<InboxView onOpenAsset={vi.fn()} onLibraryChanged={onLibraryChanged} />);
    await screen.findByTestId('inbox-group-2026-12-20_0');

    // Filename normalization toggle must be OFF by default
    const normalizeToggle = screen.getByTestId('normalize-filenames-toggle');
    expect(normalizeToggle).not.toBeChecked();

    // Auto-suggest + Accept
    fireEvent.click(screen.getByTestId('auto-suggest-folders-btn'));
    await screen.findByTestId('accept-suggestion-btn-2026-12-20_0');
    fireEvent.click(screen.getByTestId('accept-suggestion-btn-2026-12-20_0'));

    // Execute File with default normalizeFilenames=false
    const fileBtn = screen.getByTestId('file-to-main-btn');
    expect(fileBtn).toHaveTextContent('File 3 Photos to Main Library (Main Photos)');
    fireEvent.click(fileBtn);

    await waitFor(() => {
      expect(mockedFileInboxItems).toHaveBeenCalledWith({
        items: [
          {
            asset_id: 501,
            target_library_id: MAIN_LIB.id,
            target_folder: '2026/Family/December 2026',
            normalize_filename: false,
          },
          {
            asset_id: 502,
            target_library_id: MAIN_LIB.id,
            target_folder: '2026/Family/December 2026',
            normalize_filename: false,
          },
          {
            asset_id: 503,
            target_library_id: MAIN_LIB.id,
            target_folder: '2026/Family/December 2026',
            normalize_filename: false,
          },
        ],
        normalize_filenames: false,
      });
    });

    // Toast confirms filing & moved items are cleanly removed from Inbox
    expect(await screen.findByTestId('inbox-toast')).toHaveTextContent(
      /Filed 3 photos to Main Photos/i,
    );
    expect(screen.queryByTestId('inbox-tile-501')).not.toBeInTheDocument();
    expect(screen.getByTestId('inbox-all-caught-up')).toBeInTheDocument();
    expect(onLibraryChanged).toHaveBeenCalledTimes(1);
  });

  it('passes normalize_filenames: true when normalization toggle is enabled', async () => {
    mockedFileInboxItems.mockResolvedValue({
      moved_count: 1,
      failed_count: 0,
      results: [
        {
          asset_id: 501,
          status: 'moved',
          target_rel_path: '2026/Trips/20261220-153000_Phone.JPG',
          error: null,
        },
      ],
    });

    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-tile-501');

    // Enable normalization toggle
    const normalizeToggle = screen.getByTestId('normalize-filenames-toggle');
    expect(normalizeToggle).not.toBeChecked();
    fireEvent.click(normalizeToggle);
    expect(normalizeToggle).toBeChecked();

    // Stage single photo via visual Library Folder Picker
    fireEvent.click(screen.getByTestId('photo-override-btn-501'));
    const picker = await screen.findByTestId('library-folder-picker-modal');
    const tripsNode = await within(picker).findByTestId('library-picker-node-2026/Trips');
    fireEvent.doubleClick(tripsNode);

    fireEvent.click(screen.getByTestId('file-to-main-btn'));

    await waitFor(() => {
      expect(mockedFileInboxItems).toHaveBeenCalledWith({
        items: [
          {
            asset_id: 501,
            target_library_id: MAIN_LIB.id,
            target_folder: '2026/Trips',
            normalize_filename: true,
          },
        ],
        normalize_filenames: true,
      });
    });
  });

  it('requires two-step inline confirmation before moving staged photos to Trash', async () => {
    const onLibraryChanged = vi.fn();
    mockedTrashInboxItems.mockResolvedValue({
      trashed_count: 1,
      failed_count: 0,
      results: [
        {
          asset_id: 503,
          status: 'trashed',
          trash_path: '/trash/files/IMG_503.JPG',
          error: null,
        },
      ],
    });

    render(<InboxView onOpenAsset={vi.fn()} onLibraryChanged={onLibraryChanged} />);
    await screen.findByTestId('inbox-tile-503');

    // Stage asset 503 for Trash
    fireEvent.click(screen.getByTestId('photo-trash-toggle-503'));
    expect(screen.getByTestId('staged-trash-pill-503')).toHaveTextContent('Staged for Trash');
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('1 Staged for Trash');

    // First click reveals inline confirmation without calling trash API
    fireEvent.click(screen.getByTestId('move-to-trash-btn'));
    expect(mockedTrashInboxItems).not.toHaveBeenCalled();
    expect(screen.getByTestId('trash-confirm-inline')).toBeInTheDocument();

    // Cancel dismisses confirmation without deleting
    fireEvent.click(screen.getByTestId('cancel-move-to-trash-btn'));
    expect(mockedTrashInboxItems).not.toHaveBeenCalled();
    expect(screen.queryByTestId('trash-confirm-inline')).not.toBeInTheDocument();

    // Re-open and confirm -> calls POST /api/inbox/trash with confirm: true
    fireEvent.click(screen.getByTestId('move-to-trash-btn'));
    fireEvent.click(screen.getByTestId('confirm-move-to-trash-btn'));

    await waitFor(() => {
      expect(mockedTrashInboxItems).toHaveBeenCalledWith({
        asset_ids: [503],
        confirm: true,
      });
    });

    expect(await screen.findByTestId('inbox-toast')).toHaveTextContent(
      /Moved 1 photo safely to Trash/i,
    );
    expect(screen.queryByTestId('inbox-tile-503')).not.toBeInTheDocument();
    expect(screen.getByTestId('inbox-tile-501')).toBeInTheDocument();
    expect(onLibraryChanged).toHaveBeenCalledTimes(1);
  });

  it('opens the visual Folder Picker from an Event Group and selects an existing nested folder without typing', async () => {
    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-group-2026-12-20_0');

    // Open Folder Picker directly from the group bar (even before running Auto-Suggest)
    fireEvent.click(screen.getByTestId('group-folder-picker-btn-2026-12-20_0'));
    const picker = await screen.findByTestId('library-folder-picker-modal');

    // Library root and top-level year folders are shown with photo counts
    expect(within(picker).getByTestId('library-picker-tree-root')).toHaveTextContent('Main Photos');
    expect(await within(picker).findByTestId('library-picker-node-2026/Trips')).toHaveTextContent(
      'Trips',
    );

    // Expand nested Trips folder and pick Coast
    fireEvent.click(within(picker).getByTestId('library-picker-toggle-2026/Trips'));
    const coastNode = within(picker).getByTestId('library-picker-node-2026/Trips/Coast');
    fireEvent.click(coastNode);

    // Footer shows live destination preview
    expect(within(picker).getByTestId('library-picker-footer-preview')).toHaveTextContent(
      'Main Photos / 2026/Trips/Coast',
    );
    expect(within(picker).queryByTestId('library-picker-footer-new-badge')).not.toBeInTheDocument();

    fireEvent.click(within(picker).getByTestId('library-picker-confirm-btn'));

    expect(screen.queryByTestId('library-folder-picker-modal')).not.toBeInTheDocument();
    expect(screen.getByTestId('group-folder-picker-btn-2026-12-20_0')).toHaveTextContent(
      '2026/Trips/Coast',
    );
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('2026/Trips/Coast');
    expect(screen.getByTestId('staged-file-pill-502')).toHaveTextContent('2026/Trips/Coast');
    expect(screen.getByTestId('staged-file-pill-503')).toHaveTextContent('2026/Trips/Coast');
  });

  it('filters folders in the picker tree and auto-expands matching branches', async () => {
    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-group-2026-12-20_0');

    fireEvent.click(screen.getByTestId('group-folder-picker-btn-2026-12-20_0'));
    const picker = await screen.findByTestId('library-folder-picker-modal');
    await within(picker).findByTestId('library-picker-node-2026/Trips');

    // Deep child "Coast" is collapsed initially
    expect(
      within(picker).queryByTestId('library-picker-node-2026/Trips/Coast'),
    ).not.toBeInTheDocument();

    // Typing in Quick Filter auto-expands matching branch and hides non-matching branches
    const filterInput = within(picker).getByTestId('library-picker-filter-input');
    expect(filterInput).toHaveAttribute('spellcheck', 'false');
    fireEvent.change(filterInput, { target: { value: 'coast' } });

    expect(
      within(picker).getByTestId('library-picker-node-2026/Trips/Coast'),
    ).toBeInTheDocument();
    expect(
      within(picker).queryByTestId('library-picker-node-2025/Holidays'),
    ).not.toBeInTheDocument();

    // Double-clicking a filtered result selects it immediately
    fireEvent.doubleClick(within(picker).getByTestId('library-picker-node-2026/Trips/Coast'));
    expect(screen.queryByTestId('library-folder-picker-modal')).not.toBeInTheDocument();
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('2026/Trips/Coast');
  });

  it('creates a new subfolder inside a selected parent with live path preview, validation, and NEW badge', async () => {
    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-group-2026-12-20_0');

    fireEvent.click(screen.getByTestId('group-folder-picker-btn-2026-12-20_0'));
    const picker = await screen.findByTestId('library-folder-picker-modal');

    // Select parent folder "2026/Business Travel 2026"
    const parentNode = await within(picker).findByTestId(
      'library-picker-node-2026/Business Travel 2026',
    );
    fireEvent.click(parentNode);

    // Click "+ New Folder"
    fireEvent.click(within(picker).getByTestId('library-picker-new-folder-btn'));
    const input = within(picker).getByTestId('library-picker-new-folder-input');
    expect(input).toHaveAttribute('spellcheck', 'false');

    // Rejects path traversal ("..") and leading/trailing slashes
    fireEvent.change(input, { target: { value: '../escape' } });
    expect(within(picker).getByTestId('library-picker-new-folder-error')).toBeInTheDocument();
    expect(within(picker).getByTestId('library-picker-new-folder-confirm')).toBeDisabled();

    fireEvent.change(input, { target: { value: '/leading-slash' } });
    expect(within(picker).getByTestId('library-picker-new-folder-error')).toBeInTheDocument();

    // Enter only the short subfolder name -> shows full path preview + NEW badge
    fireEvent.change(input, { target: { value: 'Boston December 2026' } });
    expect(within(picker).queryByTestId('library-picker-new-folder-error')).not.toBeInTheDocument();
    const preview = within(picker).getByTestId('library-picker-new-folder-preview');
    expect(preview).toHaveTextContent('2026/Business Travel 2026/Boston December 2026');
    expect(preview).toHaveTextContent('NEW');
    expect(within(picker).getByTestId('library-picker-footer-new-badge')).toHaveTextContent('NEW');

    // Confirm with Enter key
    fireEvent.keyDown(input, { key: 'Enter' });

    expect(screen.queryByTestId('library-folder-picker-modal')).not.toBeInTheDocument();
    const groupBtn = screen.getByTestId('group-folder-picker-btn-2026-12-20_0');
    expect(groupBtn).toHaveTextContent('2026/Business Travel 2026/Boston December 2026');
    expect(screen.getByTestId('group-folder-new-badge-2026-12-20_0')).toHaveTextContent('NEW');
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent(
      '2026/Business Travel 2026/Boston December 2026',
    );
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('NEW');
  });

  it('opens the Folder Picker for a single-photo override and validates Browse on Disk paths', async () => {
    const pickSpy = vi
      .spyOn(apiClient, 'pickDirectory')
      .mockResolvedValueOnce({
        status: 'selected',
        path: '/external/other-drive',
        suggested_name: 'other-drive',
        backend: 'zenity',
      })
      .mockResolvedValueOnce({
        status: 'selected',
        path: '/catalog/photos/2025/Holidays',
        suggested_name: 'Holidays',
        backend: 'zenity',
      });

    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-tile-501');

    // Stage group to 2026/Trips first via Auto-Suggest + suggestion chip inside picker
    fireEvent.click(screen.getByTestId('auto-suggest-folders-btn'));
    await screen.findByTestId('accept-suggestion-btn-2026-12-20_0');
    fireEvent.click(screen.getByTestId('accept-suggestion-btn-2026-12-20_0'));

    // Click staged folder pill on photo 502 to open picker scoped to photo 502
    fireEvent.click(screen.getByTestId('photo-folder-badge-btn-502'));
    const picker = await screen.findByTestId('library-folder-picker-modal');
    expect(picker).toHaveTextContent('IMG_502.JPG');

    // Browse on Disk outside main library -> shows clear inline error
    fireEvent.click(within(picker).getByTestId('library-picker-browse-disk-btn'));
    expect(await within(picker).findByTestId('library-picker-disk-error')).toHaveTextContent(
      /outside "Main Photos"/i,
    );

    // Browse on Disk inside main library -> converts to relative folder path cleanly
    fireEvent.click(within(picker).getByTestId('library-picker-browse-disk-btn'));
    await waitFor(() => {
      expect(within(picker).getByTestId('library-picker-footer-preview')).toHaveTextContent(
        'Main Photos / 2025/Holidays',
      );
    });
    expect(within(picker).queryByTestId('library-picker-disk-error')).not.toBeInTheDocument();

    fireEvent.click(within(picker).getByTestId('library-picker-confirm-btn'));

    // Photo 502 updated individually while 501 kept the group folder
    expect(screen.getByTestId('staged-file-pill-502')).toHaveTextContent('2025/Holidays');
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent(
      '2026/Family/December 2026',
    );
    pickSpy.mockRestore();
  });

  it('Feedback #1: Immediate Trash toggle persists in localStorage and immediately moves single & selected photos to OS Trash without staging', async () => {
    const storageMap = new Map<string, string>();
    const fakeStorage = {
      getItem: (k: string) => storageMap.get(k) ?? null,
      setItem: (k: string, v: string) => {
        storageMap.set(k, String(v));
      },
      removeItem: (k: string) => {
        storageMap.delete(k);
      },
      clear: () => storageMap.clear(),
    };
    const origLocalStorage = Object.getOwnPropertyDescriptor(window, 'localStorage');
    Object.defineProperty(window, 'localStorage', {
      value: fakeStorage,
      configurable: true,
    });

    try {
      const onLibraryChanged = vi.fn();
      mockedTrashInboxItems
        .mockResolvedValueOnce({
          trashed_count: 1,
          failed_count: 0,
          results: [
            {
              asset_id: 503,
              status: 'trashed',
              trash_path: '/trash/files/IMG_503.JPG',
              error: null,
            },
          ],
        })
        .mockResolvedValueOnce({
          trashed_count: 2,
          failed_count: 0,
          results: [
            {
              asset_id: 501,
              status: 'trashed',
              trash_path: '/trash/files/IMG_501.JPG',
              error: null,
            },
            {
              asset_id: 502,
              status: 'trashed',
              trash_path: '/trash/files/IMG_502.JPG',
              error: null,
            },
          ],
        });

      const { unmount } = render(
        <InboxView onOpenAsset={vi.fn()} onLibraryChanged={onLibraryChanged} />,
      );
      await screen.findByTestId('inbox-tile-503');

      // Default is false (staged review mode)
      const toggle = screen.getByTestId('immediate-trash-toggle');
      expect(toggle).not.toBeChecked();

      // Enable Immediate Trash -> persists to localStorage
      fireEvent.click(toggle);
      expect(toggle).toBeChecked();
      expect(storageMap.get('mm_inbox_immediate_trash')).toBe('true');

      // Single-photo trash immediately calls API with confirm: true, zero staging queue
      fireEvent.click(screen.getByTestId('photo-trash-toggle-503'));
      await waitFor(() => {
        expect(mockedTrashInboxItems).toHaveBeenCalledWith({
          asset_ids: [503],
          confirm: true,
        });
      });
      expect(await screen.findByTestId('inbox-toast')).toHaveTextContent(
        /Moved 1 photo to OS Trash/i,
      );
      expect(screen.queryByTestId('inbox-tile-503')).not.toBeInTheDocument();
      expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('0 Staged for Trash');

      // Multi-select bulk trash also moves immediately to OS Trash
      fireEvent.click(screen.getByTestId('inbox-checkbox-501'));
      fireEvent.click(screen.getByTestId('inbox-checkbox-502'));
      fireEvent.click(screen.getByTestId('stage-selected-trash-btn'));
      await waitFor(() => {
        expect(mockedTrashInboxItems).toHaveBeenCalledWith({
          asset_ids: [501, 502],
          confirm: true,
        });
      });
      expect(await screen.findByTestId('inbox-toast')).toHaveTextContent(
        /Moved 2 photos to OS Trash/i,
      );
      expect(onLibraryChanged).toHaveBeenCalledTimes(2);

      // Remount preserves persisted Immediate Trash toggle state
      unmount();
      render(<InboxView onOpenAsset={vi.fn()} />);
      await screen.findByTestId('inbox-tile-501');
      expect(screen.getByTestId('immediate-trash-toggle')).toBeChecked();
    } finally {
      if (origLocalStorage) {
        Object.defineProperty(window, 'localStorage', origLocalStorage);
      }
    }
  });

  it('Feedback #3: Stage for Filing opens LibraryFolderPickerModal with optional AI chips, plus 1-click Unstage and Clear All Staged', async () => {
    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-tile-501');

    // Single-card "Stage for Filing" opens LibraryFolderPickerModal directly (never silently picks month folder)
    fireEvent.click(screen.getByTestId('photo-stage-file-btn-501'));
    const singlePicker = await screen.findByTestId('library-folder-picker-modal');
    expect(singlePicker).toHaveTextContent('IMG_501.JPG');
    fireEvent.click(within(singlePicker).getByTestId('library-picker-cancel-btn'));
    expect(screen.queryByTestId('staged-file-pill-501')).not.toBeInTheDocument();

    // Run Auto-Suggest so optional AI suggestion chips appear in picker
    fireEvent.click(screen.getByTestId('auto-suggest-folders-btn'));
    await screen.findByTestId('accept-suggestion-btn-2026-12-20_0');

    // Select 2 photos and click "Stage for Filing" -> MUST open LibraryFolderPickerModal (not silently stage!)
    fireEvent.click(screen.getByTestId('inbox-checkbox-501'));
    fireEvent.click(screen.getByTestId('inbox-checkbox-502'));
    fireEvent.click(screen.getByTestId('stage-selected-file-btn'));

    const picker = await screen.findByTestId('library-folder-picker-modal');
    expect(picker).toHaveTextContent('Choose Folder for 2 Selected Photos');
    expect(within(picker).getByTestId('library-picker-suggestions')).toHaveTextContent(
      '2026/Family/December 2026',
    );
    // Nothing silently staged before user confirms
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('0 Ready to File');

    // User chooses an exact folder via optional chip or tree
    fireEvent.click(within(picker).getByTestId('library-picker-suggestion-2026/Trips/Coast'));
    expect(screen.queryByTestId('library-folder-picker-modal')).not.toBeInTheDocument();
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent('2026/Trips/Coast');
    expect(screen.getByTestId('staged-file-pill-502')).toHaveTextContent('2026/Trips/Coast');
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('2 Ready to File');

    // 1-click "Unstage" button on photo 501 card unstages photo 501 cleanly
    const unstageBtn501 = screen.getByTestId('unstage-photo-btn-501');
    expect(unstageBtn501).toHaveTextContent('Unstage');
    fireEvent.click(unstageBtn501);
    expect(screen.queryByTestId('staged-file-pill-501')).not.toBeInTheDocument();
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('1 Ready to File');

    // Also stage photo 503 for Trash and verify "Clear All Staged" clears both filing and trash staging
    fireEvent.click(screen.getByTestId('photo-trash-toggle-503'));
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('1 Staged for Trash');

    fireEvent.click(screen.getByTestId('clear-all-staged-btn'));
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('0 Ready to File');
    expect(screen.getByTestId('inbox-staged-counts')).toHaveTextContent('0 Staged for Trash');
    expect(screen.queryByTestId('staged-file-pill-502')).not.toBeInTheDocument();
    expect(screen.queryByTestId('staged-trash-pill-503')).not.toBeInTheDocument();
  });

  it('Feedback #2: LibraryFolderPickerModal performs debounced multi-token/semantic folder search', async () => {
    const searchSpy = vi.spyOn(foldersApi, 'searchFolders').mockResolvedValue({
      query: "evie's birthday",
      items: [
        {
          library_id: MAIN_LIB.id,
          library_name: MAIN_LIB.name,
          folder_path: "2026/Family/Evie's 11th birthday",
          leaf_name: "Evie's 11th birthday",
          asset_count: 47,
          direct_count: 47,
          cover_asset_id: 777,
          cover_url: '/media/proxy/777/micro_320',
          score: 0.96,
          match_reason: 'semantic',
        },
      ],
      total: 1,
      used_semantic: true,
    });

    render(<InboxView onOpenAsset={vi.fn()} />);
    await screen.findByTestId('inbox-tile-501');

    fireEvent.click(screen.getByTestId('photo-stage-file-btn-501'));
    const picker = await screen.findByTestId('library-folder-picker-modal');

    const filterInput = within(picker).getByTestId('library-picker-filter-input');
    fireEvent.change(filterInput, { target: { value: "evie's birthday" } });

    const hit = await within(picker).findByTestId(
      "library-picker-search-hit-2026/Family/Evie's 11th birthday",
    );
    expect(searchSpy).toHaveBeenCalledWith(
      "evie's birthday",
      expect.objectContaining({ libraryId: MAIN_LIB.id }),
    );
    expect(hit).toHaveTextContent("Evie's 11th birthday");
    expect(within(hit).getByTestId('library-picker-match-badge-semantic')).toHaveTextContent(
      'semantic',
    );
    expect(hit).toHaveTextContent('47');

    // Double-click selects the semantic match immediately
    fireEvent.doubleClick(hit);
    expect(screen.queryByTestId('library-folder-picker-modal')).not.toBeInTheDocument();
    expect(screen.getByTestId('staged-file-pill-501')).toHaveTextContent(
      "2026/Family/Evie's 11th birthday",
    );
  });
});
