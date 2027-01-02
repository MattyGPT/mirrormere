import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AnalyticsOverviewResponse } from '../../api/analytics';
import { AnalyticsView, ShareAnalyticsDrawer } from '../AnalyticsView';

const getAnalyticsOverviewMock = vi.fn();
const getSingleShareAnalyticsMock = vi.fn();
const updateAnalyticsSettingsMock = vi.fn();
const pruneAnalyticsMock = vi.fn();
const purgeAnalyticsEventsMock = vi.fn();

vi.mock('../../api/analytics', () => ({
  getAnalyticsOverview: (...args: unknown[]) => getAnalyticsOverviewMock(...args),
  getSingleShareAnalytics: (...args: unknown[]) => getSingleShareAnalyticsMock(...args),
  getAnalyticsExportCsvUrl: () => '/api/analytics/export.csv?range=30d',
  updateAnalyticsSettings: (...args: unknown[]) => updateAnalyticsSettingsMock(...args),
  pruneAnalytics: (...args: unknown[]) => pruneAnalyticsMock(...args),
  purgeAnalyticsEvents: (...args: unknown[]) => purgeAnalyticsEventsMock(...args),
}));

const MOCK_OVERVIEW: AnalyticsOverviewResponse = {
  range: '30d',
  surface: 'all',
  granularity: 'day',
  include_owner: false,
  include_bots: false,
  share_link_id: null,
  selected_share: null,
  settings: {
    enabled: true,
    retention_days: 90,
    exclude_owner_default: true,
  },
  summary: {
    views: 248,
    total_events: 412,
    unique_visitors: 64,
    sessions: 89,
    downloads: 19,
    zip_downloads: 7,
    photo_downloads: 12,
    lightbox_opens: 103,
    favorites: 24,
    notes: 6,
    api_errors: 0,
    avg_duration_ms: 95_000,
    views_per_session: 2.79,
    bounce_rate_pct: 22.5,
    active_now: 2,
    bot_hits: 14,
    views_delta_pct: 32.5,
    visitors_delta_pct: 18.0,
    downloads_delta_pct: 40.0,
    sessions_delta_pct: 15.2,
  },
  timeseries: [
    {
      bucket: '2027-01-01',
      views: 110,
      unique_visitors: 30,
      downloads: 8,
      app_views: 40,
      about_views: 20,
      share_views: 50,
    },
    {
      bucket: '2027-01-02',
      views: 138,
      unique_visitors: 34,
      downloads: 11,
      app_views: 48,
      about_views: 25,
      share_views: 65,
    },
  ],
  surfaces: [
    { surface: 'share', label: 'Share Galleries', views: 115, events: 210, unique_visitors: 42, share_pct: 46.4 },
    { surface: 'app', label: 'Mirrormere App', views: 88, events: 140, unique_visitors: 3, share_pct: 35.5 },
    { surface: 'about', label: 'About & Homepage', views: 45, events: 62, unique_visitors: 25, share_pct: 18.1 },
  ],
  top_shares: [
    {
      share_link_id: 7,
      token: 'piano-recital',
      title: 'Piano Recital December',
      status: 'active',
      lifetime_views: 120,
      views: 92,
      unique_visitors: 28,
      zip_downloads: 5,
      photo_downloads: 9,
      total_downloads: 14,
      lightbox_opens: 74,
      favorites: 18,
      notes: 4,
      last_viewed_at: '2027-01-02T15:00:00Z',
      sparkline_14d: [0, 1, 2, 4, 6, 8, 10, 12, 9, 7, 11, 8, 6, 8],
    },
  ],
  top_pages: [
    { path: '/about', surface: 'about', label: 'About Mirrormere', views: 45, unique_visitors: 25, avg_duration_ms: 68_000, share_pct: 52.0 },
  ],
  referrers: [
    { referrer: 'Direct', views: 160, unique_visitors: 40, share_pct: 64.5 },
    { referrer: 'GitHub', views: 44, unique_visitors: 21, share_pct: 17.7 },
  ],
  countries: [
    { country_code: 'US', label: 'United States', views: 190, unique_visitors: 52, share_pct: 76.6 },
    { country_code: 'LAN', label: 'Local / Tailscale', views: 58, unique_visitors: 12, share_pct: 23.4 },
  ],
  devices: {
    device_types: [
      { label: 'mobile', views: 140, unique_visitors: 38, share_pct: 56.5 },
      { label: 'desktop', views: 108, unique_visitors: 26, share_pct: 43.5 },
    ],
    browsers: [{ label: 'Safari', views: 120, unique_visitors: 35, share_pct: 55.0 }],
    operating_systems: [{ label: 'iOS', views: 118, unique_visitors: 34, share_pct: 54.0 }],
  },
  features: [
    { event_type: 'lightbox_open', label: 'Gallery Lightbox Open', count: 103, unique_visitors: 31 },
    { event_type: 'search', label: 'Hybrid Search', count: 29, unique_visitors: 2 },
  ],
  actors: [
    { actor: 'matt', client_kind: 'web', events: 110, views: 70, last_seen_at: '2027-01-02T15:55:00Z' },
  ],
  top_photos: [
    {
      asset_id: 501,
      filename: 'DSC02450.jpg',
      share_token: 'piano-recital',
      share_title: 'Piano Recital December',
      thumb_url: '/media/501/thumb?size=256',
      lightbox_opens: 22,
      downloads: 4,
      favorites: 5,
      unique_visitors: 14,
    },
  ],
  recent_events: [
    {
      id: 1001,
      occurred_at: '2027-01-02T15:58:00Z',
      surface: 'share',
      event_type: 'zip_download',
      event_label: 'Album ZIP Download',
      path: '/s/piano-recital',
      target_label: 'Piano Recital December',
      share_link_id: 7,
      share_token: 'piano-recital',
      asset_id: null,
      asset_filename: null,
      actor_username: null,
      is_owner: false,
      client_kind: 'web',
      is_bot: false,
      referrer: 'Direct',
      country_code: 'US',
      country_label: 'United States',
      region: 'PA',
      device_type: 'mobile',
      browser: 'Safari',
      os: 'iOS',
      duration_ms: null,
      status_code: 200,
      meta: null,
    },
  ],
};

