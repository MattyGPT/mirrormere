import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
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
  });

  afterEach(() => {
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
    expect(statusBadge).toHaveTextContent('Configured (AIza...x9Q)');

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
      expect(screen.getByTestId('gemini-key-status')).toHaveTextContent('Configured (AIza...77Z)');
    });
    expect(keyInput.value).toBe('');
    expect(document.body.textContent).not.toContain(rawSecret);

    // Clear key
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
    await waitFor(() => {
      expect(deleteKeySpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('gemini-key-status')).toHaveTextContent('Not configured');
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
    expect(await screen.findByText(/--enrich-landmarks: ENABLED/i)).toBeInTheDocument();
    expect(screen.getByText('245,120')).toBeInTheDocument();

    // Switch to Performance tab
    fireEvent.click(screen.getByRole('tab', { name: /Performance/i }));
    expect(await screen.findByText('NVIDIA RTX 4070 Laptop')).toBeInTheDocument();
    expect(screen.getByText('8188 MiB')).toBeInTheDocument();

    // Switch to Appearance tab
    fireEvent.click(screen.getByRole('tab', { name: /Appearance/i }));
    expect(await screen.findByText(/Live Omarchy colors\.toml Theme Sync/i)).toBeInTheDocument();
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
      'Applied — Local VLM tagging active',
    );
    expect(screen.getByTestId('local-ai-mode-status')).toHaveTextContent(
      /Overnight preset: qwen\/qwen3\.5-4b/i,
    );
  });
});
