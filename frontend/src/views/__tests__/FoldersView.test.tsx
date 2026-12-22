import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import * as foldersApiModule from '../../api/folders';
import type { FolderAssetsResponse, FolderTreeResponse } from '../../api/folders';
import type { AssetSummary } from '../../api/types';
import { FoldersView } from '../FoldersView';

vi.mock('../../api/folders', async () => {
  const actual = await vi.importActual<typeof import('../../api/folders')>('../../api/folders');
  return {
    ...actual,
    getFolderTree: vi.fn(),
    getFolderAssets: vi.fn(),
  };
});

const mockedGetFolderTree = vi.mocked(foldersApiModule.getFolderTree);
const mockedGetFolderAssets = vi.mocked(foldersApiModule.getFolderAssets);

const SAMPLE_TREE: FolderTreeResponse = {
  libraries: [
    {
      library_id: 1,
      library_name: 'Photos',
      root_path: '/catalog/photos',
      direct_count: 1,
      total_count: 42,
      cover_asset_id: 101,
      children: [
        {
          path: '2021',
          name: '2021',
          direct_count: 0,
          total_count: 30,
          cover_asset_id: 101,
          children: [
            {
              path: '2021/Kids',
              name: 'Kids',
              direct_count: 2,
              total_count: 18,
              cover_asset_id: 101,
              children: [
                {
                  path: '2021/Kids/April 2021',
                  name: 'April 2021',
                  direct_count: 16,
                  total_count: 16,
                  cover_asset_id: 101,
                  children: [],
                },
              ],
            },
            {
              path: '2021/Beach Trip',
              name: 'Beach Trip',
              direct_count: 12,
              total_count: 12,
              cover_asset_id: 102,
              children: [],
            },
          ],
        },
        {
          path: '2024',
          name: '2024',
          direct_count: 11,
          total_count: 11,
          cover_asset_id: 103,
          children: [],
        },
      ],
    },
  ],
};

function makeAsset(overrides: Partial<AssetSummary> & { id: number; filename: string }): AssetSummary {
  return {
    library_id: 1,
    rel_path: `2021/Kids/April 2021/${overrides.filename}`,
    media_type: 'photo',
    width: 4000,
    height: 3000,
    aspect_ratio: 1.33,
    captured_at: '2021-04-15T12:00:00Z',
    rating: 0,
    flag: 'none',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: null,
    scene_summary: null,
    blurhash_or_color: '#1e2433',
    micro_url: `/media/proxy/${overrides.id}/micro_320`,
    grid_url: `/media/proxy/${overrides.id}/grid_640`,
    ...overrides,
  };
}

const SAMPLE_ASSETS_PAGE1: AssetSummary[] = [
  makeAsset({
    id: 101,
    filename: 'IMG_101.JPG',
    rating: 5,
    flag: 'pick',
    burst_count: 4,
  }),
  makeAsset({
    id: 102,
    filename: 'CLIP_102.MP4',
    media_type: 'video',
    duration_sec: 75,
  }),
];

const SAMPLE_ASSETS_PAGE2: AssetSummary[] = [
  makeAsset({
    id: 103,
    filename: 'IMG_103.JPG',
  }),
];

