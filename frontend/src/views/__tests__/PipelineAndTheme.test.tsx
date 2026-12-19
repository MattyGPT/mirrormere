import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { PipelineStatusResponse } from '../../api/types';
import { ThemeProvider, useTheme } from '../../theme/ThemeProvider';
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
});
