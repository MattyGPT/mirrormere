import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { XmpExportModal } from '../../components/XmpExportModal';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { SettingsView } from '../SettingsView';

function mockBaseSettings(overrides: Record<string, string> = {}) {
  vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
    settings_version: 6,
    settings: {
      offline_mode: 'false',
      proxy_cache_max_gib: '30',
      xmp_export_default_mode: 'export_bundle',
      llama_base_url: 'http://127.0.0.1:1234',
      vlm_backfill_policy: 'prefer_loaded_vision',
      vlm_backfill_model: '',
      vlm_allow_model_swap: 'false',
      cloud_model_reasoning: 'gemini-4-neon',
      cloud_model_image: 'gemini-nano-banana-3',
      cloud_monthly_budget_usd: '10.0',
      face_cpu_threads: '8',
      performance_profile: 'auto',
      pause_on_battery: 'true',
      omarchy_theme_sync: 'true',
      ...overrides,
    },
    secrets: {
      gemini_api_key: { configured: false, hint: null },
    },
    hardware_profile: {
      cpu_cores: 16,
      ram_gib: 32,
      gpu_name: 'RTX 4070',
      vram_mib: 8188,
      disk_free_gib: 500,
    },
  });

  vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
    installed: true,
    path: '/var/lib/mirrormere/reference/geonames.db',
    place_count: 100000,
    has_landmarks: true,
  });

  vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
    month_utc: '2026-12',
    monthly_spent_usd: 0,
    monthly_budget_usd: 10,
    total_calls: 0,
    blocked_calls: 0,
    entries: [],
  });
}