describe('FoldersView', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedGetFolderTree.mockResolvedValue(SAMPLE_TREE);
    mockedGetFolderAssets.mockImplementation(async (params) => {
      if ((params.offset ?? 0) > 0) {
        return {
          items: SAMPLE_ASSETS_PAGE2,
          total: 3,
          has_more: false,
          next_offset: null,
        } satisfies FolderAssetsResponse;
      }
      return {
        items: SAMPLE_ASSETS_PAGE1,
        total: 3,
        has_more: true,
        next_offset: 2,
      } satisfies FolderAssetsResponse;
    });
  });

  it('renders folder tree, subfolder preview cards, badges, and opens Loupe on photo click', async () => {
    const onOpenAsset = vi.fn();
    const onOpenLoupeWithAssets = vi.fn();

    render(
      <FoldersView
        onOpenAsset={onOpenAsset}
        onOpenLoupeWithAssets={onOpenLoupeWithAssets}
      />,
    );

    // Library root and first-level folders render in tree
    expect(await screen.findByTestId('tree-library-1')).toHaveTextContent('Photos');
    expect(screen.getByTestId('tree-node-1-2021')).toHaveTextContent('2021');
    expect(screen.getByTestId('tree-node-1-2024')).toHaveTextContent('2024');

    // Subfolder preview cards appear at top with lazy cover thumbnails
    const card2021 = screen.getByTestId('subfolder-card-2021');
    const cardImg = within(card2021).getByRole('img', { name: '2021' });
    expect(cardImg).toHaveAttribute('src', '/media/proxy/101/micro_320');
    expect(cardImg).toHaveAttribute('loading', 'lazy');

    // Photo grid renders video duration and burst badges
    expect(await screen.findByTestId('folder-burst-badge-101')).toHaveTextContent('4');
    expect(screen.getByTestId('folder-video-duration-102')).toHaveTextContent('1:15');

    // Clicking a photo invokes onOpenAsset(asset, loadedAssets) and onOpenLoupeWithAssets
    fireEvent.click(screen.getByTestId('folder-asset-tile-101'));
    expect(onOpenAsset).toHaveBeenCalledTimes(1);
    expect(onOpenAsset).toHaveBeenCalledWith(SAMPLE_ASSETS_PAGE1[0], SAMPLE_ASSETS_PAGE1);
    expect(onOpenLoupeWithAssets).toHaveBeenCalledWith(SAMPLE_ASSETS_PAGE1, 0);

    // Load More appends page 2
    fireEvent.click(screen.getByTestId('folder-load-more'));
    expect(await screen.findByTestId('folder-asset-tile-103')).toBeInTheDocument();
  });

  it('filters folder tree and auto-expands matching deep branches', async () => {
    render(<FoldersView />);

    await screen.findByTestId('tree-node-1-2021');
    // Deep child is initially collapsed
    expect(screen.queryByTestId('tree-node-1-2021/Kids/April 2021')).not.toBeInTheDocument();

    const filterInput = screen.getByTestId('folders-filter-input');
    fireEvent.change(filterInput, { target: { value: 'April' } });

    // Matching branch auto-expands and non-matching siblings hide
    expect(screen.getByTestId('tree-node-1-2021/Kids/April 2021')).toBeInTheDocument();
    expect(screen.queryByTestId('tree-node-1-2024')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tree-node-1-2021/Beach Trip')).not.toBeInTheDocument();

    // Clearing filter restores full tree
    fireEvent.click(screen.getByLabelText('Clear folder filter'));
    expect(screen.getByTestId('tree-node-1-2024')).toBeInTheDocument();
  });

  it('supports subfolder card drill-down, breadcrumb navigation, Include Subfolders toggle, and Sort', async () => {
    render(<FoldersView />);

    await screen.findByTestId('subfolder-card-2021');

    // Drill down via subfolder card: Photos -> 2021 -> Kids -> April 2021
    fireEvent.click(screen.getByTestId('subfolder-card-2021'));
    await waitFor(() => {
      expect(mockedGetFolderAssets).toHaveBeenLastCalledWith(
        expect.objectContaining({
          library_id: 1,
          folder_path: '2021',
          include_subfolders: true,
          sort: 'newest',
        }),
        expect.any(AbortSignal),
      );
    });

    fireEvent.click(screen.getByTestId('subfolder-card-2021/Kids'));
    fireEvent.click(screen.getByTestId('subfolder-card-2021/Kids/April 2021'));

    const breadcrumbNav = screen.getByTestId('folder-breadcrumbs');
    expect(within(breadcrumbNav).getByText('Photos')).toBeInTheDocument();
    expect(within(breadcrumbNav).getByText('2021')).toBeInTheDocument();
    expect(within(breadcrumbNav).getByText('Kids')).toBeInTheDocument();
    expect(within(breadcrumbNav).getByText('April 2021')).toBeInTheDocument();

    // Navigate back up via clickable breadcrumb ("2021")
    fireEvent.click(within(breadcrumbNav).getByRole('button', { name: '2021' }));
    await waitFor(() => {
      expect(mockedGetFolderAssets).toHaveBeenLastCalledWith(
        expect.objectContaining({
          library_id: 1,
          folder_path: '2021',
        }),
        expect.any(AbortSignal),
      );
    });

    // Toggle "Include subfolders" off
    const toggle = screen.getByLabelText(/Include subfolders/i);
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    await waitFor(() => {
      expect(mockedGetFolderAssets).toHaveBeenLastCalledWith(
        expect.objectContaining({
          library_id: 1,
          folder_path: '2021',
          include_subfolders: false,
        }),
        expect.any(AbortSignal),
      );
    });

    // Change Sort selector to filename
    const sortSelect = screen.getByLabelText('Sort photos');
    fireEvent.change(sortSelect, { target: { value: 'filename' } });
    await waitFor(() => {
      expect(mockedGetFolderAssets).toHaveBeenLastCalledWith(
        expect.objectContaining({
          library_id: 1,
          folder_path: '2021',
          include_subfolders: false,
          sort: 'filename',
        }),
        expect.any(AbortSignal),
      );
    });
  });
});