describe('AnalyticsView & ShareAnalyticsDrawer', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getAnalyticsOverviewMock.mockResolvedValue(MOCK_OVERVIEW);
    getSingleShareAnalyticsMock.mockResolvedValue({
      ...MOCK_OVERVIEW,
      surface: 'share',
      share_link_id: 7,
      selected_share: MOCK_OVERVIEW.top_shares[0],
    });
    updateAnalyticsSettingsMock.mockResolvedValue({
      enabled: true,
      retention_days: 180,
      exclude_owner_default: true,
    });
    pruneAnalyticsMock.mockResolvedValue({
      rollups_upserted: 3,
      raw_events_pruned: 12,
      retention_days: 90,
    });
    purgeAnalyticsEventsMock.mockResolvedValue({
      raw_events_deleted: 10,
      rollups_deleted: 2,
    });
  });

  it('renders KPI strip, live count, chart, top shares, top photos, and drills into a share', async () => {
    render(<AnalyticsView />);

    await waitFor(() => {
      expect(screen.getByTestId('kpi-views')).toHaveTextContent('248');
    });
    expect(screen.getByTestId('kpi-visitors')).toHaveTextContent('64');
    expect(screen.getByTestId('kpi-downloads')).toHaveTextContent('19');
    expect(screen.getByTestId('analytics-live-badge')).toHaveTextContent('2 active now');
    expect(screen.getByTestId('analytics-timeseries-chart')).toBeInTheDocument();
    expect(screen.getByTestId('analytics-top-photos')).toHaveTextContent('DSC02450.jpg');

    // Click share row to drill into share_link_id=7
    fireEvent.click(screen.getByTestId('analytics-share-row-7'));
    await waitFor(() => {
      expect(getAnalyticsOverviewMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ share_link_id: 7, surface: 'share' }),
        expect.any(AbortSignal),
      );
    });
    expect(screen.getByTestId('analytics-selected-share-chip')).toBeInTheDocument();

    // Switch range to 7d
    fireEvent.click(screen.getByTestId('analytics-range-7d'));
    await waitFor(() => {
      expect(getAnalyticsOverviewMock).toHaveBeenLastCalledWith(
        expect.objectContaining({ range: '7d' }),
        expect.any(AbortSignal),
      );
    });
  });

  it('renders ShareAnalyticsDrawer inline for a single share gallery', async () => {
    const onClose = vi.fn();
    render(<ShareAnalyticsDrawer linkId={7} linkTitle="Piano Recital December" onClose={onClose} />);

    await waitFor(() => {
      expect(screen.getByTestId('share-analytics-drawer-7')).toHaveTextContent('Piano Recital December');
    });
    expect(screen.getByTestId('share-analytics-drawer-7')).toHaveTextContent('DSC02450.jpg');
    expect(getSingleShareAnalyticsMock).toHaveBeenCalledWith(
      7,
      expect.objectContaining({ range: '30d' }),
      expect.any(AbortSignal),
    );
  });
});