describe('Visual Folder Picker & Local AI Model Selection', () => {
  beforeEach(() => {
    mockBaseSettings();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('Settings Libraries Browse button calls POST /api/fs/pick-directory, sets path, and auto-fills Name from suggested_name', async () => {
    const pickSpy = vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'selected',
      path: '/mnt/archive/FamilyPhotos',
      suggested_name: 'FamilyPhotos',
      backend: 'xdg-desktop-portal',
      message: null,
    });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={0}
          libraries={[
            {
              id: 1,
              name: 'Existing',
              root_path: '/srv/photos/existing',
              allow_in_place_xmp: false,
              asset_count: 120,
            },
          ]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-tab-libraries');
    expect(
      screen.getByText('Allow saving .xmp edit sidecars next to originals'),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('library-browse-button'));

    await waitFor(() => {
      expect(pickSpy).toHaveBeenCalledWith({
        title: 'Choose Photo Library Folder',
        initial_path: undefined,
      });
    });

    const pathInput = screen.getByLabelText('Library folder path') as HTMLInputElement;
    const nameInput = screen.getByLabelText('Library name') as HTMLInputElement;

    await waitFor(() => {
      expect(pathInput.value).toBe('/mnt/archive/FamilyPhotos');
      expect(nameInput.value).toBe('FamilyPhotos');
    });
  });

  it('falls back to FolderPickerModal when native picker is unavailable, browses into a subfolder, and selects it', async () => {
    vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'unavailable',
      path: null,
      suggested_name: null,
      backend: null,
      message: 'No native desktop portal available',
    });

    const browseSpy = vi
      .spyOn(apiClient, 'browseDirectory')
      .mockImplementation(async (targetPath, showHidden) => {
        if (targetPath === '/srv/media/Vacation2026') {
          return {
            current_path: '/srv/media/Vacation2026',
            parent_path: '/srv/media',
            home_path: '/srv/media',
            quick_links: [
              { label: 'Home', path: '/srv/media' },
              { label: 'Photos', path: '/srv/media/Photos' },
            ],
            entries: showHidden
              ? [
                  {
                    name: '.cache',
                    path: '/srv/media/Vacation2026/.cache',
                    is_dir: true,
                    readable: true,
                    has_children: false,
                  },
                ]
              : [],
            native_picker_available: false,
          };
        }

        return {
          current_path: '/srv/media',
          parent_path: '/srv',
          home_path: '/srv/media',
          quick_links: [
            { label: 'Home', path: '/srv/media' },
            { label: 'Photos', path: '/srv/media/Photos' },
          ],
          entries: [
            {
              name: 'Vacation2026',
              path: '/srv/media/Vacation2026',
              is_dir: true,
              readable: true,
              has_children: true,
            },
            {
              name: 'RawArchive',
              path: '/srv/media/RawArchive',
              is_dir: true,
              readable: true,
              has_children: false,
            },
          ],
          native_picker_available: false,
        };
      });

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
    fireEvent.click(screen.getByTestId('library-browse-button'));

    // FolderPickerModal opens automatically and calls GET /api/fs/browse
    const modal = await screen.findByTestId('folder-picker-modal');
    expect(modal).toBeInTheDocument();

    const vacationRow = await screen.findByText('Vacation2026');
    expect(browseSpy).toHaveBeenCalledWith(undefined, false);

    // Double-click subfolder to navigate inside it
    fireEvent.doubleClick(vacationRow);

    await waitFor(() => {
      expect(browseSpy).toHaveBeenCalledWith('/srv/media/Vacation2026', false);
      expect(screen.getByTestId('folder-picker-selected-path')).toHaveTextContent(
        '/srv/media/Vacation2026',
      );
    });

    // Click Select Folder
    fireEvent.click(screen.getByTestId('folder-picker-select-btn'));

    await waitFor(() => {
      expect(screen.queryByTestId('folder-picker-modal')).not.toBeInTheDocument();
    });

    const pathInput = screen.getByLabelText('Library folder path') as HTMLInputElement;
    const nameInput = screen.getByLabelText('Library name') as HTMLInputElement;
    expect(pathInput.value).toBe('/srv/media/Vacation2026');
    expect(nameInput.value).toBe('Vacation2026');
  });

  it('XmpExportModal Browse button selects an export output directory via native picker', async () => {
    const pickSpy = vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'selected',
      path: '/tmp/xmp-exports/darktable-out',
      suggested_name: 'darktable-out',
      backend: 'zenity',
      message: null,
    });

    render(
      <XmpExportModal open assetIds={[101, 102]} allowInPlaceXmp={false} onClose={vi.fn()} />,
    );

    fireEvent.click(screen.getByTestId('xmp-browse-button'));

    await waitFor(() => {
      expect(pickSpy).toHaveBeenCalledWith({
        title: 'Choose XMP Export Directory',
        initial_path: undefined,
      });
    });

    const outputInput = screen.getByLabelText('XMP output directory') as HTMLInputElement;
    await waitFor(() => {
      expect(outputInput.value).toBe('/tmp/xmp-exports/darktable-out');
    });
  });

  it('Local AI tab auto-probes models, shows Text Only badge on non-vision models, and pins clicked Vision model via PATCH /api/settings', async () => {
    const probeSpy = vi.spyOn(apiClient, 'probeLocalAi').mockResolvedValue({
      reachable: true,
      models: [
        { id: 'qwen/qwen4-35b-a3b', loaded: true, is_vision: true },
        { id: 'qwen/qwen3.5-4b', loaded: false, is_vision: true },
        { id: 'granite-4.2-8b', loaded: false, is_vision: false },
      ],
    });

    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 7,
      settings: updates,
    }));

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

    // Auto-probe runs on tab open
    expect(await screen.findByText('qwen/qwen4-35b-a3b')).toBeInTheDocument();
    expect(probeSpy).toHaveBeenCalledTimes(1);

    // Auto mode banner shown initially
    expect(screen.getByTestId('local-ai-mode-status')).toHaveTextContent(
      /Auto mode: automatically uses whichever Vision model is currently loaded/i,
    );

    // Non-vision model shows muted Text Only badge and is non-selectable
    const textOnlyRow = screen.getByTestId('local-ai-model-granite-4.2-8b');
    expect(textOnlyRow).toHaveTextContent('Text Only');
    expect(textOnlyRow).toHaveAttribute('aria-disabled', 'true');

    // Click Vision model row to pin it
    fireEvent.click(screen.getByTestId('local-ai-model-qwen/qwen4-35b-a3b'));

    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        vlm_backfill_model: 'qwen/qwen4-35b-a3b',
        vlm_backfill_policy: 'pinned',
      });
    });

    // Pinned banner + Selected + Loaded badges appear
    expect(screen.getByTestId('local-ai-mode-status')).toHaveTextContent(
      /Pinned model: qwen\/qwen4-35b-a3b/i,
    );
    const pinnedRow = screen.getByTestId('local-ai-model-qwen/qwen4-35b-a3b');
    expect(pinnedRow).toHaveTextContent('Selected');
    expect(pinnedRow).toHaveTextContent('Loaded');

    // Click "Use Auto" button to reset to Auto mode
    fireEvent.click(screen.getByRole('button', { name: 'Use Auto' }));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        vlm_backfill_policy: 'prefer_loaded_vision',
        vlm_backfill_model: '',
      });
    });
  });

  it('FolderPickerModal supports keyboard navigation (ArrowDown, Enter, Backspace, Escape) and Show hidden toggle', async () => {
    const browseSpy = vi
      .spyOn(apiClient, 'browseDirectory')
      .mockImplementation(async (targetPath, showHidden) => {
        if (targetPath === '/srv/photos/Trips') {
          return {
            current_path: '/srv/photos/Trips',
            parent_path: '/srv/photos',
            home_path: '/srv/photos',
            quick_links: [{ label: 'Photos', path: '/srv/photos' }],
            entries: [],
            native_picker_available: true,
          };
        }
        return {
          current_path: '/srv/photos',
          parent_path: '/srv',
          home_path: '/srv/photos',
          quick_links: [{ label: 'Photos', path: '/srv/photos' }],
          entries: [
            {
              name: 'Trips',
              path: '/srv/photos/Trips',
              is_dir: true,
              readable: true,
              has_children: true,
            },
            ...(showHidden
              ? [
                  {
                    name: '.hidden_dir',
                    path: '/srv/photos/.hidden_dir',
                    is_dir: true,
                    readable: true,
                    has_children: false,
                  },
                ]
              : []),
          ],
          native_picker_available: true,
        };
      });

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
    fireEvent.click(screen.getByTestId('library-inapp-browser-button'));

    await screen.findByText('Trips');
    expect(screen.getByTestId('folder-picker-native-btn')).toBeInTheDocument();

    // Toggle Show hidden
    fireEvent.click(screen.getByRole('switch', { name: 'Show hidden folders' }));
    expect(await screen.findByText('.hidden_dir')).toBeInTheDocument();
    expect(browseSpy).toHaveBeenCalledWith('/srv/photos', true);

    // ArrowDown highlights first entry ('Trips'), Enter navigates into it
    fireEvent.keyDown(window, { key: 'ArrowDown' });
    expect(screen.getByTestId('folder-picker-selected-path')).toHaveTextContent(
      '/srv/photos/Trips',
    );
    fireEvent.keyDown(window, { key: 'Enter' });

    await waitFor(() => {
      expect(browseSpy).toHaveBeenCalledWith('/srv/photos/Trips', true);
    });

    // Backspace goes back up to parent
    fireEvent.keyDown(window, { key: 'Backspace' });
    await waitFor(() => {
      expect(screen.getByTestId('folder-picker-selected-path')).toHaveTextContent('/srv/photos');
    });

    // Escape closes modal without closing SettingsView
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => {
      expect(screen.queryByTestId('folder-picker-modal')).not.toBeInTheDocument();
    });
    expect(screen.getByTestId('settings-view')).toBeInTheDocument();
  });

  it('creates a new folder inline via New Folder button and selects it immediately', async () => {
    vi.spyOn(apiClient, 'pickDirectory').mockResolvedValue({
      status: 'unavailable',
      path: null,
      suggested_name: null,
      backend: null,
      message: 'No GUI desktop session detected',
    });

    const createSpy = vi.spyOn(apiClient, 'createDirectory').mockResolvedValue({
      path: '/srv/photos/RAW Imports',
      name: 'RAW Imports',
      parent_path: '/srv/photos',
    });

    let created = false;
    vi.spyOn(apiClient, 'browseDirectory').mockImplementation(async () => ({
      current_path: '/srv/photos',
      parent_path: '/srv',
      home_path: '/srv',
      quick_links: [{ label: 'Photos', path: '/srv/photos' }],
      entries: created
        ? [
            {
              name: 'RAW Imports',
              path: '/srv/photos/RAW Imports',
              is_dir: true,
              readable: true,
              has_children: false,
            },
          ]
        : [],
      native_picker_available: false,
    }));

    createSpy.mockImplementation(async () => {
      created = true;
      return {
        path: '/srv/photos/RAW Imports',
        name: 'RAW Imports',
        parent_path: '/srv/photos',
      };
    });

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

    fireEvent.click(screen.getByTestId('library-browse-button'));
    expect(await screen.findByTestId('folder-picker-modal')).toBeInTheDocument();

    const newFolderBtn = screen.getByTestId('folder-picker-new-folder-btn');
    await waitFor(() => expect(newFolderBtn).toBeEnabled());
    fireEvent.click(newFolderBtn);
    const input = await screen.findByTestId('folder-picker-new-folder-input');
    fireEvent.change(input, { target: { value: 'RAW Imports' } });
    fireEvent.click(screen.getByTestId('folder-picker-new-folder-submit'));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith('/srv/photos', 'RAW Imports');
    });
    expect(await screen.findByText('RAW Imports')).toBeInTheDocument();
    expect(screen.getByTestId('folder-picker-selected-path')).toHaveTextContent(
      '/srv/photos/RAW Imports',
    );
  });
});
