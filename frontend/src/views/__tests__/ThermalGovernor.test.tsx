import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type { PipelineStatusResponse } from '../../api/types';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { PipelineDrawer } from '../PipelineDrawer';
import { SettingsView } from '../SettingsView';

function buildStatus(overrides: Partial<PipelineStatusResponse> = {}): PipelineStatusResponse {
  return {
    lanes: [
      {
        lane: 'ui_urgent',
        state: 'running',
        concurrency_limit: 2,
        circuit_state: 'closed',
        queued: 0,
        running: 0,
        succeeded: 5,
        failed: 0,
      },
      {
        lane: 'face_cpu',
        state: 'running',
        concurrency_limit: 2,
        circuit_state: 'closed',
        queued: 120,
        running: 2,
        succeeded: 400,
        failed: 0,
      },
      {
        lane: 'ocr_cpu',
        state: 'paused_user',
        concurrency_limit: 2,
        circuit_state: 'closed',
        queued: 10,
        running: 0,
        succeeded: 10,
        failed: 0,
      },
      {
        lane: 'vlm_local',
        state: 'running',
        concurrency_limit: 1,
        circuit_state: 'closed',
        queued: 500,
        running: 1,
        succeeded: 100,
        failed: 0,
      },
    ],
    counts: {
      queued: 630,
      running: 3,
      succeeded: 515,
      failed: 0,
      dead_letter: 0,
    },
    llama_status: {
      reachable: true,
      base_url: 'http://127.0.0.1:1234',
      loaded_models: ['qwen/qwen3.5-4b'],
      active_model: 'qwen/qwen3.5-4b',
    },
    offline_mode: false,
    system_health: {
      on_ac_power: true,
      battery_pct: 100,
      disk_free_gib: 320,
      ram_used_pct: 42,
      warnings: [],
    },
    ...overrides,
  };
}

