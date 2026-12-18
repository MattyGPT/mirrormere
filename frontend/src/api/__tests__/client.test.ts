import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient, CSRF_HEADER, getCsrfToken, setCsrfToken } from '../client';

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
});
