import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../api/client';
import { foldersApi } from '../../api/folders';
import { studioApi } from '../../api/studio';
import type {
  EditPresetOut,
  Library,
  SdImportExecuteResponse,
  SdImportScanResponse,
  VolumesListResponse,
} from '../../api/types';
import { CardImportModal } from '../../components/CardImportModal';

const LIBRARIES: Library[] = [
  { id: 1, name: 'Main Archive', root_path: '/photos/main', role: 'main' },
  { id: 2, name: 'Phone Inbox', root_path: '/photos/inbox', role: 'inbox' },
];

const VOLUMES_RESPONSE: VolumesListResponse = {
  volumes: [
    {
      path: '/run/media/matt/EOS_DIGITAL',
      label: 'EOS_DIGITAL',
      has_dcim: true,
      dcim_path: '/run/media/matt/EOS_DIGITAL/DCIM',
      camera_folders: ['100CANON'],
      media_count_estimate: 142,
      total_bytes: 128 * 1024 * 1024 * 1024,
      used_bytes: 32 * 1024 * 1024 * 1024,
      free_bytes: 96 * 1024 * 1024 * 1024,
      is_removable: true,
    },
  ],
};

const SCAN_RESPONSE: SdImportScanResponse = {
  source_dir: '/run/media/matt/EOS_DIGITAL/DCIM',
  total_files: 4,
  new_files: 3,
  duplicate_files: 1,
  raw_count: 2,
  jpeg_count: 1,
  video_count: 1,
  raw_jpeg_pair_count: 1,
  total_bytes: 140_000_000,
  new_bytes: 110_000_000,
  raw_jpeg_pairs: [
    {
      raw_rel_path: '100CANON/IMG_0001.CR3',
      jpeg_rel_path: '100CANON/IMG_0001.JPG',
      stem: 'IMG_0001',
    },
  ],
  files: [
    {
      rel_path: '100CANON/IMG_0001.CR3',
      filename: 'IMG_0001.CR3',
      stem: 'IMG_0001',
      ext: '.CR3',
      media_type: 'photo',
      is_raw: true,
      file_size: 42_000_000,
      mtime_ns: 1,
      quick_hash_64: 111,
      captured_at_utc: '2026-10-14T18:10:00Z',
      shoot_date: '2026-10-14',
      camera_make: 'Canon',
      camera_model: 'EOS R5',
      iso: 3200,
      already_imported: false,
      existing_asset_id: null,
      existing_rel_path: null,
      pair_rel_path: '100CANON/IMG_0001.JPG',
    },
    {
      rel_path: '100CANON/IMG_0001.JPG',
      filename: 'IMG_0001.JPG',
      stem: 'IMG_0001',
      ext: '.JPG',
      media_type: 'photo',
      is_raw: false,
      file_size: 8_000_000,
      mtime_ns: 2,
      quick_hash_64: 222,
      captured_at_utc: '2026-10-14T18:10:00Z',
      shoot_date: '2026-10-14',
      camera_make: 'Canon',
      camera_model: 'EOS R5',
      iso: 3200,
      already_imported: false,
      existing_asset_id: null,
      existing_rel_path: null,
      pair_rel_path: '100CANON/IMG_0001.CR3',
    },
    {
      rel_path: '100CANON/IMG_0002.CR3',
      filename: 'IMG_0002.CR3',
      stem: 'IMG_0002',
      ext: '.CR3',
      media_type: 'photo',
      is_raw: true,
      file_size: 30_000_000,
      mtime_ns: 3,
      quick_hash_64: 333,
      captured_at_utc: '2026-10-14T18:15:00Z',
      shoot_date: '2026-10-14',
      camera_make: 'Canon',
      camera_model: 'EOS R5',
      iso: 400,
      already_imported: true,
      existing_asset_id: 9001,
      existing_rel_path: '2026/10/IMG_0002.CR3',
      pair_rel_path: null,
    },
    {
      rel_path: '100CANON/MVI_0003.MP4',
      filename: 'MVI_0003.MP4',
      stem: 'MVI_0003',
      ext: '.MP4',
      media_type: 'video',
      is_raw: false,
      file_size: 60_000_000,
      mtime_ns: 4,
      quick_hash_64: 444,
      captured_at_utc: '2026-10-15T09:00:00Z',
      shoot_date: '2026-10-15',
      camera_make: 'Canon',
      camera_model: 'EOS R5',
      iso: null,
      already_imported: false,
      existing_asset_id: null,
      existing_rel_path: null,
      pair_rel_path: null,
    },
  ],
  date_groups: [
    {
      date: '2026-10-14',
      file_count: 3,
      new_count: 2,
      duplicate_count: 1,
      total_bytes: 80_000_000,
      files: [],
    },
    {
      date: '2026-10-15',
      file_count: 1,
      new_count: 1,
      duplicate_count: 0,
      total_bytes: 60_000_000,
      files: [],
    },
  ],
};
SCAN_RESPONSE.date_groups[0]!.files = SCAN_RESPONSE.files.slice(0, 3);
SCAN_RESPONSE.date_groups[1]!.files = SCAN_RESPONSE.files.slice(3);

