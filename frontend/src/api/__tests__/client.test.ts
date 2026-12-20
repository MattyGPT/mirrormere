import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiClient, CSRF_HEADER, getCsrfToken, setCsrfToken } from '../client';
import { DEFAULT_PARAMETRIC_RECIPE } from '../types';

function mockJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('apiClient CSRF injection and canonical endpoints', () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    setCsrfToken(null);
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('caches csrf_token from GET /api/bootstrap and injects X-Mirrormere-CSRF on POST/PATCH/PUT/DELETE only', async () => {
    fetchMock.mockResolvedValueOnce(
      mockJsonResponse({
        app_name: 'Mirrormere',
        version: '0.1.0',
        csrf_token: 'csrf-secret-token-123',
        theme: { source: 'omarchy', tokens: {} },
        settings_version: 1,
        libraries: [],
        offline_mode: false,
      }),
    );

    const boot = await apiClient.getBootstrap();
    expect(boot.csrf_token).toBe('csrf-secret-token-123');
    expect(getCsrfToken()).toBe('csrf-secret-token-123');

    // GET request should NOT include CSRF header
    const bootInit = fetchMock.mock.calls[0]?.[1];
    const bootHeaders = new Headers(bootInit?.headers);
    expect(bootHeaders.get(CSRF_HEADER)).toBeNull();

    // PATCH /api/assets/42
    fetchMock.mockResolvedValueOnce(mockJsonResponse({ id: 42, rating: 5 }));
    await apiClient.patchAsset(42, { rating: 5, flag: 'pick' });
    const patchCall = fetchMock.mock.calls[1];
    expect(patchCall?.[0]).toBe('/api/assets/42');
    expect(patchCall?.[1]?.method).toBe('PATCH');
    expect(new Headers(patchCall?.[1]?.headers).get(CSRF_HEADER)).toBe('csrf-secret-token-123');

    // POST /api/libraries
    fetchMock.mockResolvedValueOnce(mockJsonResponse({ id: 1, name: 'Photos', root_path: '/photos' }));
    await apiClient.createLibrary({ name: 'Photos', root_path: '/photos' });
    const postCall = fetchMock.mock.calls[2];
    expect(postCall?.[0]).toBe('/api/libraries');
    expect(postCall?.[1]?.method).toBe('POST');
    expect(new Headers(postCall?.[1]?.headers).get(CSRF_HEADER)).toBe('csrf-secret-token-123');

    // PUT /api/settings/secrets/gemini-api-key
    fetchMock.mockResolvedValueOnce(mockJsonResponse({ configured: true, hint: 'AIza...99Q' }));
    await apiClient.setGeminiApiKey('AIzaSyTestSecretKey99Q');
    const putCall = fetchMock.mock.calls[3];
    expect(putCall?.[0]).toBe('/api/settings/secrets/gemini-api-key');
    expect(putCall?.[1]?.method).toBe('PUT');
    expect(new Headers(putCall?.[1]?.headers).get(CSRF_HEADER)).toBe('csrf-secret-token-123');

    // DELETE /api/libraries/1
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await apiClient.deleteLibrary(1);
    const delCall = fetchMock.mock.calls[4];
    expect(delCall?.[0]).toBe('/api/libraries/1');
    expect(delCall?.[1]?.method).toBe('DELETE');
    expect(new Headers(delCall?.[1]?.headers).get(CSRF_HEADER)).toBe('csrf-secret-token-123');
  });

  it('builds canonical query parameters for GET /api/assets', async () => {
    fetchMock.mockResolvedValueOnce(
      mockJsonResponse({ items: [], next_cursor: null, total_count: 0 }),
    );

    await apiClient.getAssets({
      cursor: 'abc',
      limit: 120,
      library_id: 2,
      media_type: 'photo',
      min_rating: 4,
      flag: 'pick',
      country: 'Japan',
      region: 'Tokyo',
      city: 'Shibuya',
      q: 'neon',
      year: 2024,
      month: 11,
    });

    const url = String(fetchMock.mock.calls[0]?.[0] ?? '');
    expect(url).toContain('/api/assets?');
    expect(url).toContain('cursor=abc');
    expect(url).toContain('limit=120');
    expect(url).toContain('library_id=2');
    expect(url).toContain('media_type=photo');
    expect(url).toContain('min_rating=4');
    expect(url).toContain('flag=pick');
    expect(url).toContain('country=Japan');
    expect(url).toContain('region=Tokyo');
    expect(url).toContain('city=Shibuya');
    expect(url).toContain('q=neon');
    expect(url).toContain('year=2024');
    expect(url).toContain('month=11');
  });

  it('auto-refreshes stale CSRF token via GET /api/bootstrap and retries once on CSRF 403', async () => {
    setCsrfToken('stale-token-old');

    fetchMock
      .mockResolvedValueOnce(
        mockJsonResponse({ detail: 'Invalid or missing CSRF token' }, 403),
      )
      .mockResolvedValueOnce(
        mockJsonResponse({
          app_name: 'Mirrormere',
          version: '0.1.0',
          csrf_token: 'fresh-token-after-restart',
          theme: { source: 'omarchy', tokens: {} },
          settings_version: 1,
          libraries: [],
          offline_mode: false,
        }),
      )
      .mockResolvedValueOnce(
        mockJsonResponse({
          id: 9,
          asset_id: 130508,
          version: 2,
          recipe: DEFAULT_PARAMETRIC_RECIPE,
          source: 'user',
          is_active: true,
          created_at: '2026-12-20T01:00:00Z',
        }),
      );

    const saved = await apiClient.saveAssetEdits(130508, {
      recipe: DEFAULT_PARAMETRIC_RECIPE,
    });

    expect(saved.version).toBe(2);
    expect(getCsrfToken()).toBe('fresh-token-after-restart');
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // 1st call used stale token
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/assets/130508/edits');
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe('PUT');
    expect(new Headers(fetchMock.mock.calls[0]?.[1]?.headers).get(CSRF_HEADER)).toBe(
      'stale-token-old',
    );

    // 2nd call fetched /api/bootstrap
    expect(fetchMock.mock.calls[1]?.[0]).toBe('/api/bootstrap');
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe('GET');

    // 3rd call retried original PUT with refreshed token
    expect(fetchMock.mock.calls[2]?.[0]).toBe('/api/assets/130508/edits');
    expect(fetchMock.mock.calls[2]?.[1]?.method).toBe('PUT');
    expect(new Headers(fetchMock.mock.calls[2]?.[1]?.headers).get(CSRF_HEADER)).toBe(
      'fresh-token-after-restart',
    );
  });

  it('deduplicates concurrent CSRF refreshes when multiple mutating requests fail with CSRF 403 at once', async () => {
    setCsrfToken('stale-token-concurrent');

    let resolveBootstrap!: (res: Response) => void;
    const bootstrapPromise = new Promise<Response>((resolve) => {
      resolveBootstrap = resolve;
    });

    fetchMock.mockImplementation((input, init) => {
      const url = String(input);
      if (url === '/api/bootstrap') {
        return bootstrapPromise;
      }
      const token = new Headers(init?.headers).get(CSRF_HEADER);
      if (token === 'stale-token-concurrent') {
        return Promise.resolve(
          mockJsonResponse({ detail: 'Invalid or missing CSRF token' }, 403),
        );
      }
      return Promise.resolve(mockJsonResponse({ id: url.endsWith('101') ? 101 : 102, rating: 5 }));
    });

    const p1 = apiClient.patchAsset(101, { rating: 5 });
    const p2 = apiClient.patchAsset(102, { rating: 5 });

    // Let both initial PATCH calls reject and join the single in-flight bootstrap fetch
    await Promise.resolve();
    await Promise.resolve();

    resolveBootstrap(
      mockJsonResponse({
        app_name: 'Mirrormere',
        version: '0.1.0',
        csrf_token: 'deduped-fresh-token',
        theme: { source: 'omarchy', tokens: {} },
        settings_version: 1,
        libraries: [],
        offline_mode: false,
      }),
    );

    const [r1, r2] = await Promise.all([p1, p2]);
    expect(r1.id).toBe(101);
    expect(r2.id).toBe(102);
    expect(getCsrfToken()).toBe('deduped-fresh-token');

    const bootstrapCalls = fetchMock.mock.calls.filter((c) => c[0] === '/api/bootstrap');
    expect(bootstrapCalls).toHaveLength(1);
  });

  it('throws ApiError without retrying a second time if the retry also fails with 403 CSRF', async () => {
    setCsrfToken('stale-token');

    fetchMock
      .mockResolvedValueOnce(
        mockJsonResponse({ detail: 'Invalid or missing CSRF token' }, 403),
      )
      .mockResolvedValueOnce(
        mockJsonResponse({
          app_name: 'Mirrormere',
          version: '0.1.0',
          csrf_token: 'still-rejected-token',
          theme: { source: 'omarchy', tokens: {} },
          settings_version: 1,
          libraries: [],
          offline_mode: false,
        }),
      )
      .mockResolvedValueOnce(
        mockJsonResponse({ detail: 'Invalid or missing CSRF token' }, 403),
      );

    await expect(
      apiClient.saveAssetEdits(130508, { recipe: DEFAULT_PARAMETRIC_RECIPE }),
    ).rejects.toMatchObject({
      name: 'ApiError',
      status: 403,
      message: 'Invalid or missing CSRF token',
    });

    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('does NOT refresh CSRF or retry on offline_mode 403 or other non-CSRF 403 errors', async () => {
    setCsrfToken('valid-token');

    fetchMock.mockResolvedValueOnce(
      mockJsonResponse(
        { detail: { code: 'offline_mode', message: 'Blocked while offline_mode is enabled' } },
        403,
      ),
    );

    await expect(apiClient.testGeminiApiKey()).rejects.toBeInstanceOf(ApiError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/settings/secrets/gemini-api-key/test');

    fetchMock.mockResolvedValueOnce(
      mockJsonResponse({ detail: 'Forbidden Origin header' }, 403),
    );

    await expect(apiClient.patchAsset(42, { rating: 4 })).rejects.toMatchObject({
      status: 403,
      message: 'Forbidden Origin header',
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
