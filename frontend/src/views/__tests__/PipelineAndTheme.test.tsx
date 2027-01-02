import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../App';
import { apiClient } from '../../api/client';
import { MirrormereEventBus } from '../../api/events';
import type { PipelineStatusResponse } from '../../api/types';
import { FlashNumber } from '../../components/FlashNumber';
import {
  computeContrastingForeground,
  contrastRatio,
  LIGHT_FALLBACK,
  ThemeProvider,
  TOKYO_NIGHT_FALLBACK,
  useTheme,
} from '../../theme/ThemeProvider';
import { PipelineDrawer } from '../PipelineDrawer';

const SAMPLE_PIPELINE: PipelineStatusResponse = {
  lanes: [
    {
      lane: 'ui_urgent',
      state: 'running',
      concurrency_limit: 2,
      circuit_state: 'closed',
      queued: 0,
      running: 1,
      failed: 0,
    },
    {
      lane: 'ingest_fast',
      state: 'running',
      concurrency_limit: 5,
      circuit_state: 'closed',
      queued: 12,
      running: 2,
      failed: 0,
    },
    {
      lane: 'thumbs',
      state: 'running',
      concurrency_limit: 4,
      circuit_state: 'closed',
      queued: 40,
      running: 4,
      failed: 0,
    },
    {
      lane: 'face_cpu',
      state: 'paused_user',
      concurrency_limit: 2,
      circuit_state: 'closed',
      queued: 100,
      running: 0,
      failed: 0,
    },
    {
      lane: 'vlm_local',
      state: 'paused_circuit_breaker',
      concurrency_limit: 1,
      circuit_state: 'open',
      queued: 500,
      running: 0,
      failed: 1,
    },
    {
      lane: 'cloud_optin',
      state: 'paused_offline',
      concurrency_limit: 2,
      circuit_state: 'closed',
      queued: 0,
      running: 0,
      failed: 0,
    },
  ],
  counts: {
    queued: 652,
    running: 7,
    succeeded: 4210,
    failed: 1,
    dead_letter: 0,
  },
  llama_status: {
    reachable: true,
    base_url: 'http://127.0.0.1:1234',
    loaded_models: ['qwen/qwen4-35b-a3b'],
    active_model: 'qwen/qwen4-35b-a3b',
  },
  offline_mode: true,
};

function ThemeProbe() {
  const { setServerTheme } = useTheme();
  return (
    <button
      type="button"
      onClick={() =>
        setServerTheme({
          source: 'omarchy_live',
          tokens: {
            bg: '#10121a',
            bg_elevated: '#181c28',
            fg: '#e6ecff',
            fg_muted: '#8892b0',
            accent: '#bb9af7',
            border: '#2e3448',
            danger: '#f7768e',
            warning: '#e0af68',
            success: '#9ece6a',
            radius_px: 8,
          },
        })
      }
    >
      Apply Live Theme
    </button>
  );
}

