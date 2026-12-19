import { useState } from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import type { PhotoBookDetailOut, PipelineStatusResponse } from '../../api/types';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
} from '../../components/CloudApprovalModal';
import { ThemeProvider } from '../../theme/ThemeProvider';
import { PhotoBookView } from '../PhotoBookView';
import { PipelineDrawer } from '../PipelineDrawer';
import { SettingsView } from '../SettingsView';

const SAMPLE_BOOK: PhotoBookDetailOut = {
  id: 5,
  title: 'Bavaria 2024',
  subtitle: 'Autumn trip',
  page_width_mm: 280,
  page_height_mm: 216,
  bleed_mm: 3,
  min_print_dpi: 240,
  source_collection_id: null,
  narrative_arc_summary: 'From Munich streets to Alpine lakes.',
  spread_count: 2,
  slot_count: 2,
  dpi_warning_count: 1,
  cover_url: '/media/grid/101.webp',
  created_at: '2026-12-18T16:00:00Z',
  updated_at: '2026-12-18T16:00:00Z',
  spreads: [
    {
      id: 51,
      book_id: 5,
      spread_index: 0,
      template: '1up_full_bleed',
      chapter_title: 'Chapter 1: Arrival',
      caption: 'Evening lights',
      dominant_palette: ['#1a1b26', '#7aa2f7', '#e0af68'],
      has_dpi_warning: true,
      slots: [
        {
          id: 501,
          spread_id: 51,
          slot_index: 0,
          asset_id: 101,
          variant_id: null,
          crop_json: null,
          caption: 'Low-res smartphone crop',
          micro_url: '/media/micro/101.webp',
          grid_url: '/media/grid/101.webp',
          variant_url: null,
          source_width: 800,
          source_height: 600,
          effective_dpi: 72.4,
          dpi_warning: true,
          filename: 'LOWRES.JPG',
        },
      ],
    },
    {
      id: 52,
      book_id: 5,
      spread_index: 1,
      template: '2up_asymmetric',
      chapter_title: 'Chapter 2: Alps',
      caption: null,
      dominant_palette: ['#24283b', '#9ece6a'],
      has_dpi_warning: false,
      slots: [],
    },
  ],
};