const PRESETS: EditPresetOut[] = [
  {
    id: 10,
    slug: 'warm-editorial',
    name: 'Warm Editorial',
    category: 'House',
    recipe: {
      crop_x: 0,
      crop_y: 0,
      crop_w: 1,
      crop_h: 1,
      straighten_deg: 0,
      rotation_90: 0,
      flip_h: false,
      flip_v: false,
      exposure_ev: 0.25,
      contrast: 10,
      highlights: -15,
      shadows: 12,
      whites: 0,
      blacks: 0,
      temperature_k: null,
      temp_shift: 5,
      tint: 0,
      vibrance: 10,
      saturation: 0,
    },
    is_house_style: true,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  },
];

describe('CardImportModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('auto-detects SD volumes, performs pre-scan with duplicate skipping, executes Batch Develop on Import, and opens imported folder', async () => {
    const listVolumesSpy = vi
      .spyOn(studioApi, 'listImportVolumes')
      .mockResolvedValue(VOLUMES_RESPONSE);
    const listPresetsSpy = vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue(PRESETS);
    const scanSpy = vi.spyOn(studioApi, 'scanImportSource').mockResolvedValue(SCAN_RESPONSE);
    const executeResult: SdImportExecuteResponse = {
      import_id: 'imp-001',
      source_dir: SCAN_RESPONSE.source_dir,
      target_library_id: 1,
      imported_count: 3,
      skipped_duplicate_count: 1,
      failed_count: 0,
      preset_applied_count: 2,
      horizon_adjusted_count: 2,
      denoise_queued_count: 1,
      bytes_copied: 110_000_000,
      imported_asset_ids: [801, 802, 803],
      items: [
        {
          asset_id: 801,
          target_rel_path: '2026/2026-10-14 Kyoto Autumn/IMG_0001.CR3',
        },
      ],
      errors: [],
    };
    const executeSpy = vi
      .spyOn(studioApi, 'executeCardImport')
      .mockResolvedValue(executeResult);

    const onClose = vi.fn();
    const onImportComplete = vi.fn();
    const onOpenImportedFolder = vi.fn();

    render(
      <CardImportModal
        open={true}
        onClose={onClose}
        libraries={LIBRARIES}
        onImportComplete={onImportComplete}
        onOpenImportedFolder={onOpenImportedFolder}
      />,
    );

    // Volumes list loads with DCIM badge and space info
    const volBtn = await screen.findByTestId('card-import-volume-EOS_DIGITAL');
    expect(listVolumesSpy).toHaveBeenCalledTimes(1);
    expect(listPresetsSpy).toHaveBeenCalledTimes(1);
    expect(volBtn).toHaveTextContent('DCIM');
    expect(volBtn).toHaveTextContent('96 GB free');

    // Click volume -> scans DCIM source
    fireEvent.click(volBtn);

    const preview = await screen.findByTestId('card-import-scan-preview');
    expect(scanSpy).toHaveBeenCalledWith({
      source_dir: '/run/media/matt/EOS_DIGITAL/DCIM',
      include_videos: true,
    });
    expect(preview).toHaveTextContent('2 RAW');
    expect(preview).toHaveTextContent('1 JPEG');
    expect(preview).toHaveTextContent('1 Video');
    expect(screen.getByTestId('card-import-pair-count')).toHaveTextContent('1 RAW+JPEG pairs');
    expect(screen.getByTestId('card-import-skip-duplicates')).toBeChecked();
    expect(preview).toHaveTextContent('Skip already imported duplicates (1)');
    expect(preview).toHaveTextContent('IMG_0001.CR3');

    // Configure destination + Shoot Name + Batch Develop on Import
    fireEvent.change(screen.getByTestId('card-import-shoot-name'), {
      target: { value: 'Kyoto Autumn' },
    });
    expect(screen.getByTestId('card-import-folder-preview')).toHaveTextContent(
      'Main Archive / 2026/2026-10-14 Kyoto Autumn',
    );

    fireEvent.change(screen.getByTestId('card-import-preset-select'), {
      target: { value: 'house_style' },
    });
    expect(screen.getByTestId('card-import-lens-optics')).toBeChecked();
    fireEvent.click(screen.getByTestId('card-import-auto-enhance'));
    fireEvent.click(screen.getByTestId('card-import-auto-horizon'));
    fireEvent.click(screen.getByTestId('card-import-ai-denoise'));
    fireEvent.change(screen.getByTestId('card-import-denoise-iso'), {
      target: { value: '3200' },
    });

    // Execute import (3 non-duplicate files selected)
    const execBtn = screen.getByTestId('card-import-execute-btn');
    expect(execBtn).toHaveTextContent('Import 3 Files');
    fireEvent.click(execBtn);

    await waitFor(() => {
      expect(executeSpy).toHaveBeenCalledWith({
        source_dir: '/run/media/matt/EOS_DIGITAL/DCIM',
        target_library_id: 1,
        selected_rel_paths: [
          '100CANON/IMG_0001.CR3',
          '100CANON/IMG_0001.JPG',
          '100CANON/MVI_0003.MP4',
        ],
        skip_duplicates: true,
        folder_template: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}',
        shoot_name: 'Kyoto Autumn',
        normalize_filenames: false,
        include_videos: true,
        apply_house_style: true,
        preset_id: null,
        auto_enhance: true,
        auto_lens_optics: true,
        auto_horizon: true,
        enqueue_ai_denoise: true,
        min_denoise_iso: 3200,
        enqueue_downstream: true,
      });
    });

    expect(onImportComplete).toHaveBeenCalledWith(executeResult);

    // Summary screen renders counts and 1-click Open Imported Folder
    const summary = await screen.findByTestId('card-import-summary');
    expect(summary).toHaveTextContent('Import Complete — 3 Files Imported');
    expect(screen.getByTestId('card-import-summary-imported')).toHaveTextContent('3');
    expect(screen.getByTestId('card-import-summary-skipped')).toHaveTextContent('1');
    expect(screen.getByTestId('card-import-summary-denoise')).toHaveTextContent('1');

    fireEvent.click(screen.getByTestId('card-import-open-folder-btn'));
    expect(onOpenImportedFolder).toHaveBeenCalledWith(1, '2026/2026-10-14 Kyoto Autumn');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('supports Refresh volumes, custom folder path scanning, and date-group expand/collapse', async () => {
    const listVolumesSpy = vi
      .spyOn(studioApi, 'listImportVolumes')
      .mockResolvedValue({ volumes: [] });
    vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue([]);
    const scanSpy = vi.spyOn(studioApi, 'scanImportSource').mockResolvedValue(SCAN_RESPONSE);

    render(<CardImportModal open={true} onClose={vi.fn()} libraries={LIBRARIES} />);

    expect(await screen.findByTestId('card-import-no-volumes')).toBeInTheDocument();

    // Refresh volumes re-queries studioApi.listImportVolumes
    fireEvent.click(screen.getByTestId('card-import-refresh-volumes'));
    await waitFor(() => expect(listVolumesSpy).toHaveBeenCalledTimes(2));

    // Enter custom folder path and click Scan Source
    fireEvent.change(screen.getByTestId('card-import-custom-path'), {
      target: { value: '/mnt/custom-card/DCIM' },
    });
    fireEvent.click(screen.getByTestId('card-import-scan-btn'));

    await screen.findByTestId('card-import-date-groups');
    expect(scanSpy).toHaveBeenCalledWith({
      source_dir: '/mnt/custom-card/DCIM',
      include_videos: true,
    });

    // Second date group starts collapsed -> expand shows MVI_0003.MP4
    expect(screen.queryByText('MVI_0003.MP4')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('card-import-toggle-date-2026-10-15'));
    expect(screen.getByText('MVI_0003.MP4')).toBeInTheDocument();
  });

  it('shows Main and Inbox libraries, supports + Add Library, Browse Server, and optional Target Subfolder with Direct filing', async () => {
    vi.spyOn(studioApi, 'listImportVolumes').mockResolvedValue({ volumes: [] });
    vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue([]);
    vi.spyOn(foldersApi, 'getFolderTree').mockResolvedValue({
      libraries: [
        {
          library_id: 1,
          library_name: 'Main Archive',
          root_path: '/photos/main',
          direct_count: 0,
          total_count: 10,
          cover_asset_id: null,
          children: [
            {
              path: '2026/Trips',
              name: 'Trips',
              direct_count: 5,
              total_count: 10,
              cover_asset_id: null,
              children: [],
            },
          ],
        },
      ],
    });
    vi.spyOn(apiClient, 'browseDirectory').mockResolvedValue({
      current_path: '/run/media/matt',
      parent_path: '/run/media',
      home_path: '/home/matt',
      quick_links: [],
      entries: [
        {
          name: 'EOS_CARD',
          path: '/run/media/matt/EOS_CARD',
          is_dir: true,
          has_children: true,
          readable: true,
        },
      ],
      native_picker_available: false,
    });
    const scanSpy = vi.spyOn(studioApi, 'scanImportSource').mockResolvedValue(SCAN_RESPONSE);
    const executeSpy = vi.spyOn(studioApi, 'executeCardImport').mockResolvedValue({
      import_id: 'imp-sub',
      source_dir: SCAN_RESPONSE.source_dir,
      target_library_id: 2,
      imported_count: 3,
      skipped_duplicate_count: 1,
      failed_count: 0,
      preset_applied_count: 0,
      horizon_adjusted_count: 0,
      denoise_queued_count: 0,
      bytes_copied: 110_000_000,
      imported_asset_ids: [901],
      items: [{ asset_id: 901, target_rel_path: '2026/Trips/IMG_0001.CR3' }],
      errors: [],
    });

    const onOpenSettings = vi.fn();

    render(
      <CardImportModal
        open={true}
        onClose={vi.fn()}
        libraries={LIBRARIES}
        onOpenSettings={onOpenSettings}
      />,
    );

    // Target library select exposes BOTH Main and Inbox libraries
    const libSelect = await screen.findByTestId('card-import-library-select');
    expect(libSelect).toHaveTextContent('Main Archive');
    expect(libSelect).toHaveTextContent('Phone Inbox (Inbox)');

    // "+ Add Library" jumps to Settings tab 0
    fireEvent.click(screen.getByTestId('card-import-add-library-btn'));
    expect(onOpenSettings).toHaveBeenCalledWith(0);

    // Browse Server opens FolderPickerModal and scans the chosen folder
    fireEvent.click(screen.getByTestId('card-import-browse-server-btn'));
    expect(await screen.findByText('Browse Server Folder to Import')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Scan This Folder' }));
    await waitFor(() =>
      expect(scanSpy).toHaveBeenCalledWith({
        source_dir: '/run/media/matt',
        include_videos: true,
      }),
    );

    // Choose optional Target Subfolder via LibraryFolderPickerModal + Direct template
    fireEvent.click(screen.getByTestId('card-import-choose-subfolder-btn'));
    expect(await screen.findByText('Choose Destination Subfolder')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Trips'));
    fireEvent.click(screen.getByRole('button', { name: 'Use This Folder' }));

    expect(screen.getByTestId('card-import-target-subfolder-value')).toHaveTextContent(
      '2026/Trips',
    );
    fireEvent.change(screen.getByTestId('card-import-folder-template'), {
      target: { value: '' },
    });
    expect(screen.getByTestId('card-import-folder-preview')).toHaveTextContent(
      'Main Archive / 2026/Trips',
    );

    // Execute passes target_subfolder and empty folder_template
    fireEvent.click(screen.getByTestId('card-import-execute-btn'));
    await waitFor(() =>
      expect(executeSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          target_library_id: 1,
          target_subfolder: '2026/Trips',
          folder_template: '',
        }),
      ),
    );
  });

  it('imports a browser-selected local SD card folder with dedup, streaming upload, and Batch Develop finalize', async () => {
    vi.spyOn(studioApi, 'listImportVolumes').mockResolvedValue({ volumes: [] });
    vi.spyOn(studioApi, 'listEditPresets').mockResolvedValue(PRESETS);
    vi.spyOn(foldersApi, 'getFolderTree').mockResolvedValue({ libraries: [] });

    const checkDupSpy = vi
      .spyOn(studioApi, 'checkLocalImportDuplicates')
      .mockResolvedValue({
        duplicates: {
          'EOS_DIGITAL/DCIM/IMG_0002.JPG': {
            existing_asset_id: 77,
            existing_rel_path: '2026/IMG_0002.JPG',
          },
        },
      });
    const uploadSpy = vi
      .spyOn(studioApi, 'uploadLocalImportFile')
      .mockResolvedValueOnce({
        status: 'imported',
        asset_id: 501,
        existing_rel_path: null,
        target_rel_path: '2026/2026-12-31 NYE/IMG_0001.CR3',
        target_folder: '2026/2026-12-31 NYE',
        byte_size: 16,
        is_raw: true,
        iso: 6400,
        media_type: 'photo',
      })
      .mockResolvedValueOnce({
        status: 'imported',
        asset_id: 502,
        existing_rel_path: null,
        target_rel_path: '2026/2026-12-31 NYE/IMG_0001.JPG',
        target_folder: '2026/2026-12-31 NYE',
        byte_size: 12,
        is_raw: false,
        iso: 6400,
        media_type: 'photo',
      });
    const finalizeSpy = vi.spyOn(studioApi, 'finalizeLocalImport').mockResolvedValue({
      preset_applied_count: 2,
      horizon_adjusted_count: 1,
      denoise_queued_count: 1,
      processed_count: 2,
    });

    const onOpenImportedFolder = vi.fn();
    render(
      <CardImportModal
        open={true}
        onClose={vi.fn()}
        libraries={LIBRARIES}
        onOpenImportedFolder={onOpenImportedFolder}
      />,
    );

    const makeCardFile = (name: string, relPath: string, bytes: string) => {
      const f = new File([bytes], name, { lastModified: Date.UTC(2026, 11, 31, 20, 0, 0) });
      Object.defineProperty(f, 'webkitRelativePath', { value: relPath });
      return f;
    };

    const rawFile = makeCardFile('IMG_0001.CR3', 'EOS_DIGITAL/DCIM/IMG_0001.CR3', 'raw-bytes-123456');
    const jpgFile = makeCardFile('IMG_0001.JPG', 'EOS_DIGITAL/DCIM/IMG_0001.JPG', 'jpg-bytes-12');
    const dupFile = makeCardFile('IMG_0002.JPG', 'EOS_DIGITAL/DCIM/IMG_0002.JPG', 'dup-jpg-file');
    const junkFile = makeCardFile('._IMG_0001.CR3', 'EOS_DIGITAL/DCIM/._IMG_0001.CR3', 'junk');

    const input = screen.getByTestId('card-import-local-folder-input');
    fireEvent.change(input, {
      target: { files: [rawFile, jpgFile, dupFile, junkFile] },
    });

    const preview = await screen.findByTestId('card-import-scan-preview');
    expect(checkDupSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('card-import-local-badge')).toHaveTextContent('EOS_DIGITAL');
    expect(preview).toHaveTextContent('1 RAW');
    expect(preview).toHaveTextContent('2 JPEG');
    expect(screen.getByTestId('card-import-pair-count')).toHaveTextContent('1 RAW+JPEG pairs');
    expect(preview).toHaveTextContent('Skip already imported duplicates (1)');

    // Enable House Style + RAW AI Denoise and upload
    fireEvent.change(screen.getByTestId('card-import-shoot-name'), {
      target: { value: 'NYE' },
    });
    fireEvent.change(screen.getByTestId('card-import-preset-select'), {
      target: { value: 'house_style' },
    });
    fireEvent.click(screen.getByTestId('card-import-ai-denoise'));

    const execBtn = screen.getByTestId('card-import-execute-btn');
    expect(execBtn).toHaveTextContent('Import 2 Files');
    fireEvent.click(execBtn);

    const summary = await screen.findByTestId('card-import-summary');
    expect(uploadSpy).toHaveBeenCalledTimes(2);
    expect(finalizeSpy).toHaveBeenCalledWith({
      asset_ids: [501, 502],
      preset_id: null,
      apply_house_style: true,
      auto_enhance: false,
      auto_lens_optics: true,
      auto_horizon: false,
      enqueue_ai_denoise: true,
      min_denoise_iso: 1600,
    });
    expect(summary).toHaveTextContent('Import Complete — 2 Files Imported');
    expect(screen.getByTestId('card-import-summary-denoise')).toHaveTextContent('1');

    fireEvent.click(screen.getByTestId('card-import-open-folder-btn'));
    expect(onOpenImportedFolder).toHaveBeenCalledWith(1, '2026/2026-12-31 NYE');
  });
});