describe('PipelineDrawer & ThemeProvider', () => {
  it('renders all 6 lanes, circuit-breaker badge, llama-server status, and lane/global controls', async () => {
    const onPauseLane = vi.fn().mockResolvedValue(undefined);
    const onResumeLane = vi.fn().mockResolvedValue(undefined);
    const onPauseAll = vi.fn().mockResolvedValue(undefined);
    const onResumeAll = vi.fn().mockResolvedValue(undefined);

    render(
      <PipelineDrawer
        open
        status={SAMPLE_PIPELINE}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={onPauseLane}
        onResumeLane={onResumeLane}
        onPauseAll={onPauseAll}
        onResumeAll={onResumeAll}
      />,
    );

    for (const lane of [
      'ui_urgent',
      'ingest_fast',
      'thumbs',
      'face_cpu',
      'vlm_local',
      'cloud_optin',
    ]) {
      expect(screen.getByTestId(`pipeline-lane-${lane}`)).toBeInTheDocument();
    }

    expect(screen.getByText('qwen/qwen4-35b-a3b')).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(screen.getByText('Waiting for Local AI')).toBeInTheDocument();

    // Verify backend paused_* enum states show plain-English Paused badges and toggle Pause -> Resume
    const faceCard = screen.getByTestId('pipeline-lane-face_cpu');
    expect(within(faceCard).getByText('Paused')).toBeInTheDocument();
    const resumeFaceBtn = within(faceCard).getByRole('button', { name: 'Resume' });
    fireEvent.click(resumeFaceBtn);
    await waitFor(() => {
      expect(onResumeLane).toHaveBeenCalledWith('face_cpu');
    });

    const cloudCard = screen.getByTestId('pipeline-lane-cloud_optin');
    expect(within(cloudCard).getByText('Paused (Offline)')).toBeInTheDocument();
    expect(within(cloudCard).getByRole('button', { name: 'Resume' })).toBeInTheDocument();

    const vlmCard = screen.getByTestId('pipeline-lane-vlm_local');
    expect(within(vlmCard).getByText('Waiting for Local AI')).toBeInTheDocument();

    const pauseAllBtn = screen.getByRole('button', { name: 'Pause All' });
    fireEvent.click(pauseAllBtn);
    await waitFor(() => {
      expect(onPauseAll).toHaveBeenCalledTimes(1);
      expect(pauseAllBtn).not.toBeDisabled();
    });
  });

  it('applies Tokyo Night fallback CSS custom properties and updates live on Omarchy theme events', () => {
    render(
      <ThemeProvider>
        <ThemeProbe />
      </ThemeProvider>,
    );

    expect(document.documentElement.style.getPropertyValue('--mm-bg')).toBe('#1a1b26');
    expect(document.documentElement.style.getPropertyValue('--mm-accent')).toBe('#7aa2f7');

    fireEvent.click(screen.getByRole('button', { name: 'Apply Live Theme' }));

    expect(document.documentElement.style.getPropertyValue('--mm-bg')).toBe('#10121a');
    expect(document.documentElement.style.getPropertyValue('--mm-accent')).toBe('#bb9af7');
    expect(document.documentElement.style.getPropertyValue('--mm-radius')).toBe('8px');
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('renders Live indicator, all 9 lanes including audio_cpu, locale-formatted counts, and refreshes dead-letter list on count change', async () => {
    const deadLetterSpy = vi
      .spyOn(apiClient, 'getDeadLetterJobs')
      .mockResolvedValueOnce({
        items: [
          {
            id: 501,
            lane: 'audio_cpu',
            job_type: 'video_transcribe',
            asset_id: 42,
            attempts: 5,
            error_code: 'TIMEOUT',
            last_error: 'Audio transcription timed out',
            updated_at: '2026-04-01T12:00:00Z',
          },
        ],
      })
      .mockResolvedValueOnce({
        items: [
          {
            id: 501,
            lane: 'audio_cpu',
            job_type: 'video_transcribe',
            asset_id: 42,
            attempts: 5,
            error_code: 'TIMEOUT',
            last_error: 'Audio transcription timed out',
            updated_at: '2026-04-01T12:00:00Z',
          },
          {
            id: 502,
            lane: 'ingest_fast',
            job_type: 'ingest',
            asset_id: 43,
            attempts: 5,
            error_code: 'DECODE_ERROR',
            last_error: 'Corrupt EXIF header',
            updated_at: '2026-04-01T12:01:00Z',
          },
        ],
      });

    const nineLaneStatus: PipelineStatusResponse = {
      ...SAMPLE_PIPELINE,
      lanes: [
        ...SAMPLE_PIPELINE.lanes.map((l) =>
          l.lane === 'ingest_fast' ? { ...l, queued: 91449, failed: 1234 } : l,
        ),
        {
          lane: 'visual_embed_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 12,
          running: 1,
          failed: 0,
        },
        {
          lane: 'ocr_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 3,
          running: 0,
          failed: 0,
        },
        {
          lane: 'audio_cpu',
          state: 'running',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 1024,
          running: 1,
          failed: 0,
        },
      ],
      counts: {
        queued: 93125,
        running: 9,
        succeeded: 156218,
        failed: 1234,
        dead_letter: 1,
      },
    };

    const { rerender } = render(
      <PipelineDrawer
        open
        status={nineLaneStatus}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    expect(screen.getByTestId('pipeline-live-indicator')).toHaveTextContent('Live');

    for (const lane of [
      'ui_urgent',
      'ingest_fast',
      'thumbs',
      'face_cpu',
      'visual_embed_cpu',
      'ocr_cpu',
      'audio_cpu',
      'vlm_local',
      'cloud_optin',
    ]) {
      expect(screen.getByTestId(`pipeline-lane-${lane}`)).toBeInTheDocument();
    }

    const ingestCard = screen.getByTestId('pipeline-lane-ingest_fast');
    expect(within(ingestCard).getByText('91,449')).toBeInTheDocument();
    expect(within(ingestCard).getByText('1,234')).toBeInTheDocument();

    const audioCard = screen.getByTestId('pipeline-lane-audio_cpu');
    expect(within(audioCard).getByText('Video Speech Transcription')).toBeInTheDocument();
    expect(within(audioCard).getByText('1,024')).toBeInTheDocument();

    expect(await screen.findByTestId('dead-letter-job-501')).toBeInTheDocument();
    expect(deadLetterSpy).toHaveBeenCalledTimes(1);

    rerender(
      <PipelineDrawer
        open
        status={{
          ...nineLaneStatus,
          counts: { ...nineLaneStatus.counts, dead_letter: 2 },
        }}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    expect(await screen.findByTestId('dead-letter-job-502')).toBeInTheDocument();
    expect(deadLetterSpy).toHaveBeenCalledTimes(2);
  });

  it('updates PipelineDrawer and top-bar counter live on SSE pipeline_progress without clicking Refresh', async () => {
    const listeners = new Map<string, Array<(ev: MessageEvent<string>) => void>>();

    class MockEventSource {
      onerror: (() => void) | null = null;
      constructor(_url: string) {}
      addEventListener(type: string, cb: (ev: MessageEvent<string>) => void): void {
        const list = listeners.get(type) ?? [];
        list.push(cb);
        listeners.set(type, list);
      }
      close(): void {}
    }

    vi.stubGlobal('EventSource', MockEventSource);

    const initialStatus: PipelineStatusResponse = {
      ...SAMPLE_PIPELINE,
      lanes: [
        ...SAMPLE_PIPELINE.lanes.map((l) =>
          l.lane === 'ingest_fast' ? { ...l, queued: 91449, running: 4 } : l,
        ),
        {
          lane: 'visual_embed_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        },
        {
          lane: 'ocr_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        },
        {
          lane: 'audio_cpu',
          state: 'running',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 7,
          running: 1,
          failed: 0,
        },
      ],
      counts: {
        queued: 91456,
        running: 5,
        succeeded: 150000,
        failed: 0,
        dead_letter: 0,
      },
      offline_mode: false,
    };

    vi.spyOn(apiClient, 'getBootstrap').mockResolvedValue({
      app_name: 'Mirrormere',
      version: '2.0.0',
      csrf_token: 'test-csrf',
      theme: {
        source: 'fallback_tokyo_night',
        tokens: {
          bg: '#1a1b26',
          bg_elevated: '#24283b',
          fg: '#c0caf5',
          fg_muted: '#7882b0',
          accent: '#7aa2f7',
          border: '#2f3549',
          danger: '#f7768e',
          warning: '#e0af68',
          success: '#9ece6a',
          radius_px: 6,
        },
      },
      settings_version: 1,
      libraries: [],
      offline_mode: false,
    });
    const pipelineStatusSpy = vi
      .spyOn(apiClient, 'getPipelineStatus')
      .mockResolvedValue(initialStatus);
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });
    vi.spyOn(apiClient, 'getTimelineBuckets').mockResolvedValue({ buckets: [] });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getPeople').mockResolvedValue({
      people: [],
      clusters: [],
      latest_undo_batch_uuid: null,
      stats: {
        total_faces: 0,
        assigned_faces: 0,
        suggested_faces: 0,
        unnamed_clusters: 0,
        named_people: 0,
      },
    });
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 1,
      settings: {},
      secrets: { gemini_api_key: { configured: false, hint: null } },
      hardware_profile: {
        cpu_cores: 8,
        ram_gib: 32,
        gpu_name: null,
        vram_mib: null,
        disk_free_gib: 500,
      },
    });

    render(<App />);

    // Wait for initial top-bar counter to reflect initial pipeline status
    expect(await screen.findByTestId('topbar-pipeline-count')).toHaveTextContent('91,461');

    // Open Background Tasks drawer
    fireEvent.click(screen.getByRole('button', { name: 'Open background tasks' }));
    const dialog = await screen.findByRole('dialog', { name: 'Background Tasks' });
    expect(within(dialog).getByTestId('pipeline-lane-audio_cpu')).toBeInTheDocument();
    expect(
      within(within(dialog).getByTestId('pipeline-lane-ingest_fast')).getByText('91,449'),
    ).toBeInTheDocument();

    const httpCallsBeforeSse = pipelineStatusSpy.mock.calls.length;

    // Push live SSE `pipeline_progress` update (no Refresh click!)
    const updatedStatus: PipelineStatusResponse = {
      ...initialStatus,
      lanes: initialStatus.lanes.map((l) => {
        if (l.lane === 'ingest_fast') return { ...l, queued: 91440, running: 3 };
        if (l.lane === 'audio_cpu') return { ...l, queued: 5, running: 1 };
        return l;
      }),
      counts: {
        queued: 91445,
        running: 4,
        succeeded: 150012,
        failed: 0,
        dead_letter: 0,
      },
    };

    act(() => {
      for (const cb of listeners.get('pipeline_progress') ?? []) {
        cb({ data: JSON.stringify(updatedStatus) } as MessageEvent<string>);
      }
    });

    // Both PipelineDrawer and top-bar counter update immediately with zero extra HTTP call
    expect(
      within(within(dialog).getByTestId('pipeline-lane-ingest_fast')).getByText('91,440'),
    ).toBeInTheDocument();
    expect(
      within(within(dialog).getByTestId('pipeline-lane-audio_cpu')).getByText('5'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('150,012')).toBeInTheDocument();
    expect(screen.getByTestId('topbar-pipeline-count')).toHaveTextContent('91,449');
    expect(pipelineStatusSpy).toHaveBeenCalledTimes(httpCallsBeforeSse);
  });

  it('expands and collapses long dead-letter error messages when clicked', async () => {
    const longError =
      'ffmpeg failed to extract keyframes from sample_4k60_clip.mov: scene-detect timed out after 45s; fallback exited with Invalid data found when processing input';
    vi.spyOn(apiClient, 'getDeadLetterJobs').mockResolvedValueOnce({
      items: [
        {
          id: 777,
          lane: 'visual_embed_cpu',
          job_type: 'video_keyframes',
          asset_id: 99,
          attempts: 5,
          error_code: 'HANDLER_ERROR',
          last_error: longError,
          updated_at: '2026-04-01T12:05:00Z',
        },
      ],
    });

    render(
      <PipelineDrawer
        open
        status={{
          ...SAMPLE_PIPELINE,
          counts: { ...SAMPLE_PIPELINE.counts, dead_letter: 1 },
        }}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    const errorBtn = await screen.findByTestId('dead-letter-error-777');
    expect(errorBtn).toHaveAttribute('aria-expanded', 'false');
    expect(within(errorBtn).getByText('Show full error')).toBeInTheDocument();

    fireEvent.click(errorBtn);
    expect(errorBtn).toHaveAttribute('aria-expanded', 'true');
    expect(within(errorBtn).getByText('Show less')).toBeInTheDocument();

    fireEvent.click(errorBtn);
    expect(errorBtn).toHaveAttribute('aria-expanded', 'false');
  });

  it('hides Resume All when all lanes are running, shows Working badges on active lanes, and adapts controls across idle, partial, and all-paused states', async () => {
    const onPauseAll = vi.fn().mockResolvedValue(undefined);
    const onResumeAll = vi.fn().mockResolvedValue(undefined);

    const allRunningActive: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'ui_urgent',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        },
        {
          lane: 'ingest_fast',
          state: 'running',
          concurrency_limit: 5,
          circuit_state: 'closed',
          queued: 500,
          running: 5,
          failed: 0,
        },
        {
          lane: 'thumbs',
          state: 'running',
          concurrency_limit: 4,
          circuit_state: 'closed',
          queued: 200,
          running: 4,
          failed: 0,
        },
        {
          lane: 'face_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 100,
          running: 2,
          failed: 0,
        },
        {
          lane: 'visual_embed_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 10,
          running: 2,
          failed: 0,
        },
        {
          lane: 'ocr_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        },
        {
          lane: 'audio_cpu',
          state: 'running',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        },
        {
          lane: 'vlm_local',
          state: 'running',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 400,
          running: 1,
          failed: 0,
        },
        {
          lane: 'cloud_optin',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 0,
        },
      ],
      counts: {
        queued: 1210,
        running: 14,
        succeeded: 264976,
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
    };

    const { rerender } = render(
      <PipelineDrawer
        open
        status={allRunningActive}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={onPauseAll}
        onResumeAll={onResumeAll}
      />,
    );

    // 1. All running & active work: Working banner, Pause All only, NO Resume All
    const banner = screen.getByTestId('pipeline-state-banner');
    expect(banner).toHaveTextContent('Working · 14 active');
    expect(screen.getByRole('progressbar', { name: 'Background tasks completion' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pause All' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Resume/i })).not.toBeInTheDocument();

    // Active lanes show Working pill + active pulsing dot; idle lanes stay Ready without dot
    const ingestCard = screen.getByTestId('pipeline-lane-ingest_fast');
    expect(within(ingestCard).getByText('Working')).toBeInTheDocument();
    expect(within(ingestCard).getByTestId('pipeline-lane-ingest_fast-active-dot')).toBeInTheDocument();

    const ocrCard = screen.getByTestId('pipeline-lane-ocr_cpu');
    expect(within(ocrCard).getByText('Ready')).toBeInTheDocument();
    expect(within(ocrCard).queryByTestId('pipeline-lane-ocr_cpu-active-dot')).not.toBeInTheDocument();

    // 2. All running & idle: calm All caught up · Idle + Pause All, NO Resume All
    const allRunningIdle: PipelineStatusResponse = {
      ...allRunningActive,
      lanes: allRunningActive.lanes.map((l) => ({ ...l, queued: 0, running: 0 })),
      counts: { queued: 0, running: 0, succeeded: 266200, failed: 0, dead_letter: 0 },
    };
    rerender(
      <PipelineDrawer
        open
        status={allRunningIdle}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={onPauseAll}
        onResumeAll={onResumeAll}
      />,
    );

    expect(screen.getByTestId('pipeline-state-banner')).toHaveTextContent('All caught up · Idle');
    expect(screen.getByRole('button', { name: 'Pause All' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Resume/i })).not.toBeInTheDocument();

    // 3. Partially paused: Pause All + Resume N Paused
    const partiallyPaused: PipelineStatusResponse = {
      ...allRunningActive,
      lanes: allRunningActive.lanes.map((l) =>
        l.lane === 'face_cpu' || l.lane === 'vlm_local'
          ? { ...l, state: 'paused_user', running: 0 }
          : l,
      ),
    };
    rerender(
      <PipelineDrawer
        open
        status={partiallyPaused}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={onPauseAll}
        onResumeAll={onResumeAll}
      />,
    );

    expect(screen.getByRole('button', { name: 'Pause All' })).toBeInTheDocument();
    const resumePartialBtn = screen.getByRole('button', { name: 'Resume 2 Paused' });
    fireEvent.click(resumePartialBtn);
    await waitFor(() => {
      expect(onResumeAll).toHaveBeenCalledTimes(1);
    });

    // 4. All paused: Paused banner + prominent Resume All, NO Pause All
    const allPaused: PipelineStatusResponse = {
      ...allRunningActive,
      lanes: allRunningActive.lanes.map((l) => ({ ...l, state: 'paused_user', running: 0 })),
      counts: { ...allRunningActive.counts, running: 0 },
    };
    rerender(
      <PipelineDrawer
        open
        status={allPaused}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={onPauseAll}
        onResumeAll={onResumeAll}
      />,
    );

    expect(screen.getByTestId('pipeline-state-banner')).toHaveTextContent('Paused');
    expect(screen.queryByRole('button', { name: 'Pause All' })).not.toBeInTheDocument();
    const resumeAllBtn = screen.getByRole('button', { name: 'Resume All' });
    fireEvent.click(resumeAllBtn);
    await waitFor(() => {
      expect(onResumeAll).toHaveBeenCalledTimes(2);
    });
  });

  it('FlashNumber skips initial mount, flashes on numeric change, and clears cleanly after duration', () => {
    vi.useFakeTimers();

    const { rerender } = render(
      <FlashNumber value={100} tone="success" onlyOnIncrease data-testid="flash-num" />,
    );

    const el = screen.getByTestId('flash-num');
    expect(el).toHaveTextContent('100');
    expect(el).toHaveAttribute('data-flashing', 'false');
    expect(el.className).not.toContain('mm-num-flash--success');

    // Decreasing value with onlyOnIncrease does not trigger flash
    rerender(<FlashNumber value={90} tone="success" onlyOnIncrease data-testid="flash-num" />);
    expect(el).toHaveTextContent('90');
    expect(el).toHaveAttribute('data-flashing', 'false');

    // Increasing value triggers emerald flash
    rerender(<FlashNumber value={125} tone="success" onlyOnIncrease data-testid="flash-num" />);
    expect(el).toHaveTextContent('125');
    expect(el).toHaveAttribute('data-flashing', 'true');
    expect(el.className).toContain('mm-num-flash');
    expect(el.className).toContain('mm-num-flash--success');

    // Clears cleanly after 700ms
    act(() => {
      vi.advanceTimersByTime(700);
    });
    expect(el).toHaveAttribute('data-flashing', 'false');
    expect(el.className).not.toContain('mm-num-flash--success');
  });

  it('flashes DONE, QUEUED, and per-lane counts and computes rolling throughput on live updates', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-19T22:00:00Z'));

    const ingestLane = {
      lane: 'ingest_fast',
      state: 'running',
      concurrency_limit: 5,
      circuit_state: 'closed',
      queued: 1000,
      running: 5,
      failed: 0,
    };

    const base: PipelineStatusResponse = {
      lanes: [ingestLane],
      counts: { queued: 1000, running: 5, succeeded: 5000, failed: 0, dead_letter: 0 },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: ['qwen/qwen3.5-4b'],
        active_model: 'qwen/qwen3.5-4b',
      },
      offline_mode: false,
    };

    const { rerender } = render(
      <PipelineDrawer
        open
        status={base}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    // Initial mount: no flash
    expect(screen.getByTestId('pipeline-count-done')).toHaveAttribute('data-flashing', 'false');
    expect(screen.getByTestId('pipeline-lane-ingest_fast-queued')).toHaveAttribute(
      'data-flashing',
      'false',
    );
    expect(screen.queryByTestId('pipeline-throughput')).not.toBeInTheDocument();

    // Advance 10 seconds and deliver 20 more completed tasks -> ~120/min
    act(() => {
      vi.advanceTimersByTime(10_000);
    });

    rerender(
      <PipelineDrawer
        open
        status={{
          ...base,
          lanes: [{ ...ingestLane, queued: 980, running: 4 }],
          counts: { queued: 980, running: 4, succeeded: 5020, failed: 0, dead_letter: 0 },
        }}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    expect(screen.getByTestId('pipeline-count-done')).toHaveAttribute('data-flashing', 'true');
    expect(screen.getByTestId('pipeline-count-queued')).toHaveAttribute('data-flashing', 'true');
    expect(screen.getByTestId('pipeline-count-active')).toHaveAttribute('data-flashing', 'true');
    expect(screen.getByTestId('pipeline-lane-ingest_fast-queued')).toHaveAttribute(
      'data-flashing',
      'true',
    );
    expect(screen.getByTestId('pipeline-lane-ingest_fast-active')).toHaveAttribute(
      'data-flashing',
      'true',
    );
    expect(screen.getByTestId('pipeline-throughput')).toHaveTextContent('~120/min');

    // Flash clears after 700ms
    act(() => {
      vi.advanceTimersByTime(700);
    });
    expect(screen.getByTestId('pipeline-count-done')).toHaveAttribute('data-flashing', 'false');
    expect(screen.getByTestId('pipeline-lane-ingest_fast-queued')).toHaveAttribute(
      'data-flashing',
      'false',
    );
  });

  it('displays per-lane Done count via FlashNumber and per-lane progress bar when tasks exist', () => {
    vi.useFakeTimers();

    const statusWithDone: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'face_cpu',
          state: 'running',
          concurrency_limit: 4,
          circuit_state: 'closed',
          queued: 250,
          running: 4,
          succeeded: 746,
          failed: 0,
        },
        {
          lane: 'ocr_cpu',
          state: 'running',
          concurrency_limit: 2,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          succeeded: 0,
          failed: 0,
        },
      ],
      counts: { queued: 250, running: 4, succeeded: 746, failed: 0, dead_letter: 0 },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: [],
        active_model: null,
      },
      offline_mode: false,
    };

    const { rerender } = render(
      <PipelineDrawer
        open
        status={statusWithDone}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    // face_cpu shows Done count (746) and progress bar (746 / 1000 = 74.6%)
    const faceDone = screen.getByTestId('pipeline-lane-face_cpu-done');
    expect(faceDone).toHaveTextContent('746');
    expect(faceDone).toHaveAttribute('data-flashing', 'false');
    const faceProgress = screen.getByTestId('pipeline-lane-face_cpu-progress');
    expect(faceProgress).toHaveTextContent('74.6%');
    expect(
      within(faceProgress).getByRole('progressbar', { name: 'Face Detection progress' }),
    ).toHaveAttribute('aria-valuenow', '75');

    // ocr_cpu has 0 total work -> Done shows 0 and no progress bar
    expect(screen.getByTestId('pipeline-lane-ocr_cpu-done')).toHaveTextContent('0');
    expect(screen.queryByTestId('pipeline-lane-ocr_cpu-progress')).not.toBeInTheDocument();

    // Increment face_cpu succeeded -> Done flashes green and updates percentage
    rerender(
      <PipelineDrawer
        open
        status={{
          ...statusWithDone,
          lanes: [
            { ...statusWithDone.lanes[0]!, queued: 240, running: 4, succeeded: 756 },
            statusWithDone.lanes[1]!,
          ],
          counts: { queued: 240, running: 4, succeeded: 756, failed: 0, dead_letter: 0 },
        }}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    expect(screen.getByTestId('pipeline-lane-face_cpu-done')).toHaveTextContent('756');
    expect(screen.getByTestId('pipeline-lane-face_cpu-done')).toHaveAttribute(
      'data-flashing',
      'true',
    );
    expect(screen.getByTestId('pipeline-lane-face_cpu-progress')).toHaveTextContent('75.6%');
  });

  it('shows Approval Expired warning badge instead of Ready when cloud_optin has expired queued jobs', () => {
    const expiredStatus: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'cloud_optin',
          state: 'running',
          concurrency_limit: 4,
          circuit_state: 'closed',
          queued: 0,
          expired_queued: 1913,
          running: 0,
          succeeded: 3088,
          failed: 0,
        },
      ],
      counts: { queued: 0, running: 0, succeeded: 3088, failed: 0, dead_letter: 0 },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: [],
        active_model: null,
      },
      offline_mode: false,
    };

    render(
      <PipelineDrawer
        open
        status={expiredStatus}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    const cloudCard = screen.getByTestId('pipeline-lane-cloud_optin');
    expect(within(cloudCard).getByText('Approval Expired')).toBeInTheDocument();
    expect(within(cloudCard).queryByText('Ready')).not.toBeInTheDocument();
    expect(within(cloudCard).getByTestId('pipeline-lane-cloud_optin-expired-notice')).toHaveTextContent(
      '1,913 queued Cloud AI tasks have an expired approval',
    );
  });

  it('displays asset_filename with rel_path tooltip on failed tasks and supports Retry All and Dismiss All', async () => {
    const onRefresh = vi.fn().mockResolvedValue(undefined);
    vi.spyOn(apiClient, 'getDeadLetterJobs').mockResolvedValue({
      items: [
        {
          id: 801,
          lane: 'thumbs',
          job_type: 'thumb_gen',
          asset_id: 101,
          asset_filename: 'IMG_2024_001.jpg',
          asset_rel_path: '2024/Vacation/IMG_2024_001.jpg',
          attempts: 1,
          error_code: 'DECODE_ERROR',
          last_error: 'Corrupt image file (all null bytes, 3.2 MB): IMG_2024_001.jpg',
          updated_at: '2026-04-02T10:00:00Z',
        },
        {
          id: 802,
          lane: 'thumbs',
          job_type: 'thumb_gen',
          asset_id: 102,
          asset_filename: 'CLIP_002.mov',
          asset_rel_path: '2024/Clips/CLIP_002.mov',
          attempts: 1,
          error_code: 'DECODE_ERROR',
          last_error: 'Video file contains no decodable video stream (3.8 KB): CLIP_002.mov',
          updated_at: '2026-04-02T10:01:00Z',
        },
      ],
    });
    const retryAllSpy = vi
      .spyOn(apiClient, 'retryAllDeadLetterJobs')
      .mockResolvedValue({ ok: true, count: 2 });
    const dismissAllSpy = vi
      .spyOn(apiClient, 'dismissAllDeadLetterJobs')
      .mockResolvedValue({ ok: true, count: 2 });

    const { rerender } = render(
      <PipelineDrawer
        open
        status={{
          ...SAMPLE_PIPELINE,
          counts: { ...SAMPLE_PIPELINE.counts, dead_letter: 2 },
        }}
        onClose={vi.fn()}
        onRefresh={onRefresh}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );

    const filenameEl = await screen.findByTestId('dead-letter-filename-801');
    expect(filenameEl).toHaveTextContent('IMG_2024_001.jpg');
    expect(filenameEl).toHaveAttribute('title', '2024/Vacation/IMG_2024_001.jpg');

    // Retry All button works in Failed Tasks header
    const retryAllBtn = screen.getByTestId('dead-letter-retry-all');
    fireEvent.click(retryAllBtn);
    await waitFor(() => {
      expect(retryAllSpy).toHaveBeenCalledTimes(1);
      expect(onRefresh).toHaveBeenCalledTimes(1);
      expect(retryAllBtn).not.toBeDisabled();
    });

    // Dismiss All button works in Failed Tasks header
    const dismissAllBtn = screen.getByTestId('dead-letter-dismiss-all');
    fireEvent.click(dismissAllBtn);
    await waitFor(() => {
      expect(dismissAllSpy).toHaveBeenCalledTimes(1);
      expect(onRefresh).toHaveBeenCalledTimes(2);
      expect(dismissAllBtn).not.toBeDisabled();
    });

    // Bulk buttons disappear when dead_letter count drops to 0
    rerender(
      <PipelineDrawer
        open
        status={{
          ...SAMPLE_PIPELINE,
          counts: { ...SAMPLE_PIPELINE.counts, dead_letter: 0 },
        }}
        onClose={vi.fn()}
        onRefresh={onRefresh}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
      />,
    );
    expect(screen.queryByTestId('dead-letter-retry-all')).not.toBeInTheDocument();
    expect(screen.queryByTestId('dead-letter-dismiss-all')).not.toBeInTheDocument();
  });

  it('shows handled by Cloud AI note on Local AI Tagging when cloud_covered_queued > 0', () => {
    const dedupedStatus: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'vlm_local',
          state: 'paused_user',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 2,
          cloud_covered_queued: 88362,
          running: 0,
          succeeded: 17837,
          failed: 0,
        },
        {
          lane: 'cloud_optin',
          state: 'running',
          concurrency_limit: 16,
          circuit_state: 'closed',
          queued: 88346,
          running: 16,
          succeeded: 21409,
          failed: 0,
        },
      ],
      counts: {
        queued: 88348,
        running: 16,
        succeeded: 39246,
        failed: 0,
        dead_letter: 0,
      },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: [],
        active_model: null,
      },
      offline_mode: false,
    };

    const { rerender } = render(
      <PipelineDrawer
        open
        status={dedupedStatus}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
        onAccelerateCloudTagging={vi.fn()}
      />,
    );

    expect(screen.getByTestId('pipeline-count-queued')).toHaveTextContent('88,348');
    const vlmCard = screen.getByTestId('pipeline-lane-vlm_local');
    expect(within(vlmCard).getByTestId('pipeline-lane-vlm_local-queued')).toHaveTextContent('2');
    expect(
      within(vlmCard).getByTestId('pipeline-lane-vlm_local-cloud-covered-notice'),
    ).toHaveTextContent('88,362 handled by Cloud AI');
    expect(within(vlmCard).getByTestId('pipeline-accelerate-cloud-btn')).toBeInTheDocument();

    // When all local tasks are covered (queued === 0), note stays visible and Accelerate CTA hides
    rerender(
      <PipelineDrawer
        open
        status={{
          ...dedupedStatus,
          lanes: [
            { ...dedupedStatus.lanes[0]!, queued: 0, cloud_covered_queued: 88362 },
            dedupedStatus.lanes[1]!,
          ],
          counts: { ...dedupedStatus.counts, queued: 88346 },
        }}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
        onAccelerateCloudTagging={vi.fn()}
      />,
    );

    expect(
      within(vlmCard).getByTestId('pipeline-lane-vlm_local-cloud-covered-notice'),
    ).toHaveTextContent('88,362 handled by Cloud AI');
    expect(within(vlmCard).queryByTestId('pipeline-accelerate-cloud-btn')).not.toBeInTheDocument();

    // When cloud_covered_queued drops to 0, notice disappears
    rerender(
      <PipelineDrawer
        open
        status={{
          ...dedupedStatus,
          lanes: [
            { ...dedupedStatus.lanes[0]!, queued: 88364, cloud_covered_queued: 0 },
            { ...dedupedStatus.lanes[1]!, queued: 0, running: 0 },
          ],
          counts: { ...dedupedStatus.counts, queued: 88364, running: 0 },
        }}
        onClose={vi.fn()}
        onRefresh={vi.fn()}
        onPauseLane={vi.fn()}
        onResumeLane={vi.fn()}
        onPauseAll={vi.fn()}
        onResumeAll={vi.fn()}
        onAccelerateCloudTagging={vi.fn()}
      />,
    );

    expect(
      within(vlmCard).queryByTestId('pipeline-lane-vlm_local-cloud-covered-notice'),
    ).not.toBeInTheDocument();
  });

  it('computes WCAG AA --mm-accent-fg contrast and toggles html.dark + color-scheme between dark and light themes', () => {
    function ModeToggleProbe() {
      const { setThemeMode, isLightTheme, accentFg } = useTheme();
      return (
        <div>
          <span data-testid="probe-scheme">{isLightTheme ? 'light' : 'dark'}</span>
          <span data-testid="probe-accent-fg">{accentFg}</span>
          <button type="button" onClick={() => setThemeMode('light')}>
            Switch Light
          </button>
          <button type="button" onClick={() => setThemeMode('dark')}>
            Switch Dark
          </button>
        </div>
      );
    }

    render(
      <ThemeProvider initialMode="dark">
        <ModeToggleProbe />
      </ThemeProvider>,
    );

    // Dark mode: html.dark present, color-scheme dark, dark foreground on bright Tokyo Night accent
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(document.documentElement.style.colorScheme).toBe('dark');
    expect(document.documentElement.style.getPropertyValue('--mm-accent-fg')).toBe('#11121a');
    expect(
      contrastRatio(
        TOKYO_NIGHT_FALLBACK.accent,
        computeContrastingForeground(TOKYO_NIGHT_FALLBACK.accent),
      ),
    ).toBeGreaterThanOrEqual(4.5);

    // Switch to Light mode: html.dark removed, color-scheme light, white foreground on deep blue accent
    fireEvent.click(screen.getByRole('button', { name: 'Switch Light' }));
    expect(screen.getByTestId('probe-scheme')).toHaveTextContent('light');
    expect(document.documentElement.classList.contains('dark')).toBe(false);
    expect(document.documentElement.classList.contains('light')).toBe(true);
    expect(document.documentElement.style.colorScheme).toBe('light');
    expect(document.documentElement.style.getPropertyValue('--mm-accent-fg')).toBe('#ffffff');
    expect(
      contrastRatio(
        LIGHT_FALLBACK.accent,
        computeContrastingForeground(LIGHT_FALLBACK.accent),
      ),
    ).toBeGreaterThanOrEqual(4.5);

    // Switch back to Dark mode
    fireEvent.click(screen.getByRole('button', { name: 'Switch Dark' }));
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(document.documentElement.style.colorScheme).toBe('dark');
  });

  it('MirrormereEventBus tracks Last-Event-ID on reconnect and shares SSE across tabs via BroadcastChannel', () => {
    vi.useFakeTimers();
    try {
      window.localStorage.clear();
      window.sessionStorage.clear();
    } catch {
      // ignore
    }

    const openedUrls: string[] = [];
    const esInstances: Array<{
      url: string;
      listeners: Map<string, Array<(ev: MessageEvent<string>) => void>>;
      onopen: (() => void) | null;
      onerror: (() => void) | null;
      closed: boolean;
      close: () => void;
    }> = [];

    class TrackingEventSource {
      url: string;
      listeners = new Map<string, Array<(ev: MessageEvent<string>) => void>>();
      onopen: (() => void) | null = null;
      onerror: (() => void) | null = null;
      closed = false;
      constructor(url: string) {
        this.url = url;
        openedUrls.push(url);
        esInstances.push(this);
      }
      addEventListener(type: string, cb: (ev: MessageEvent<string>) => void) {
        const list = this.listeners.get(type) ?? [];
        list.push(cb);
        this.listeners.set(type, list);
      }
      close() {
        this.closed = true;
      }
    }

    const channels = new Set<MockBroadcastChannel>();
    class MockBroadcastChannel {
      name: string;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      constructor(name: string) {
        this.name = name;
        channels.add(this);
      }
      postMessage(data: unknown) {
        for (const ch of channels) {
          if (ch !== this && ch.name === this.name && ch.onmessage) {
            ch.onmessage({ data } as MessageEvent);
          }
        }
      }
      close() {
        channels.delete(this);
      }
    }

    vi.stubGlobal('EventSource', TrackingEventSource);
    vi.stubGlobal('BroadcastChannel', MockBroadcastChannel);

    const bus1 = new MirrormereEventBus('/api/events');
    const bus2 = new MirrormereEventBus('/api/events');
    const received1: unknown[] = [];
    const received2: unknown[] = [];
    bus1.on('asset_updated', (p) => received1.push(p));
    bus2.on('asset_updated', (p) => received2.push(p));

    // Tab 1 becomes leader and opens 1 EventSource
    bus1.connect();
    expect(esInstances).toHaveLength(1);
    expect(bus1.isTabLeader()).toBe(true);

    // Tab 2 sees active leader lease and joins as shared follower (ZERO second EventSource!)
    bus2.connect();
    expect(esInstances).toHaveLength(1);
    expect(bus2.isTabLeader()).toBe(false);
    expect(bus2.getStatus()).toBe('shared');

    // Leader receives SSE frame with id=42 -> both tabs receive payload and record Last-Event-ID
    for (const cb of esInstances[0]!.listeners.get('asset_updated') ?? []) {
      cb({
        data: JSON.stringify({ id: 99, rating: 5 }),
        lastEventId: '42',
      } as MessageEvent<string>);
    }

    expect(received1).toEqual([{ id: 99, rating: 5 }]);
    expect(received2).toEqual([{ id: 99, rating: 5 }]);
    expect(bus1.getLastEventId()).toBe('42');
    expect(bus2.getLastEventId()).toBe('42');

    // Leader disconnects -> follower automatically promotes and reconnects with ?last_event_id=42
    bus1.disconnect();
    expect(bus2.isTabLeader()).toBe(true);
    expect(openedUrls[openedUrls.length - 1]).toBe('/api/events?last_event_id=42');

    bus2.disconnect();
  });
});
