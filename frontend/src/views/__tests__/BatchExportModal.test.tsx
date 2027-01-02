import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { foldersApi } from '../../api/folders';
import { studioApi } from '../../api/studio';
import type { AssetSummary, Library } from '../../api/types';
import { BatchExportModal } from '../../components/BatchExportModal';

const LIBRARIES: Library[] = [
  { id: 1, name: 'Photos', root_path: '/photos/main', role: 'main' },
  { id: 2, name: 'RAW Shoots', root_path: '/photos/raw', role: 'main' },
  { id: 3, name: 'Camera Uploads', root_path: '/photos/inbox', role: 'inbox' },
];

const ASSETS: AssetSummary[] = [
  {
    id: 501,
    library_id: 2,
    rel_path: 'LifeTeen/DSC001.ARW',
    filename: 'DSC001.ARW',
    media_type: 'photo',
    width: 6000,
    height: 4000,
    aspect_ratio: 1.5,
    captured_at: '2027-01-01T18:00:00-05:00',
    rating: 5,
    flag: 'pick',
    has_live_photo: false,
    has_raw_pair: false,
    location_short: null,
    scene_summary: null,
    blurhash_or_color: null,
    micro_url: '/media/proxy/501/micro_320',
    grid_url: '/media/proxy/501/grid_640',
  },
];

