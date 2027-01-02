import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import * as authApi from '../../api/auth';
import { sharingApi } from '../../api/sharing';
import { studioApi } from '../../api/studio';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { SettingsView } from '../SettingsView';

describe('SettingsView', () => {
  beforeEach(() => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 4,
      settings: {
        offline_mode: 'false',
        proxy_cache_max_gib: '30',
        xmp_export_default_mode: 'export_bundle',
        llama_base_url: 'http://127.0.0.1:1234',
        vlm_backfill_policy: 'prefer_loaded_vision',
        vlm_allow_model_swap: 'false',
        cloud_model_reasoning: 'gemini-4-neon',
        cloud_model_image: 'gemini-nano-banana-3',
        cloud_monthly_budget_usd: '10.0',
        face_cpu_threads: '8',
        performance_profile: 'auto',
        pause_on_battery: 'true',
        omarchy_theme_sync: 'true',
      },
      secrets: {
        gemini_api_key: {
          configured: true,
          hint: 'AIza...x9Q',
        },
      },
      hardware_profile: {
        cpu_cores: 24,
        ram_gib: 61.2,
        gpu_name: 'NVIDIA RTX 4070 Laptop',
        vram_mib: 8188,
        disk_free_gib: 2400,
      },
    });

    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/reference/geonames.db',
      place_count: 245120,
      has_landmarks: true,
    });

    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: false,
      models: [
        {
          id: 'rawnind-utnet2-bayer',
          name: 'RawNIND UtNet2 Bayer',
          category: 'denoise',
          filename: 'rawnind_utnet2_bayer.onnx',
          download_url: 'https://example.com/rawnind.onnx',
          sha256: '5111f19a',
          size_bytes: 32_505_856,
          license_name: 'CC-BY-4.0',
          commercial_ok: true,
          description: 'RAW AI denoise model.',
          manifest_spec: null,
          installed: false,
          installed_path: null,
          installed_size_bytes: null,
          installed_sha256: null,
          verified: null,
          manifest_path: null,
          is_custom: false,
        },
      ],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('masks Gemini API key using write-only hint and never reveals raw secret in DOM', async () => {
    const rawSecret = 'AIzaSySUPER_SECRET_RAW_KEY_DO_NOT_LEAK_77Z';
    const setKeySpy = vi.spyOn(apiClient, 'setGeminiApiKey').mockResolvedValue({
      configured: true,
      hint: 'AIza...77Z',
    });
    const deleteKeySpy = vi.spyOn(apiClient, 'deleteGeminiApiKey').mockResolvedValue({
      configured: false,
      hint: null,
    });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={2}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    // Wait for masked hint from GET /api/settings
    const statusBadge = await screen.findByTestId('gemini-key-status');
    expect(statusBadge).toHaveTextContent('Saved (AIza...x9Q)');

    // Input must be write-only password field, empty initially
    const keyInput = screen.getByLabelText('Gemini API Key') as HTMLInputElement;
    expect(keyInput.type).toBe('password');
    expect(keyInput.value).toBe('');

    // Submit a new key -> API called, draft immediately cleared, only masked hint shown
    fireEvent.change(keyInput, { target: { value: rawSecret } });
    fireEvent.submit(keyInput.closest('form')!);

    await waitFor(() => {
      expect(setKeySpy).toHaveBeenCalledWith(rawSecret);
    });

    await waitFor(() => {
      expect(screen.getByTestId('gemini-key-status')).toHaveTextContent('Saved (AIza...77Z)');
    });
    expect(keyInput.value).toBe('');
    expect(document.body.textContent).not.toContain(rawSecret);

    // Clear key
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    await waitFor(() => {
      expect(deleteKeySpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('gemini-key-status')).toHaveTextContent('Not set');
    });
  });

  it('probes local llama-server models and shows GeoNames landmarks and hardware profile across tabs', async () => {
    vi.spyOn(apiClient, 'probeLocalAi').mockResolvedValue({
      reachable: true,
      models: [
        { id: 'qwen/qwen4-35b-a3b', loaded: true, is_vision: true },
        { id: 'qwen/qwen3.5-4b', loaded: false, is_vision: true },
      ],
    });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={1}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-tab-local-ai');
    fireEvent.click(screen.getByRole('button', { name: /Test & Refresh Models/i }));

    expect(await screen.findByText('qwen/qwen4-35b-a3b')).toBeInTheDocument();
    expect(screen.getAllByText('Vision').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('Loaded')).toBeInTheDocument();

    // Switch to Faces & Location tab
    fireEvent.click(screen.getByRole('tab', { name: /Faces & Location/i }));
    expect(await screen.findByText(/Landmarks: Included/i)).toBeInTheDocument();
    expect(screen.getByText('245,120')).toBeInTheDocument();

    // Switch to Performance tab
    fireEvent.click(screen.getByRole('tab', { name: /Performance/i }));
    expect(await screen.findByText('NVIDIA RTX 4070 Laptop')).toBeInTheDocument();
    expect(screen.getByText('8188 MiB')).toBeInTheDocument();

    // Switch to Appearance tab
    fireEvent.click(screen.getByRole('tab', { name: /Appearance/i }));
    expect(await screen.findByText(/Sync with Omarchy Desktop Theme/i)).toBeInTheDocument();
  });

  it('applies Overnight Preset with active status badge while preserving auto-probed model list', async () => {
    const probeSpy = vi.spyOn(apiClient, 'probeLocalAi').mockResolvedValue({
      reachable: true,
      models: [
        { id: 'qwen/qwen3.5-4b', loaded: false, is_vision: true },
        { id: 'granite-4.2-8b', loaded: false, is_vision: false },
      ],
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 5,
      settings: updates,
    }));

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={0}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-tab-libraries');
    // Switch to Local AI tab -> triggers auto-probe reliably
    fireEvent.click(screen.getByRole('tab', { name: /Local AI/i }));
    await screen.findByTestId('settings-tab-local-ai');
    expect(await screen.findByTestId('local-ai-model-qwen/qwen3.5-4b')).toBeInTheDocument();
    expect(probeSpy).toHaveBeenCalledTimes(1);

    // Click Apply Overnight Preset
    const presetBtn = screen.getByTestId('overnight-preset-button');
    expect(presetBtn).toHaveTextContent('Apply Overnight Preset');
    fireEvent.click(presetBtn);

    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        vlm_backfill_policy: 'fast_overnight',
        vlm_backfill_model: 'qwen/qwen3.5-4b',
        vlm_allow_model_swap: 'true',
      });
    });

    expect(await screen.findByTestId('overnight-preset-active-badge')).toHaveTextContent('Active');
    expect(screen.getByTestId('overnight-preset-button')).toHaveTextContent(
      'Applied — Local AI tagging active',
    );
    expect(screen.getByTestId('local-ai-mode-status')).toHaveTextContent(
      /Overnight preset: qwen\/qwen3\.5-4b/i,
    );
  });

  it('supports full-route asPage layout, resolves string initialTab, and embeds ModelsManagerPanel in Local AI Models tab', async () => {
    vi.spyOn(apiClient, 'probeLocalAi').mockResolvedValue({
      reachable: false,
      models: [],
      error: 'Not running',
    });

    render(
      <ThemeProvider>
        <SettingsView
          asPage
          initialTab="local_ai"
          libraries={[]}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    const root = await screen.findByTestId('settings-view');
    expect(root).toHaveAttribute('data-layout', 'page');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Local AI Models tab is selected and embeds ModelsManagerPanel
    expect(screen.getByTestId('settings-tab-btn-local-ai')).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(await screen.findByTestId('models-manager-panel')).toBeInTheDocument();
    expect(await screen.findByText('RawNIND UtNet2 Bayer')).toBeInTheDocument();
    expect(screen.getByTestId('mcp-setup-card')).toBeInTheDocument();
  });

  it('displays accurate per-library write-permission badges and copy for Read-Only vs Sidecar Writes (.xmp)', async () => {
    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={0}
          libraries={[
            {
              id: 1,
              name: 'Archive RAWs',
              root_path: '/photos/archive',
              allow_in_place_xmp: false,
              is_inbox: false,
            },
            {
              id: 2,
              name: 'Active Shoot',
              root_path: '/photos/active',
              allow_in_place_xmp: true,
              is_inbox: false,
            },
          ]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-tab-libraries');

    expect(screen.getByTestId('library-permission-badge-1')).toHaveTextContent('Read-Only');
    expect(screen.getByTestId('library-permission-badge-2')).toHaveTextContent(
      'Sidecar Writes (.xmp) Enabled',
    );
    expect(
      screen.getByText(/Read-only browsing mode \(default\): this folder stays 100% untouched/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Opt-in folder writes enabled: Mirrormere may write \.xmp edit sidecars/i),
    ).toBeInTheDocument();
  });

  it('debounces rapid slider drags into a single PATCH /api/settings call while updating readout immediately', async () => {
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 5,
      settings: updates,
    }));

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={0}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-tab-libraries');
    const slider = screen.getByLabelText('Preview cache limit GiB') as HTMLInputElement;
    expect(slider.value).toBe('30');

    vi.useFakeTimers();

    fireEvent.change(slider, { target: { value: '45' } });
    fireEvent.change(slider, { target: { value: '60' } });
    fireEvent.change(slider, { target: { value: '85' } });

    // Immediate visual feedback without spamming PATCH
    expect(slider.value).toBe('85');
    expect(screen.getByText('85 GiB')).toBeInTheDocument();
    expect(patchSpy).not.toHaveBeenCalled();

    // Advance past 250ms debounce -> commits only final value once
    await act(async () => {
      vi.advanceTimersByTime(300);
    });

    expect(patchSpy).toHaveBeenCalledTimes(1);
    expect(patchSpy).toHaveBeenCalledWith({ proxy_cache_max_gib: '85' });
  });

  it('manages S3/R2 share destinations CRUD inside Remote & Edge Sync tab', async () => {
    vi.spyOn(authApi, 'getAuthStatus').mockResolvedValue({
      is_remote: false,
      read_only: false,
      setup_required: false,
      authenticated: true,
      mfa_pending: false,
      passkeys_available: false,
      user: null,
      auth_method: 'local',
      csrf_token: 'tok',
      public_origin: 'https://mirrormere.app',
    });
    vi.spyOn(sharingApi, 'listShareDestinations').mockResolvedValue({
      destinations: [
        {
          id: 7,
          name: 'Cloudflare R2 Family',
          provider: 's3_r2',
          config: {
            endpoint_url: 'https://r2.example.com',
            bucket: 'family-albums',
            public_base_url: 'https://albums.example.com',
          },
          created_at: '2026-12-18T08:00:00Z',
        },
      ],
    });
    vi.spyOn(sharingApi, 'getShareEdgeStatus').mockResolvedValue({
      public_origin: 'https://mirrormere.app',
      oci_configured: true,
      oci_host: 'ubuntu@100.68.150.123',
      oci_shares_dir: '/opt/mirrormere-edge/shares',
    });
    const createDestSpy = vi.spyOn(sharingApi, 'createShareDestination').mockResolvedValue({
      id: 8,
      name: 'Backblaze B2',
      provider: 's3_r2',
      config: {
        endpoint_url: 'https://s3.us-west-004.backblazeb2.com',
        bucket: 'photo-shares',
      },
      created_at: '2026-12-23T18:00:00Z',
    });
    const deleteDestSpy = vi
      .spyOn(sharingApi, 'deleteShareDestination')
      .mockResolvedValue({ deleted: true });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab="remote_edge_sync"
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    expect(await screen.findByTestId('settings-tab-remote-edge')).toBeInTheDocument();
    expect(await screen.findByTestId('settings-s3-dest-row-7')).toHaveTextContent(
      'Cloudflare R2 Family',
    );
    expect(screen.getByTestId('settings-edge-sync-status')).toHaveTextContent(
      'https://mirrormere.app',
    );

    // Add a new S3/R2 destination
    fireEvent.click(screen.getByTestId('settings-s3-add-toggle-btn'));
    fireEvent.change(screen.getByTestId('settings-s3-name-input'), {
      target: { value: 'Backblaze B2' },
    });
    fireEvent.change(screen.getByTestId('settings-s3-bucket-input'), {
      target: { value: 'photo-shares' },
    });
    fireEvent.change(screen.getByTestId('settings-s3-endpoint-input'), {
      target: { value: 'https://s3.us-west-004.backblazeb2.com' },
    });
    fireEvent.change(screen.getByTestId('settings-s3-access-key-input'), {
      target: { value: 'AKIAEXAMPLE' },
    });
    fireEvent.change(screen.getByTestId('settings-s3-secret-key-input'), {
      target: { value: 'SUPER_SECRET_R2_KEY' },
    });
    fireEvent.click(screen.getByTestId('settings-s3-save-btn'));

    await waitFor(() => {
      expect(createDestSpy).toHaveBeenCalledWith({
        name: 'Backblaze B2',
        provider: 's3_r2',
        config: expect.objectContaining({
          endpoint_url: 'https://s3.us-west-004.backblazeb2.com',
          bucket: 'photo-shares',
          access_key_id: 'AKIAEXAMPLE',
          secret_access_key: 'SUPER_SECRET_R2_KEY',
        }),
      });
    });

    expect(await screen.findByTestId('settings-s3-dest-row-8')).toHaveTextContent('Backblaze B2');
    expect(document.body.textContent).not.toContain('SUPER_SECRET_R2_KEY');

    // Delete destination
    fireEvent.click(screen.getByTestId('settings-s3-dest-delete-7'));
    await waitFor(() => {
      expect(deleteDestSpy).toHaveBeenCalledWith(7);
    });
    expect(screen.queryByTestId('settings-s3-dest-row-7')).not.toBeInTheDocument();
  });

  it('renders About Mirrormere tab with version, copyright, contact email, links, MIT license, and acknowledgements', async () => {
    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={0}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-tab-libraries');
    fireEvent.click(screen.getByRole('tab', { name: /About/i }));

    const aboutTab = await screen.findByTestId('settings-tab-about');
    expect(aboutTab).toHaveTextContent('About Mirrormere');
    expect(screen.getByTestId('about-version-badge')).toHaveTextContent('v5');
    expect(aboutTab).toHaveTextContent('© 2026–2027 Matt Garland');

    const emailLink = screen.getByTestId('about-email-link');
    expect(emailLink).toHaveAttribute('href', 'mailto:mgarland@gmail.com');
    expect(emailLink).toHaveTextContent('mgarland@gmail.com');

    expect(screen.getByTestId('about-github-link')).toHaveAttribute(
      'href',
      'https://github.com/MattyGPT/mirrormere',
    );
    expect(screen.getByTestId('about-product-link')).toHaveAttribute(
      'href',
      'https://mirrormere.app/about',
    );
    expect(screen.getByTestId('about-license-card')).toHaveTextContent('MIT License');
    expect(screen.getByTestId('about-license-link')).toHaveAttribute(
      'href',
      'https://github.com/MattyGPT/mirrormere/blob/main/LICENSE',
    );

    const acks = screen.getByTestId('about-acknowledgements');
    expect(acks).toHaveTextContent('LVLY');
    expect(acks).toHaveTextContent('Christian Reber');
    expect(acks).toHaveTextContent('Rawmakase');
    expect(acks).toHaveTextContent('RawNIND');
    expect(acks).toHaveTextContent('LightCraft');
    expect(acks).toHaveTextContent('Compositor');
    expect(acks).toHaveTextContent('Omarchy Linux');
  });
});