function PhotoBookWithCloudHarness() {
  const [launch, setLaunch] = useState<CloudApprovalLaunch | null>(null);
  return (
    <>
      <PhotoBookView onOpenCloudApproval={setLaunch} />
      <CloudApprovalModal launch={launch} onClose={() => setLaunch(null)} />
    </>
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Milestone 5 Photo Book Builder, Pipeline Health & Ops UI', () => {
  it('creates a book, renders <240 DPI warning pill, reorders spreads, opens cloud_book_curate with pseudonymize_people=true, and exports PDF', async () => {
    vi.spyOn(apiClient, 'getBooks').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getCollections').mockResolvedValue({ items: [] });
    vi.spyOn(apiClient, 'getAssets').mockResolvedValue({
      items: [],
      next_cursor: null,
      total_count: 0,
    });
    const createBookSpy = vi.spyOn(apiClient, 'createBook').mockResolvedValue(SAMPLE_BOOK);
    const reorderSpy = vi.spyOn(apiClient, 'reorderBookSpreads').mockResolvedValue({
      ...SAMPLE_BOOK,
      spreads: [SAMPLE_BOOK.spreads[1]!, SAMPLE_BOOK.spreads[0]!],
    });
    const exportSpy = vi.spyOn(apiClient, 'exportBook').mockResolvedValue({
      book_id: 5,
      format: 'pdf',
      output_path: '/var/lib/mirrormere/exports/bavaria_2024.pdf',
      download_filename: 'bavaria_2024.pdf',
      page_count: 2,
      byte_size: 480_000,
      dpi_warning_count: 1,
    });
    const estimateSpy = vi.spyOn(apiClient, 'estimateCloud').mockResolvedValue({
      operation_type: 'cloud_book_curate',
      model_id: 'gemini-4-neon',
      asset_count: 2,
      asset_ids: [],
      proxy_tier: 'micro_320',
      max_proxy_long_edge: 320,
      estimated_payload_mb: 0.04,
      estimated_input_tokens: 2400,
      estimated_output_tokens: 1200,
      estimated_cost_usd: 0.0252,
      monthly_spent_usd: 0.1,
      monthly_budget_usd: 25.0,
      remaining_budget_usd: 24.9,
      would_exceed_budget: false,
      offline_mode: false,
      api_key_configured: true,
      exif_stripped: true,
      pricing_note: 'gemini-4-neon',
    });

    render(<PhotoBookWithCloudHarness />);

    // 1. Create Photo Book
    fireEvent.click(await screen.findByRole('button', { name: /New Photo Book/i }));
    const titleInput = screen.getByLabelText('Book title');
    fireEvent.change(titleInput, { target: { value: 'Bavaria 2024' } });
    fireEvent.submit(titleInput.closest('form')!);

    await waitFor(() => {
      expect(createBookSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          title: 'Bavaria 2024',
          page_width_mm: 280,
          page_height_mm: 216,
          min_print_dpi: 240,
        }),
      );
    });

    // 2. Verify <240 DPI warning pill renders with exact DPI
    expect(await screen.findByTestId('slot-dpi-warning-0')).toHaveTextContent('72 DPI — Low Res');

    // 3. Reorder spreads (move spread #1 down -> [52, 51])
    fireEvent.click(screen.getByLabelText('Move spread 1 down'));
    await waitFor(() => {
      expect(reorderSpy).toHaveBeenCalledWith(5, [52, 51]);
    });

    // 4. Open CloudApprovalModal for cloud_book_curate with pseudonymize_people=true
    fireEvent.click(screen.getByRole('button', { name: /Curate Draft with Gemini/i }));
    expect(await screen.findByTestId('cloud-approval-modal')).toBeInTheDocument();
    await waitFor(() => {
      expect(estimateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          operation_type: 'cloud_book_curate',
          book_id: 5,
          pseudonymize_people: true,
        }),
      );
    });
    const pseudoCheckbox = screen.getByLabelText('Pseudonymize people names') as HTMLInputElement;
    expect(pseudoCheckbox.checked).toBe(true);
    fireEvent.click(screen.getByLabelText('Close cloud approval modal'));

    // 5. Export Print-Ready PDF
    fireEvent.click(screen.getByRole('button', { name: /Export Print-Ready PDF/i }));
    await waitFor(() => {
      expect(exportSpy).toHaveBeenCalledWith(5, { format: 'pdf' });
    });
    const exportBanner = await screen.findByTestId('book-export-result');
    expect(exportBanner).toHaveTextContent('Exported 2 page(s)');
    expect(within(exportBanner).getByRole('link', { name: /Download PDF/i })).toHaveAttribute(
      'href',
      '/api/books/5/exports/bavaria_2024.pdf',
    );
  });

  it('PipelineDrawer renders system_health warnings and dead-letter job Retry/Dismiss controls', async () => {
    const status: PipelineStatusResponse = {
      lanes: [
        {
          lane: 'vlm_local',
          state: 'running',
          concurrency_limit: 1,
          circuit_state: 'closed',
          queued: 0,
          running: 0,
          failed: 2,
        },
      ],
      counts: {
        queued: 0,
        running: 0,
        succeeded: 100,
        failed: 2,
        dead_letter: 2,
      },
      llama_status: {
        reachable: true,
        base_url: 'http://127.0.0.1:1234',
        loaded_models: ['qwen/qwen4-35b-a3b'],
        active_model: 'qwen/qwen4-35b-a3b',
      },
      offline_mode: false,
      system_health: {
        on_ac_power: false,
        battery_pct: 42,
        disk_free_gib: 14.5,
        ram_used_pct: 78,
        warnings: ['Running on battery (42%)', 'Low free disk space (14.5 GiB)'],
      },
    };

    vi.spyOn(apiClient, 'getDeadLetterJobs').mockResolvedValue({
      items: [
        {
          id: 901,
          lane: 'vlm_local',
          job_type: 'vlm_tag',
          asset_id: 42,
          attempts: 5,
          error_code: 'SCHEMA_INVALID',
          last_error: 'Invalid JSON response from VLM',
          updated_at: '2026-12-18T16:10:00Z',
        },
        {
          id: 902,
          lane: 'thumbs',
          job_type: 'thumb_gen',
          asset_id: 43,
          attempts: 5,
          error_code: 'DECODE_ERROR',
          last_error: 'Corrupt JPEG header',
          updated_at: '2026-12-18T16:11:00Z',
        },
      ],
    });
    const retrySpy = vi.spyOn(apiClient, 'retryJob').mockResolvedValue({ ok: true });
    const cancelSpy = vi.spyOn(apiClient, 'cancelJob').mockResolvedValue({ ok: true });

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

    const healthBox = screen.getByTestId('pipeline-system-health');
    expect(healthBox).toHaveTextContent('Battery 42%');
    expect(healthBox).toHaveTextContent('Low free disk space (14.5 GiB)');
    expect(screen.getByText('FAILED')).toBeInTheDocument();
    expect(screen.getByText('Failed Tasks (Stopped Retrying)')).toBeInTheDocument();

    const job901 = await screen.findByTestId('dead-letter-job-901');
    fireEvent.click(within(job901).getByRole('button', { name: /Retry/i }));
    await waitFor(() => {
      expect(retrySpy).toHaveBeenCalledWith(901);
      expect(screen.queryByTestId('dead-letter-job-901')).not.toBeInTheDocument();
    });

    const job902 = screen.getByTestId('dead-letter-job-902');
    fireEvent.click(within(job902).getByRole('button', { name: /Dismiss/i }));
    await waitFor(() => {
      expect(cancelSpy).toHaveBeenCalledWith(902);
      expect(screen.queryByTestId('dead-letter-job-902')).not.toBeInTheDocument();
    });
  });

  it('SettingsView triggers online zstd backup, verify catalog integrity, and non-secret settings export', async () => {
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue({
      settings_version: 9,
      settings: { omarchy_theme_sync: 'true' },
      secrets: { gemini_api_key: { configured: true, hint: 'AIza...99K' } },
      hardware_profile: {
        cpu_cores: 24,
        ram_gib: 61,
        gpu_name: 'RTX 4070',
        vram_mib: 8188,
        disk_free_gib: 2400,
      },
    });
    vi.spyOn(apiClient, 'getGeoNamesStatus').mockResolvedValue({
      installed: true,
      path: '/var/lib/mirrormere/reference/geonames.db',
      place_count: 800000,
      has_landmarks: true,
    });
    vi.spyOn(apiClient, 'getCloudLedger').mockResolvedValue({
      month_utc: '2026-12',
      monthly_spent_usd: 0,
      monthly_budget_usd: 25,
      total_calls: 0,
      blocked_calls: 0,
      entries: [],
    });

    const backupSpy = vi.spyOn(apiClient, 'createOnlineBackup').mockResolvedValue({
      backup_path: '/var/lib/mirrormere/backups/mirrormere_catalog_20261218.db.zst',
      filename: 'mirrormere_catalog_20261218.db.zst',
      compressed_bytes: 512_000,
      uncompressed_bytes: 2_048_000,
      created_at: '2026-12-18T16:30:00Z',
      pruned_count: 0,
      total_backups: 1,
    });
    const verifySpy = vi.spyOn(apiClient, 'verifyCatalogHealth').mockResolvedValue({
      ok: true,
      integrity_status: 'ok',
      schema_version: 5,
      db_bytes: 2_048_000,
      wal_bytes: 32_768,
      asset_count: 132000,
      proxy_count: 260000,
      orphan_proxy_count: 0,
      missing_variant_count: 0,
      dead_letter_count: 0,
      warnings: [],
    });
    const exportSettingsSpy = vi.spyOn(apiClient, 'exportSettings').mockResolvedValue({
      version: 9,
      exported_at: '2026-12-18T16:31:00Z',
      settings: { performance_profile: 'auto' },
      excluded_secrets: ['gemini_api_key'],
    });

    render(
      <ThemeProvider>
        <SettingsView
          open
          initialTab={5}
          libraries={[]}
          onClose={vi.fn()}
          onLibrariesChanged={vi.fn()}
          onSettingsChanged={vi.fn()}
        />
      </ThemeProvider>,
    );

    await screen.findByTestId('settings-ops-backup-card');

    fireEvent.click(screen.getByRole('button', { name: /Create Compressed Catalog Backup/i }));
    await waitFor(() => {
      expect(backupSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('backup-result-card')).toHaveTextContent(
        'mirrormere_catalog_20261218.db.zst',
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /Check Catalog Health/i }));
    await waitFor(() => {
      expect(verifySpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('verify-result-card')).toHaveTextContent(
        'Catalog status: Healthy (format v5)',
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /Export Settings \(without API keys\)/i }));
    await waitFor(() => {
      expect(exportSettingsSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('exported-settings-preview')).toHaveTextContent('gemini_api_key');
    });
  });
});