describe('BatchExportModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('displays live ProArt RTX 4070 status, queues deferred RAW denoise export, and polls to completion', async () => {
    vi.spyOn(studioApi, 'getGpuWorkerStatus').mockResolvedValue({
      online: true,
      worker_id: 'gpu:proartp16-1',
      hostname: 'proartp16-1',
      gpu_name: 'NVIDIA GeForce RTX 4070 Laptop GPU',
      vram_mb: 8188,
      cuda_available: true,
      providers: ['CUDAExecutionProvider', 'CPUExecutionProvider'],
      models: ['builtin_bm3d', 'rawnind-utnet2-bayer'],
      active_job_id: null,
      last_seen_ms: Date.now(),
      last_seen_ago_sec: 1.2,
    });
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: false,
      models: [
        {
          id: 'rawnind-utnet2-bayer',
          name: 'RawNIND UtNet2 Bayer',
          category: 'denoise',
          filename: 'rawnind_utnet2_bayer.onnx',
          download_url: 'https://example.invalid/model.onnx',
          sha256: null,
          size_bytes: 32_505_856,
          license_name: 'CC-BY-4.0',
          commercial_ok: true,
          description: 'Joint Bayer demosaic + denoise',
          installed: true,
          installed_path: '/models/denoise/rawnind_utnet2_bayer.onnx',
          installed_size_bytes: 32_505_856,
          installed_sha256: 'abc',
          verified: true,
          manifest_spec: null,
          manifest_path: null,
          is_custom: false,
        },
      ],
    });
    vi.spyOn(foldersApi, 'getFolderTree').mockResolvedValue({ libraries: [] });

    const startSpy = vi.spyOn(studioApi, 'batchExportToLibrary').mockResolvedValue({
      batch_id: 'exp_abc123',
      target_library_id: 1,
      queued_count: 1,
      skipped_count: 0,
      gpu_worker: {
        online: true,
        worker_id: 'gpu:proartp16-1',
        hostname: 'proartp16-1',
        gpu_name: 'NVIDIA GeForce RTX 4070 Laptop GPU',
        vram_mb: 8188,
        cuda_available: true,
        providers: ['CUDAExecutionProvider'],
        models: ['builtin_bm3d', 'rawnind-utnet2-bayer'],
        active_job_id: null,
        last_seen_ms: Date.now(),
        last_seen_ago_sec: 1.0,
      },
    });
    vi.spyOn(studioApi, 'getBatchExportStatus').mockResolvedValue({
      batch_id: 'exp_abc123',
      total: 1,
      queued: 0,
      running: 0,
      succeeded: 1,
      failed: 0,
      target_library_id: 1,
      target_folder: '2027/LifeTeen',
      exported_asset_ids: [901],
      active_worker: null,
      providers_used: ['proartp16-1:cuda'],
      errors: [],
      gpu_worker: {
        online: true,
        worker_id: 'gpu:proartp16-1',
        hostname: 'proartp16-1',
        gpu_name: 'NVIDIA GeForce RTX 4070 Laptop GPU',
        vram_mb: 8188,
        cuda_available: true,
        providers: ['CUDAExecutionProvider'],
        models: ['builtin_bm3d', 'rawnind-utnet2-bayer'],
        active_job_id: null,
        last_seen_ms: Date.now(),
        last_seen_ago_sec: 1.0,
      },
    });

    const onOpenExportedFolder = vi.fn();
    const onExportComplete = vi.fn();

    render(
      <BatchExportModal
        open={true}
        assets={ASSETS}
        libraries={LIBRARIES}
        onClose={vi.fn()}
        onExportComplete={onExportComplete}
        onOpenExportedFolder={onOpenExportedFolder}
      />,
    );

    const banner = await screen.findByTestId('batch-export-gpu-banner');
    expect(banner).toHaveTextContent('GPU Accelerator Online — proartp16-1');
    expect(banner).toHaveTextContent('NVIDIA GeForce RTX 4070 Laptop GPU');

    fireEvent.change(screen.getByTestId('batch-export-denoise-model'), {
      target: { value: 'rawnind-utnet2-bayer' },
    });
    fireEvent.click(screen.getByTestId('batch-export-start-btn'));

    await waitFor(() =>
      expect(startSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          asset_ids: [501],
          target_library_id: 1,
          denoise_mode: 'iso_gated',
          denoise_model_id: 'rawnind-utnet2-bayer',
          compute_preference: 'auto',
        }),
      ),
    );

    await waitFor(() => {
      const progress = screen.getByTestId('batch-export-progress');
      expect(progress).toHaveTextContent('Export Complete — 1 of 1 Exported');
      expect(progress).toHaveTextContent('proartp16-1:cuda');
    });
    expect(onExportComplete).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId('batch-export-open-folder-btn'));
    expect(onOpenExportedFolder).toHaveBeenCalledWith(1, '2027/LifeTeen');
  });

  it('does not wipe active export progress when libraries prop refreshes mid-export', async () => {
    const onlineGpu = {
      online: true,
      worker_id: 'gpu:proartp16-1',
      hostname: 'proartp16-1',
      gpu_name: 'NVIDIA GeForce RTX 4070 Laptop GPU',
      vram_mb: 8188,
      cuda_available: true,
      providers: ['CUDAExecutionProvider'],
      models: ['builtin_bm3d'],
      active_job_id: 99,
      last_seen_ms: Date.now(),
      last_seen_ago_sec: 1.0,
    };
    vi.spyOn(studioApi, 'getGpuWorkerStatus').mockResolvedValue(onlineGpu);
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({ offline_mode: false, models: [] });
    vi.spyOn(foldersApi, 'getFolderTree').mockResolvedValue({ libraries: [] });
    vi.spyOn(studioApi, 'batchExportToLibrary').mockResolvedValue({
      batch_id: 'exp_live_1',
      target_library_id: 1,
      queued_count: 13,
      skipped_count: 0,
      gpu_worker: onlineGpu,
    });
    vi.spyOn(studioApi, 'getBatchExportStatus').mockResolvedValue({
      batch_id: 'exp_live_1',
      total: 13,
      queued: 10,
      running: 1,
      succeeded: 2,
      failed: 0,
      target_library_id: 1,
      target_folder: '2026/Piano',
      exported_asset_ids: [901, 902],
      active_worker: 'gpu:proartp16-1',
      providers_used: ['proartp16-1:cuda'],
      errors: [],
      gpu_worker: onlineGpu,
    });

    const { rerender } = render(
      <BatchExportModal
        open={true}
        assets={ASSETS}
        libraries={LIBRARIES}
        onClose={vi.fn()}
      />,
    );

    await screen.findByTestId('batch-export-gpu-banner');
    fireEvent.click(screen.getByTestId('batch-export-start-btn'));

    await waitFor(() => {
      expect(screen.getByTestId('batch-export-progress')).toHaveTextContent(
        'Exporting 2 / 13 Photos',
      );
    });

    // Simulate parent passing a brand-new libraries array reference after a live library refresh
    const refreshedLibraries: Library[] = LIBRARIES.map((lib) => ({ ...lib }));
    rerender(
      <BatchExportModal
        open={true}
        assets={ASSETS}
        libraries={refreshedLibraries}
        onClose={vi.fn()}
      />,
    );

    // Must remain on the live progress screen (never reset back to the start form!)
    expect(screen.getByTestId('batch-export-progress')).toHaveTextContent(
      'Exporting 2 / 13 Photos',
    );
    expect(screen.queryByTestId('batch-export-start-btn')).not.toBeInTheDocument();
  });
});
