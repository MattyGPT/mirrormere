import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as sharingApiModule from '../../api/sharing';
import type { ShareDestination, ShareLink } from '../../api/sharing';
import { ShareModal } from '../../components/ShareModal';
import { SharedLinksView } from '../SharedLinksView';

vi.mock('../../api/sharing', async () => {
  const actual = await vi.importActual<typeof import('../../api/sharing')>('../../api/sharing');
  return {
    ...actual,
    copyAssetToClipboard: vi.fn(),
    downloadShareZip: vi.fn(),
    exportShareFolder: vi.fn(),
    revealInFileManager: vi.fn(),
    createShareLink: vi.fn(),
    listShareLinks: vi.fn(),
    revokeShareLink: vi.fn(),
    getShareEdgeStatus: vi.fn(),
    syncShareLinkEdge: vi.fn(),
    getShareLinkFavorites: vi.fn(),
    listShareDestinations: vi.fn(),
    createShareDestination: vi.fn(),
    deleteShareDestination: vi.fn(),
    publishShare: vi.fn(),
  };
});

const mockedCopyClipboard = vi.mocked(sharingApiModule.copyAssetToClipboard);
const mockedDownloadZip = vi.mocked(sharingApiModule.downloadShareZip);
const mockedExportFolder = vi.mocked(sharingApiModule.exportShareFolder);
const mockedReveal = vi.mocked(sharingApiModule.revealInFileManager);
const mockedCreateLink = vi.mocked(sharingApiModule.createShareLink);
const mockedListLinks = vi.mocked(sharingApiModule.listShareLinks);
const mockedRevokeLink = vi.mocked(sharingApiModule.revokeShareLink);
const mockedEdgeStatus = vi.mocked(sharingApiModule.getShareEdgeStatus);
const mockedSyncEdge = vi.mocked(sharingApiModule.syncShareLinkEdge);
const mockedLinkFavorites = vi.mocked(sharingApiModule.getShareLinkFavorites);
const mockedListDestinations = vi.mocked(sharingApiModule.listShareDestinations);
const mockedCreateDestination = vi.mocked(sharingApiModule.createShareDestination);
const mockedDeleteDestination = vi.mocked(sharingApiModule.deleteShareDestination);
const mockedPublishShare = vi.mocked(sharingApiModule.publishShare);

const writeTextMock = vi.fn().mockResolvedValue(undefined);

const SAMPLE_ACTIVE_LINK: ShareLink = {
  id: 11,
  token: 'tok_summer_kyoto_abc',
  title: 'Kyoto Highlights',
  provider: 'tailscale_lan',
  status: 'active',
  share_url: '/s/tok_summer_kyoto_abc',
  asset_count: 8,
  cover_asset_id: 401,
  strip_metadata: true,
  bake_edits: true,
  size_preset: '2k',
  allow_download: true,
  has_password: true,
  expires_at: '2027-01-15T00:00:00Z',
  view_count: 14,
  created_at: '2026-12-20T10:00:00Z',
  revoked_at: null,
};

const SAMPLE_REVOKED_LINK: ShareLink = {
  id: 12,
  token: 'tok_old_album_xyz',
  title: 'Old Weekend Batch',
  provider: 'tailscale_lan',
  status: 'revoked',
  share_url: '/s/tok_old_album_xyz',
  asset_count: 3,
  cover_asset_id: 402,
  strip_metadata: false,
  bake_edits: true,
  size_preset: '4k',
  allow_download: false,
  has_password: false,
  expires_at: null,
  view_count: 2,
  created_at: '2026-11-10T10:00:00Z',
  revoked_at: '2026-12-01T12:00:00Z',
};

const SAMPLE_DEST: ShareDestination = {
  id: 7,
  name: 'Cloudflare R2 Family',
  provider: 's3_r2',
  config: {
    endpoint_url: 'https://r2.example.com',
    bucket: 'family-albums',
    public_base_url: 'https://albums.example.com',
  },
  is_default: true,
  created_at: '2026-12-18T08:00:00Z',
};