describe('Thermal Governor UI (PipelineDrawer & SettingsView)', () => {
  beforeEach(() => {
    vi.spyOn(apiClient, 'getDeadLetterJobs').mockResolvedValue({ items: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('PipelineDrawer renders compact emerald thermal readout in normal state and omits null sensors', () => {
    const status = buildStatus({
      thermal_status: {
        guard_enabled: true,
        state: 'normal',
        cpu_temp_c: 67.2,
        gpu_temp_c: null,
        nvme_temp_c: 44.1,
        max_compute_temp_c: 67.2,
        max_cpu_gpu_c: 78,
        resume_cpu_gpu_c: 70,
        max_nvme_c: 58,
        resume_nvme_c: 52,
        vlm_cooldown_seconds: 3.0,
        effective_vlm_cooldown_seconds: 3.0,
        paused_lanes: [],
        reason: null,
        captured_at: '2026-12-23T12:00:00Z',
      },
    });

    render(
      <PipelineDrawer
        open
        status={status}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    const readout = screen.getByTestId('pipeline-thermal-readout');
    expect(readout).toHaveTextContent('CPU/GPU 67°C · SSD 44°C');
    expect(readout.className).toContain('text-emerald-400');
    expect(screen.queryByTestId('pipeline-thermal-banner')).not.toBeInTheDocument();
    expect(screen.queryByTestId('pipeline-thermal-warm-indicator')).not.toBeInTheDocument();
  });

  it('PipelineDrawer renders amber Warm indicator when proactively pacing Local AI', () => {
    const status = buildStatus({
      thermal_status: {
        guard_enabled: true,
        state: 'warm',
        cpu_temp_c: 73.0,
        gpu_temp_c: 70.0,
        nvme_temp_c: null,
        max_compute_temp_c: 73.0,
        max_cpu_gpu_c: 78,
        resume_cpu_gpu_c: 70,
        max_nvme_c: 58,
        resume_nvme_c: 52,
        vlm_cooldown_seconds: 3.0,
        effective_vlm_cooldown_seconds: 6.0,
        paused_lanes: [],
        reason: 'Warm — pacing Local AI & holding CPU boost',
        captured_at: '2026-12-23T12:00:00Z',
      },
    });

    render(
      <PipelineDrawer
        open
        status={status}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    const readout = screen.getByTestId('pipeline-thermal-readout');
    expect(readout).toHaveTextContent('CPU/GPU 73°C');
    expect(readout).not.toHaveTextContent('SSD');
    expect(readout.className).toContain('text-amber-400');
    expect(screen.getByTestId('pipeline-thermal-warm-indicator')).toHaveTextContent(
      'Warm — pacing Local AI',
    );
  });

  it('PipelineDrawer renders Cooling Down banner and Cooling Down pill only on thermal-paused lanes', () => {
    const status = buildStatus({
      lanes: [
        {
          lane: 'ui_urgent',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          succeeded: 5,
          failed: 0,
        },
        {
          lane: 'face_cpu',
          state: 'paused_user',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 120,
          running: 0,
          succeeded: 400,
          failed: 0,
        },
        {
          lane: 'ocr_cpu',
          state: 'paused_user',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 10,
          running: 0,
          succeeded: 10,
          failed: 0,
        },
        {
          lane: 'vlm_local',
          state: 'paused_user',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 500,
          running: 0,
          succeeded: 100,
          failed: 0,
        },
      ],
      thermal_status: {
        guard_enabled: true,
        state: 'throttled',
        cpu_temp_c: 65.0,
        gpu_temp_c: 60.0,
        nvme_temp_c: 59.0,
        max_compute_temp_c: 65.0,
        max_cpu_gpu_c: 78,
        resume_cpu_gpu_c: 70,
        max_nvme_c: 58,
        resume_nvme_c: 52,
        vlm_cooldown_seconds: 3.0,
        effective_vlm_cooldown_seconds: 3.0,
        paused_lanes: ['face_cpu', 'vlm_local'],
        reason: 'Cooling down — SSD 59°C (resumes at 52°C)',
        captured_at: '2026-12-23T12:00:00Z',
      },
    });

    render(
      <PipelineDrawer
        open
        status={status}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    const banner = screen.getByTestId('pipeline-thermal-banner');
    expect(banner).toHaveTextContent('Thermal Guard: Cooling down (SSD 59°C → resumes at 52°C)');
    expect(screen.getByTestId('pipeline-thermal-readout').className).toContain('text-rose-400');

    // Thermal-paused lanes show Cooling Down pill
    expect(screen.getByTestId('pipeline-lane-vlm_local-cooling-badge')).toHaveTextContent(
      'Cooling Down',
    );
    expect(screen.getByTestId('pipeline-lane-face_cpu-cooling-badge')).toHaveTextContent(
      'Cooling Down',
    );

    // Manually paused ocr_cpu still displays standard Paused badge, not Cooling Down
    const ocrCard = screen.getByTestId('pipeline-lane-ocr_cpu');
    expect(within(ocrCard).queryByText('Cooling Down')).not.toBeInTheDocument();
    expect(within(ocrCard).getByText('Paused')).toBeInTheDocument();
  });

  it('SettingsView Performance tab renders and persists Thermal Protection & SSD Safety controls', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 7,
      settings: {
        performance_profile: 'auto',
        pause_on_battery: 'true',
        thermal_guard_enabled: 'true',
        thermal_max_cpu_gpu_c: '78',
        thermal_max_nvme_c: '58',
        vlm_cooldown_seconds: '3.0',
      },
      secrets: {
        gemini_api_key: { configured: false, hint: null },
      },
      hardware_profile: {
        cpu_cores: 24,
        ram_gib: 64.0,
        gpu_name: 'NVIDIA GeForce RTX 4070 Laptop GPU',
        vram_mib: 8188,
        disk_free_gib: 1800,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/geonames.db',
      place_count: 1000,
      has_landmarks: true,
    });
    const patchSpy = vi.spyOn(apiClient, 'patchSettings').mockImplementation(async (updates) => ({
      settings_version: 8,
      settings: updates,
    }));

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={4}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    const thermalSection = await screen.findByTestId('settings-thermal-section');
    expect(thermalSection).toHaveTextContent('Thermal Protection & SSD Safety');
    expect(thermalSection).toHaveTextContent('auto-resumes once cooled to 70°C');
    expect(thermalSection).toHaveTextContent('auto-resuming at 52°C');
    expect(screen.getByTestId('thermal-max-cpu-gpu-value')).toHaveTextContent('78°C');
    expect(screen.getByTestId('thermal-max-nvme-value')).toHaveTextContent('58°C');
    expect(screen.getByTestId('vlm-cooldown-seconds-value')).toHaveTextContent('3.0s');

    // Change CPU/GPU ceiling
    fireEvent.change(screen.getByTestId('thermal-max-cpu-gpu-input'), { target: { value: '82' } });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ thermal_max_cpu_gpu_c: '82' });
    });

    // Change NVMe SSD ceiling
    fireEvent.change(screen.getByTestId('thermal-max-nvme-input'), { target: { value: '55' } });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ thermal_max_nvme_c: '55' });
    });

    // Change Local AI cool-down pause
    fireEvent.change(screen.getByTestId('vlm-cooldown-seconds-input'), {
      target: { value: '5.5' },
    });
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ vlm_cooldown_seconds: '5.5' });
    });

    // Toggle Automatic Thermal Guard off
    fireEvent.click(screen.getByTestId('thermal-guard-toggle'));
    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({ thermal_guard_enabled: 'false' });
    });
  });
});