describe('ShareModal & SharedLinksView (Sharing Suite)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: writeTextMock },
    });
    vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'selected',
      path: '/exports/clean-photos',
      suggested_name: 'clean-photos',
      backend: 'zenity',
    });
    mockedCopyClipboard.mockResolvedValue({
      copied: true,
      method: 'wl-copy',
      byte_size: 420_000,
      filename: 'IMG_101.png',
      message: 'Copied to Wayland clipboard',
    });
    mockedDownloadZip.mockResolvedValue({
      blob: new Blob(['zipdata'], { type: 'application/zip' }),
      filename: 'Autumn_Trip.zip',
      byte_size: 2_400_000,
    });
    mockedExportFolder.mockResolvedValue({
      exported_count: 2,
      output_dir: '/exports/clean-photos',
      files: ['IMG_101.jpg', 'IMG_102.jpg'],
      total_bytes: 1_850_000,
      handoff_url: null,
    });
    mockedReveal.mockResolvedValue({
      opened: true,
      path: '/exports/clean-photos',
    });
    mockedCreateLink.mockResolvedValue(SAMPLE_ACTIVE_LINK);
    mockedListLinks.mockResolvedValue({
      links: [SAMPLE_ACTIVE_LINK, SAMPLE_REVOKED_LINK],
    });
    mockedRevokeLink.mockResolvedValue({
      ...SAMPLE_ACTIVE_LINK,
      status: 'revoked',
      revoked_at: '2026-12-23T18:00:00Z',
    });
    mockedEdgeStatus.mockResolvedValue({
      public_origin: 'https://mirrormere.app',
      oci_configured: true,
      oci_host: 'ubuntu@100.68.150.123',
      oci_shares_dir: '/opt/mirrormere-edge/shares',
    });
    mockedSyncEdge.mockResolvedValue({
      ...SAMPLE_ACTIVE_LINK,
      favorite_count: 2,
      edge_status: 'synced',
      provider: 'oci_edge',
    });
    mockedLinkFavorites.mockResolvedValue({
      link_id: 11,
      total_favorites: 2,
      items: [
        {
          asset_id: 401,
          filename: 'IMG_401.jpg',
          stem: 'IMG_401',
          captured_at_utc: '2026-11-14T16:00:00Z',
          count: 2,
          visitors: ['Mom', 'Dad'],
        },
      ],
    });
    mockedListDestinations.mockResolvedValue({
      destinations: [SAMPLE_DEST],
    });
    mockedCreateDestination.mockResolvedValue({
      id: 8,
      name: 'Backblaze B2',
      provider: 's3_r2',
      config: {
        endpoint_url: 'https://s3.us-west-004.backblazeb2.com',
        bucket: 'photo-shares',
      },
      created_at: '2026-12-23T18:00:00Z',
    });
    mockedDeleteDestination.mockResolvedValue({ deleted: true });
    mockedPublishShare.mockResolvedValue({
      provider: 'encrypted_gallery',
      published_count: 2,
      output_dir: '/exports/encrypted-album',
      url: null,
      message: 'Encrypted gallery generated with AES-256-GCM.',
    });
  });

  it('enforces privacy defaults (Strip GPS ON, Include Edits ON, 2K preset), renders preview strip, and closes on Escape/backdrop', () => {
    const onClose = vi.fn();
    render(
      <ShareModal
        isOpen={true}
        assetIds={[1, 2, 3, 4, 5, 6, 7, 8]}
        defaultTitle="Autumn Trip"
        onClose={onClose}
      />,
    );

    // Strip GPS & Camera Info is ON by default
    const stripToggle = screen.getByTestId('toggle-strip-metadata');
    expect(stripToggle).toHaveAttribute('aria-checked', 'true');

    // Include Edits & AI Cleanup is ON by default
    const editsToggle = screen.getByTestId('toggle-bake-edits');
    expect(editsToggle).toHaveAttribute('aria-checked', 'true');

    // 2K size preset is selected by default
    expect(screen.getByTestId('size-preset-2k')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('size-preset-4k')).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByTestId('size-preset-original')).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByTestId('size-preset-compact')).toHaveAttribute('aria-checked', 'false');

    // Preview strip renders first 6 thumbnails + "+2 more" pill
    const strip = screen.getByTestId('share-thumbnail-strip');
    expect(within(strip).getAllByRole('img')).toHaveLength(6);
    expect(screen.getByTestId('share-overflow-pill')).toHaveTextContent('+2 more');

    // Multi-photo selection disables clipboard copy
    expect(screen.getByTestId('quick-copy-clipboard-btn')).toBeDisabled();

    // Escape closes modal
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);

    // Backdrop click closes modal
    fireEvent.click(screen.getByTestId('share-modal-backdrop'));
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('copies single photo to clipboard and shows confirmation', async () => {
    render(
      <ShareModal
        isOpen={true}
        assetIds={[101]}
        defaultTitle="Mountain Sunrise"
        onClose={vi.fn()}
      />,
    );

    const copyBtn = screen.getByTestId('quick-copy-clipboard-btn');
    expect(copyBtn).toBeEnabled();
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(mockedCopyClipboard).toHaveBeenCalledWith({
        asset_id: 101,
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
      });
    });

    expect(await screen.findByTestId('clipboard-result')).toHaveTextContent('Copied to clipboard!');
  });

  it('downloads ZIP archive respecting shared privacy and size preset toggles', async () => {
    render(
      <ShareModal
        isOpen={true}
        assetIds={[101, 102]}
        defaultTitle="Autumn Trip"
        onClose={vi.fn()}
      />,
    );

    // Switch size preset to 4K and toggle Strip GPS OFF to verify propagation
    fireEvent.click(screen.getByTestId('size-preset-4k'));
    fireEvent.click(screen.getByTestId('toggle-strip-metadata'));
    expect(screen.getByTestId('toggle-strip-metadata')).toHaveAttribute('aria-checked', 'false');

    fireEvent.click(screen.getByTestId('quick-download-zip-btn'));

    await waitFor(() => {
      expect(mockedDownloadZip).toHaveBeenCalledWith({
        asset_ids: [101, 102],
        album_name: 'Autumn Trip',
        strip_metadata: false,
        bake_edits: true,
        size_preset: '4k',
        output_format: 'jpeg',
      });
    });

    expect(await screen.findByTestId('zip-download-result')).toHaveTextContent('Autumn_Trip.zip');
  });

  it('exports clean copies to a chosen folder and reveals in file manager', async () => {
    render(
      <ShareModal
        isOpen={true}
        assetIds={[101, 102]}
        defaultTitle="Family Dinner"
        onClose={vi.fn()}
      />,
    );

    // Pick folder via native directory picker
    fireEvent.click(screen.getByTestId('quick-export-browse-btn'));
    await waitFor(() => {
      expect(screen.getByTestId('quick-export-folder-input')).toHaveValue('/exports/clean-photos');
    });

    // Export clean copies
    fireEvent.click(screen.getByTestId('quick-export-folder-btn'));
    await waitFor(() => {
      expect(mockedExportFolder).toHaveBeenCalledWith({
        asset_ids: [101, 102],
        mode: 'folder',
        output_dir: '/exports/clean-photos',
        album_name: 'Family Dinner',
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
        output_format: 'jpeg',
      });
    });

    // Reveal in File Manager
    const revealBtn = await screen.findByTestId('quick-export-reveal-btn');
    fireEvent.click(revealBtn);

    await waitFor(() => {
      expect(mockedReveal).toHaveBeenCalledWith('/exports/clean-photos');
    });
    expect(await screen.findByTestId('share-reveal-feedback')).toHaveTextContent(
      '/exports/clean-photos',
    );
  });

  it('creates a live Share Link, copies its URL, and triggers Manage all links', async () => {
    const onOpenSharedLinks = vi.fn();
    render(
      <ShareModal
        isOpen={true}
        assetIds={[401, 402]}
        defaultTitle="Kyoto Highlights"
        onClose={vi.fn()}
        onOpenSharedLinks={onOpenSharedLinks}
      />,
    );

    fireEvent.click(screen.getByTestId('share-tab-link'));
    fireEvent.change(screen.getByTestId('link-password-input'), {
      target: { value: 'sakura-2026' },
    });
    fireEvent.change(screen.getByTestId('link-expiry-select'), {
      target: { value: '24' },
    });
    fireEvent.click(screen.getByTestId('link-allow-download-checkbox'));
    fireEvent.click(screen.getByTestId('create-share-link-btn'));

    await waitFor(() => {
      expect(mockedCreateLink).toHaveBeenCalledWith({
        title: 'Kyoto Highlights',
        asset_ids: [401, 402],
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
        allow_download: false,
        password: 'sakura-2026',
        expires_in_hours: 24,
      });
    });

    expect(await screen.findByTestId('created-share-link-card')).toBeInTheDocument();

    // Copy generated link
    fireEvent.click(screen.getByTestId('created-link-copy-btn'));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith(expect.stringContaining('/s/tok_summer_kyoto_abc'));
    });

    // Manage all links callback
    fireEvent.click(screen.getByTestId('created-link-manage-all-btn'));
    expect(onOpenSharedLinks).toHaveBeenCalledTimes(1);
  });

  it('stages a Google Photos handoff batch with Open Folder and Open photos.google.com link', async () => {
    mockedExportFolder.mockResolvedValueOnce({
      exported_count: 3,
      output_dir: '/exports/google_photos/20261223_Trip',
      files: ['a.jpg', 'b.jpg', 'c.jpg'],
      total_bytes: 3_100_000,
      handoff_url: 'https://photos.google.com',
    });

    render(
      <ShareModal
        isOpen={true}
        assetIds={[1, 2, 3]}
        defaultTitle="Trip"
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId('share-tab-google_photos'));
    fireEvent.click(screen.getByTestId('google-photos-prepare-btn'));

    await waitFor(() => {
      expect(mockedExportFolder).toHaveBeenCalledWith({
        asset_ids: [1, 2, 3],
        mode: 'google_photos_handoff',
        album_name: 'Trip',
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
      });
    });

    expect(await screen.findByTestId('google-photos-staged-path')).toHaveTextContent(
      '/exports/google_photos/20261223_Trip',
    );
    const webLink = screen.getByTestId('google-photos-open-web-link');
    expect(webLink).toHaveAttribute('href', 'https://photos.google.com');

    fireEvent.click(screen.getByTestId('google-photos-open-folder-btn'));
    await waitFor(() => {
      expect(mockedReveal).toHaveBeenCalledWith('/exports/google_photos/20261223_Trip');
    });
  });

  it('exports Encrypted Gallery and publishes Self-Hosted Static bundle + S3/R2 destination', async () => {
    render(
      <ShareModal
        isOpen={true}
        assetIds={[201, 202]}
        defaultTitle="Secret Album"
        onClose={vi.fn()}
      />,
    );

    // 1. Encrypted Gallery
    fireEvent.click(screen.getByTestId('share-tab-encrypted'));
    fireEvent.change(screen.getByTestId('encrypted-password-input'), {
      target: { value: 'zero-knowledge-pass' },
    });
    fireEvent.click(screen.getByTestId('encrypted-export-btn'));

    await waitFor(() => {
      expect(mockedPublishShare).toHaveBeenCalledWith({
        provider: 'encrypted_gallery',
        title: 'Secret Album',
        asset_ids: [201, 202],
        output_dir: null,
        password: 'zero-knowledge-pass',
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
      });
    });
    expect(await screen.findByTestId('encrypted-export-result')).toHaveTextContent(
      '/exports/encrypted-album',
    );

    // 2. Hosted Server -> Self-Hosted Static Album Bundle
    mockedPublishShare.mockResolvedValueOnce({
      provider: 'self_hosted_static',
      published_count: 2,
      output_dir: '/exports/static-album',
      url: null,
      message: 'Static bundle ready for Caddy/Nginx.',
    });

    fireEvent.click(screen.getByTestId('share-tab-hosted'));
    fireEvent.click(screen.getByTestId('static-publish-btn'));

    await waitFor(() => {
      expect(mockedPublishShare).toHaveBeenCalledWith({
        provider: 'self_hosted_static',
        title: 'Secret Album',
        asset_ids: [201, 202],
        output_dir: null,
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
      });
    });
    expect(await screen.findByTestId('static-publish-result')).toHaveTextContent(
      '/exports/static-album',
    );

    // 3. Hosted Server -> S3 / R2 streamlined saved destinations dropdown + publish
    mockedPublishShare.mockResolvedValueOnce({
      provider: 's3_r2',
      published_count: 2,
      output_dir: null,
      url: 'https://albums.example.com/secret-album/index.html',
      message: 'Uploaded to Cloudflare R2.',
    });

    fireEvent.click(screen.getByTestId('hosted-mode-s3'));
    const destSelect = (await screen.findByTestId(
      's3-destination-select',
    )) as HTMLSelectElement;
    expect(destSelect.value).toBe('7');
    expect(destSelect).toHaveTextContent('Cloudflare R2 Family (family-albums)');

    // Raw inline S3 credential form is no longer in ShareModal
    expect(screen.queryByLabelText('Access Key ID')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Secret Access Key')).not.toBeInTheDocument();

    // Publish to the saved destination (id 7)
    fireEvent.click(screen.getByTestId('s3-publish-btn'));
    await waitFor(() => {
      expect(mockedPublishShare).toHaveBeenCalledWith({
        provider: 's3_r2',
        title: 'Secret Album',
        asset_ids: [201, 202],
        destination_id: 7,
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
      });
    });
    expect(await screen.findByTestId('s3-publish-result')).toHaveTextContent(
      'Uploaded to Cloudflare R2.',
    );
  });

  it('shows Settings -> Remote & Edge Sync callout when no S3/R2 destinations are configured', async () => {
    mockedListDestinations.mockResolvedValueOnce({ destinations: [] });
    const onOpenSettings = vi.fn();

    render(
      <ShareModal
        isOpen={true}
        assetIds={[201, 202]}
        defaultTitle="Empty S3 Test"
        onClose={vi.fn()}
        onOpenSettings={onOpenSettings}
      />,
    );

    fireEvent.click(screen.getByTestId('share-tab-hosted'));
    fireEvent.click(screen.getByTestId('hosted-mode-s3'));

    const callout = await screen.findByTestId('s3-no-destinations-callout');
    expect(callout).toHaveTextContent(/Settings → Remote & Edge Sync/i);
    expect(screen.getByTestId('s3-publish-btn')).toBeDisabled();

    fireEvent.click(screen.getByTestId('s3-open-settings-btn'));
    expect(onOpenSettings).toHaveBeenCalledWith('remote_edge_sync');
  });

  it('sends Guest Proofing Pick Goal (pick_goal_count) when entered and omits it when left blank', async () => {
    render(
      <ShareModal
        isOpen={true}
        assetIds={[401, 402]}
        defaultTitle="Wedding Proofing"
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId('share-tab-link'));
    const pickGoalInput = screen.getByTestId('link-pick-goal-input') as HTMLInputElement;
    expect(pickGoalInput.value).toBe('');
    expect(
      screen.getByText(/Ask guests to pick up to 30 favorites for our album/i),
    ).toBeInTheDocument();

    fireEvent.change(pickGoalInput, { target: { value: '30' } });
    fireEvent.click(screen.getByTestId('create-share-link-btn'));

    await waitFor(() => {
      expect(mockedCreateLink).toHaveBeenCalledWith({
        title: 'Wedding Proofing',
        asset_ids: [401, 402],
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
        allow_download: true,
        password: null,
        expires_in_hours: 168,
        pick_goal_count: 30,
      });
    });
  });

  it('lists shared links with cover thumbnails & badges, filters by status, copies URL, and revokes via inline confirmation', async () => {
    const onBack = vi.fn();
    render(<SharedLinksView onBack={onBack} />);

    // Both active & revoked cards appear initially
    const activeCard = await screen.findByTestId('shared-link-card-11');
    const revokedCard = screen.getByTestId('shared-link-card-12');

    // Cover thumbnail, title, photo count, view count, and privacy badges
    const coverImg = within(activeCard).getByRole('img', { name: 'Kyoto Highlights' });
    expect(coverImg).toHaveAttribute('src', '/media/proxy/401/micro_320');
    expect(activeCard).toHaveTextContent('Kyoto Highlights');
    expect(activeCard).toHaveTextContent('8 photos');
    expect(activeCard).toHaveTextContent('14 views');
    expect(activeCard).toHaveTextContent('GPS Stripped');
    expect(activeCard).toHaveTextContent('Password');
    expect(activeCard).toHaveTextContent(/Expires/i);

    // Filter to Active hides revoked card
    fireEvent.click(screen.getByTestId('shared-links-filter-active'));
    expect(screen.getByTestId('shared-link-card-11')).toBeInTheDocument();
    expect(screen.queryByTestId('shared-link-card-12')).not.toBeInTheDocument();

    // Filter to Revoked shows only revoked card
    fireEvent.click(screen.getByTestId('shared-links-filter-revoked'));
    expect(screen.getByTestId('shared-link-card-12')).toBeInTheDocument();
    expect(screen.queryByTestId('shared-link-card-11')).not.toBeInTheDocument();
    expect(revokedCard).toBeDefined();

    // Back to All
    fireEvent.click(screen.getByTestId('shared-links-filter-all'));

    // Copy URL copies resolved share URL
    fireEvent.click(screen.getByTestId('shared-link-copy-11'));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith(expect.stringContaining('/s/tok_summer_kyoto_abc'));
    });

    // Inline-confirmed Revoke: Cancel aborts without calling API
    fireEvent.click(screen.getByTestId('shared-link-revoke-11'));
    expect(screen.getByTestId('shared-link-confirm-revoke-11')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('shared-link-cancel-revoke-11'));
    expect(mockedRevokeLink).not.toHaveBeenCalled();

    // Inline-confirmed Revoke: Confirm Revoke calls DELETE and updates badge to revoked
    fireEvent.click(screen.getByTestId('shared-link-revoke-11'));
    fireEvent.click(screen.getByTestId('shared-link-confirm-revoke-11'));

    await waitFor(() => {
      expect(mockedRevokeLink).toHaveBeenCalledWith(11);
    });
    expect(await screen.findByTestId('shared-link-status-11')).toHaveTextContent(/revoked/i);
    expect(screen.getByTestId('shared-links-status')).toHaveTextContent('Revoked "Kyoto Highlights"');

    // Back button works
    fireEvent.click(screen.getByTestId('shared-links-back-btn'));
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it('creates an OCI Edge Public Share Gallery with theme, custom slug, description, and cover photo', async () => {
    mockedCreateLink.mockResolvedValueOnce({
      ...SAMPLE_ACTIVE_LINK,
      slug: 'demich-visit-nov-14',
      theme: 'paper',
      edge_status: 'synced',
      share_url: 'https://mirrormere.app/s/demich-visit-nov-14',
    });

    render(
      <ShareModal
        isOpen={true}
        assetIds={[401, 402]}
        defaultTitle="Demich Visit - Nov 14"
        onClose={vi.fn()}
      />,
    );

    fireEvent.click(screen.getByTestId('share-tab-link'));
    expect(await screen.findByTestId('share-oci-edge-pill')).toHaveTextContent('OCI Edge');

    // Select Editorial Paper theme, custom slug, album note, and second thumbnail as cover
    fireEvent.click(screen.getByTestId('link-theme-paper'));
    fireEvent.change(screen.getByTestId('link-slug-input'), {
      target: { value: 'demich-visit-nov-14' },
    });
    fireEvent.change(screen.getByTestId('link-description-input'), {
      target: { value: 'Heart your favorites!' },
    });
    const strip = screen.getByTestId('share-thumbnail-strip');
    const coverButtons = within(strip).getAllByRole('button');
    fireEvent.click(coverButtons[1]!);

    fireEvent.click(screen.getByTestId('create-share-link-btn'));

    await waitFor(() => {
      expect(mockedCreateLink).toHaveBeenCalledWith({
        title: 'Demich Visit - Nov 14',
        asset_ids: [401, 402],
        strip_metadata: true,
        bake_edits: true,
        size_preset: '2k',
        allow_download: true,
        password: null,
        expires_in_hours: 168,
        slug: 'demich-visit-nov-14',
        description: 'Heart your favorites!',
        theme: 'paper',
        cover_asset_id: 402,
      });
    });

    expect(await screen.findByTestId('created-link-edge-badge')).toHaveTextContent(
      'Synced to OCI Edge',
    );
    expect(screen.getByTestId('created-link-url-input')).toHaveValue(
      'https://mirrormere.app/s/demich-visit-nov-14',
    );
  });

  it('syncs a shared link to OCI Edge and expands Guest Favorite Picks in SharedLinksView', async () => {
    mockedListLinks.mockResolvedValueOnce({
      links: [
        {
          ...SAMPLE_ACTIVE_LINK,
          slug: 'kyoto-highlights',
          favorite_count: 2,
          edge_status: 'bundled',
        },
      ],
    });

    render(<SharedLinksView />);

    await screen.findByTestId('shared-link-card-11');

    // Sync to OCI Edge
    fireEvent.click(screen.getByTestId('shared-link-sync-11'));
    await waitFor(() => {
      expect(mockedSyncEdge).toHaveBeenCalledWith(11);
    });
    expect(await screen.findByTestId('shared-link-edge-11')).toHaveTextContent('OCI Edge');

    // Expand guest favorites drawer
    fireEvent.click(screen.getByTestId('shared-link-favs-btn-11'));
    await waitFor(() => {
      expect(mockedLinkFavorites).toHaveBeenCalledWith(11);
    });
    const drawer = await screen.findByTestId('shared-link-favs-drawer-11');
    expect(drawer).toHaveTextContent('IMG_401.jpg');
    expect(drawer).toHaveTextContent('Mom, Dad');
  });
});
