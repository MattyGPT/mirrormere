import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Aperture,
  Camera,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Compass,
  FolderOpen,
  FolderSearch,
  HardDrive,
  Image,
  Laptop,
  Loader2,
  Plus,
  RefreshCw,
  Sliders,
  Sparkles,
  Upload,
  Video,
  Wand2,
  X,
} from 'lucide-react';
import { foldersApi, type FolderNode, type LibraryFolderRoot } from '../api/folders';
import { studioApi } from '../api/studio';
import type {
  EditPresetOut,
  Library,
  LocalDupHit,
  RemovableVolumeOut,
  SdDateGroupOut,
  SdImportExecuteResponse,
  SdImportScanResponse,
  SdRawJpegPairOut,
  SdScannedFileOut,
} from '../api/types';
import { FolderPickerModal } from './FolderPickerModal';
import { LibraryFolderPickerModal } from './LibraryFolderPickerModal';

export interface CardImportModalProps {
  open: boolean;
  onClose: () => void;
  libraries: Library[];
  onImportComplete?: (result: SdImportExecuteResponse) => void;
  onOpenImportedFolder?: (libraryId: number, folderPath: string) => void;
  onOpenSettings?: (tab?: number | string) => void;
}

const FOLDER_TEMPLATES: Array<{ value: string; label: string; example: string }> = [
  {
    value: '{YYYY}/{MM}/{YYYY}-{MM}-{DD}',
    label: '{YYYY}/{MM}/{YYYY}-{MM}-{DD}',
    example: 'Year / Month / Date',
  },
  {
    value: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}',
    label: '{YYYY}/{YYYY}-{MM}-{DD} {Shoot}',
    example: 'Year / Date + Shoot Name',
  },
  {
    value: '{YYYY}/{Shoot}',
    label: '{YYYY}/{Shoot}',
    example: 'Year / Shoot Name',
  },
  {
    value: '',
    label: 'Direct (no extra date subfolders)',
    example: 'File directly into target library or subfolder',
  },
];

const RAW_EXTS = new Set([
  '.dng',
  '.cr2',
  '.cr3',
  '.nef',
  '.nrw',
  '.arw',
  '.sr2',
  '.srf',
  '.raf',
  '.orf',
  '.rw2',
  '.pef',
  '.srw',
  '.3fr',
  '.iiq',
  '.x3f',
  '.erf',
  '.mrw',
]);

const PHOTO_EXTS = new Set([
  '.jpg',
  '.jpeg',
  '.png',
  '.webp',
  '.heic',
  '.heif',
  '.tif',
  '.tiff',
  '.avif',
  '.bmp',
  '.gif',
  ...RAW_EXTS,
]);

const VIDEO_EXTS = new Set([
  '.mp4',
  '.mov',
  '.m4v',
  '.avi',
  '.mkv',
  '.webm',
  '.mts',
  '.m2ts',
  '.3gp',
  '.mpg',
  '.mpeg',
]);

const JPEG_EXTS = new Set(['.jpg', '.jpeg']);

const IGNORED_FILENAMES = new Set(['.ds_store', 'thumbs.db', 'desktop.ini']);

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val >= 10 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`;
}

function normalizeSubfolder(raw: string): string {
  return raw
    .trim()
    .replace(/\\/g, '/')
    .replace(/^\/+|\/+$/g, '')
    .split('/')
    .filter((seg) => seg && seg !== '.' && seg !== '..')
    .join('/');
}

function renderTemplatePreview(
  targetSubfolder: string,
  template: string,
  dateStr: string,
  shootName: string,
): string {
  const base = normalizeSubfolder(targetSubfolder);
  const trimmedTpl = template.trim();
  if (!trimmedTpl) {
    return base;
  }
  const safeDate = /^\d{4}-\d{2}-\d{2}$/.test(dateStr) ? dateStr : '2026-10-14';
  const [yyyy, mm, dd] = safeDate.split('-');
  const cleanShoot = shootName.trim() || 'Camera Shoot';
  const renderedTpl = trimmedTpl
    .replace(/\{YYYY\}/g, yyyy ?? '2026')
    .replace(/\{MM\}/g, mm ?? '10')
    .replace(/\{DD\}/g, dd ?? '14')
    .replace(/\{Shoot\}/g, cleanShoot)
    .replace(/\s+\//g, '/')
    .replace(/\/+/g, '/')
    .replace(/^\/+|\/+$/g, '')
    .trim();
  if (!base) return renderedTpl;
  if (!renderedTpl) return base;
  return `${base}/${renderedTpl}`;
}

function deriveImportedFolderFromResult(
  result: SdImportExecuteResponse,
  fallbackPath: string,
): string {
  for (const item of result.items ?? []) {
    const dir = item.target_dir ?? item.folder_path ?? item.dir_path ?? item.target_folder;
    if (typeof dir === 'string' && dir.trim()) {
      return dir.trim().replace(/^\/+|\/+$/g, '');
    }
    const rel = item.target_rel_path ?? item.dest_rel_path ?? item.rel_path;
    if (typeof rel === 'string' && rel.includes('/')) {
      return rel.slice(0, rel.lastIndexOf('/')).replace(/^\/+|\/+$/g, '');
    }
  }
  return fallbackPath;
}

function flattenFolderNodes(nodes: FolderNode[], acc: string[] = []): string[] {
  for (const node of nodes) {
    if (node.path) acc.push(node.path);
    if (node.children && node.children.length > 0) {
      flattenFolderNodes(node.children, acc);
    }
  }
  return acc;
}

function inferShootDateFromLocalFile(file: File): { date: string; iso: string } {
  const filename = file.name || '';
  const match = /(?:^|[^0-9])(19\d{2}|20\d{2})[-_]?([01]\d)[-_]?([0-3]\d)(?:[^0-9]|$)/.exec(
    filename,
  );
  if (match) {
    const y = Number(match[1]);
    const m = Number(match[2]);
    const d = Number(match[3]);
    if (y >= 1970 && y <= 2100 && m >= 1 && m <= 12 && d >= 1 && d <= 31) {
      const dateStr = `${String(y).padStart(4, '0')}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
      return { date: dateStr, iso: `${dateStr}T12:00:00Z` };
    }
  }
  const dt = new Date(file.lastModified && file.lastModified > 0 ? file.lastModified : Date.now());
  const y = dt.getFullYear();
  const m = String(dt.getMonth() + 1).padStart(2, '0');
  const d = String(dt.getDate()).padStart(2, '0');
  return { date: `${y}-${m}-${d}`, iso: dt.toISOString() };
}

function getFileRelPath(file: File): string {
  const withRel = file as File & { webkitRelativePath?: string };
  const raw = (withRel.webkitRelativePath || file.name || '').replace(/\\/g, '/').replace(/^\/+/, '');
  return raw || file.name;
}

function isIgnoredLocalPath(relPath: string, filename: string): boolean {
  const lowerName = filename.toLowerCase();
  if (!lowerName || lowerName.startsWith('._') || IGNORED_FILENAMES.has(lowerName)) {
    return true;
  }
  const segments = relPath.split('/');
  for (const seg of segments) {
    const ls = seg.toLowerCase();
    if (ls === '__macosx' || ls.startsWith('.trash') || ls === '$recycle.bin') {
      return true;
    }
  }
  return false;
}

function getFileExt(filename: string): string {
  const idx = filename.lastIndexOf('.');
  if (idx <= 0 || idx === filename.length - 1) return '';
  return filename.slice(idx).toLowerCase();
}

function getFileStem(filename: string): string {
  const idx = filename.lastIndexOf('.');
  if (idx <= 0) return filename;
  return filename.slice(0, idx);
}

interface UploadProgressState {
  current: number;
  total: number;
  filename: string;
  phase: 'uploading' | 'finalizing';
}

export function CardImportModal({
  open,
  onClose,
  libraries,
  onImportComplete,
  onOpenImportedFolder,
  onOpenSettings,
}: CardImportModalProps) {
  const [volumes, setVolumes] = useState<RemovableVolumeOut[]>([]);
  const [loadingVolumes, setLoadingVolumes] = useState(false);
  const [volumesError, setVolumesError] = useState<string | null>(null);

  const [sourceMode, setSourceMode] = useState<'server' | 'local'>('server');
  const [sourceDir, setSourceDir] = useState('');
  const [includeVideos, setIncludeVideos] = useState(true);

  // Local browser SD card / folder selection
  const localFolderInputRef = useRef<HTMLInputElement | null>(null);
  const localFilesInputRef = useRef<HTMLInputElement | null>(null);
  const [localPickedFiles, setLocalPickedFiles] = useState<File[]>([]);
  const [localSourceLabel, setLocalSourceLabel] = useState('');
  const [localFileMap, setLocalFileMap] = useState<Map<string, File>>(() => new Map());

  const [scanning, setScanning] = useState(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [scanResult, setScanResult] = useState<SdImportScanResponse | null>(null);
  const [expandedDates, setExpandedDates] = useState<Set<string>>(() => new Set());
  const [selectedPaths, setSelectedPaths] = useState<Set<string>>(() => new Set());
  const [skipDuplicates, setSkipDuplicates] = useState(true);

  // Server folder browser & Target library subfolder picker
  const [serverBrowseOpen, setServerBrowseOpen] = useState(false);
  const [subfolderPickerOpen, setSubfolderPickerOpen] = useState(false);
  const [folderTreeLibs, setFolderTreeLibs] = useState<LibraryFolderRoot[]>([]);

  // Target & naming — show ALL libraries (Main + Inbox), defaulting to first Main
  const mainLibraries = useMemo(
    () => libraries.filter((l) => l.role !== 'inbox' && !l.is_inbox),
    [libraries],
  );
  const inboxLibraries = useMemo(
    () => libraries.filter((l) => l.role === 'inbox' || Boolean(l.is_inbox)),
    [libraries],
  );

  const [targetLibraryId, setTargetLibraryId] = useState<number>(0);
  const [targetSubfolder, setTargetSubfolder] = useState('');
  const [folderTemplate, setFolderTemplate] = useState<string>(FOLDER_TEMPLATES[1]!.value);
  const [shootName, setShootName] = useState('');
  const [normalizeFilenames, setNormalizeFilenames] = useState(false);

  // Batch Develop on Import
  const [presets, setPresets] = useState<EditPresetOut[]>([]);
  const [presetSelection, setPresetSelection] = useState<string>('none');
  const [autoLensOptics, setAutoLensOptics] = useState(true);
  const [autoEnhance, setAutoEnhance] = useState(false);
  const [autoHorizon, setAutoHorizon] = useState(false);
  const [enqueueAiDenoise, setEnqueueAiDenoise] = useState(false);
  const [minDenoiseIso, setMinDenoiseIso] = useState(1600);

  // Execution state
  const [importing, setImporting] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<UploadProgressState | null>(null);
  const [importError, setImportError] = useState<string | null>(null);
  const [importResult, setImportResult] = useState<SdImportExecuteResponse | null>(null);

  const houseStylePreset = useMemo(
    () => presets.find((p) => p.is_house_style) ?? null,
    [presets],
  );

  // Attach webkitdirectory / directory attributes imperatively so React & TS stay cleanly typed
  useEffect(() => {
    const input = localFolderInputRef.current;
    if (!input) return;
    input.setAttribute('webkitdirectory', '');
    input.setAttribute('directory', '');
  }, [open, importResult]);

  const loadVolumes = useCallback(async () => {
    setLoadingVolumes(true);
    setVolumesError(null);
    try {
      const res = await studioApi.listImportVolumes();
      setVolumes(res.volumes ?? []);
    } catch (err) {
      setVolumesError(
        err instanceof Error ? err.message : 'Could not detect removable volumes.',
      );
    } finally {
      setLoadingVolumes(false);
    }
  }, []);

  const loadPresets = useCallback(async () => {
    try {
      const list = await studioApi.listEditPresets();
      setPresets(list ?? []);
    } catch {
      setPresets([]);
    }
  }, []);

  const loadFolderTree = useCallback(async () => {
    try {
      const tree = await foldersApi.getFolderTree();
      setFolderTreeLibs(tree.libraries ?? []);
    } catch {
      setFolderTreeLibs([]);
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    setImportResult(null);
    setImportError(null);
    setScanError(null);
    setUploadProgress(null);
    if (libraries.length > 0) {
      const defaultLib = mainLibraries[0] ?? libraries[0]!;
      setTargetLibraryId((prev) =>
        libraries.some((l) => l.id === prev) ? prev : defaultLib.id,
      );
    }
    void loadVolumes();
    void loadPresets();
    void loadFolderTree();
  }, [open, loadVolumes, loadPresets, loadFolderTree, libraries, mainLibraries]);

  // Close on Escape (unless mid-import or a nested picker modal is open)
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !importing && !serverBrowseOpen && !subfolderPickerOpen) {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [open, importing, serverBrowseOpen, subfolderPickerOpen, onClose]);

  const applyScanSelectionDefaults = useCallback((res: SdImportScanResponse) => {
    const initialSelected = new Set<string>();
    for (const f of res.files ?? []) {
      if (!f.already_imported) {
        initialSelected.add(f.rel_path);
      }
    }
    if (initialSelected.size === 0 && (res.files ?? []).length > 0) {
      for (const f of res.files) {
        initialSelected.add(f.rel_path);
      }
    }
    setSelectedPaths(initialSelected);
    if (res.date_groups && res.date_groups.length > 0) {
      setExpandedDates(new Set([res.date_groups[0]!.date]));
    } else {
      setExpandedDates(new Set());
    }
  }, []);

  const runLocalScan = useCallback(
    async (rawFiles: File[], label: string, withVideos: boolean) => {
      setSourceMode('local');
      setLocalPickedFiles(rawFiles);
      setLocalSourceLabel(label);
      setScanning(true);
      setScanError(null);
      setImportResult(null);
      setImportError(null);

      try {
        const fileMap = new Map<string, File>();
        const candidates: Array<{
          file: File;
          rel_path: string;
          filename: string;
          stem: string;
          ext: string;
          is_raw: boolean;
          media_type: 'photo' | 'video';
          shoot_date: string;
          captured_at_utc: string;
        }> = [];

        const seenRel = new Set<string>();
        for (const file of rawFiles) {
          let rel = getFileRelPath(file);
          const filename = file.name || rel.split('/').pop() || '';
          if (isIgnoredLocalPath(rel, filename)) continue;
          const ext = getFileExt(filename);
          const isVideo = VIDEO_EXTS.has(ext);
          const isPhoto = PHOTO_EXTS.has(ext);
          if (!isPhoto && !(withVideos && isVideo)) continue;

          // Ensure unique rel_path even if multiple files share the same basename
          if (seenRel.has(rel)) {
            let idx = 2;
            const stem = getFileStem(rel);
            while (seenRel.has(`${stem}_${idx}${ext}`)) idx += 1;
            rel = `${stem}_${idx}${ext}`;
          }
          seenRel.add(rel);
          fileMap.set(rel, file);

          const { date, iso } = inferShootDateFromLocalFile(file);
          candidates.push({
            file,
            rel_path: rel,
            filename,
            stem: getFileStem(filename),
            ext: ext.toUpperCase(),
            is_raw: RAW_EXTS.has(ext),
            media_type: isVideo ? 'video' : 'photo',
            shoot_date: date,
            captured_at_utc: iso,
          });
        }

        // Batch duplicate check against catalog (chunked up to 4000 per request)
        const dupMap: Record<string, LocalDupHit> = {};
        if (candidates.length > 0) {
          try {
            const CHUNK = 4000;
            for (let i = 0; i < candidates.length; i += CHUNK) {
              const slice = candidates.slice(i, i + CHUNK);
              const res = await studioApi.checkLocalImportDuplicates({
                items: slice.map((c) => ({
                  rel_path: c.rel_path,
                  filename: c.filename,
                  file_size: c.file.size,
                })),
              });
              Object.assign(dupMap, res.duplicates ?? {});
            }
          } catch {
            // Non-fatal: server will still enforce exact hash dedup during upload
          }
        }

        // Build scanned file entries & detect RAW+JPEG pairs within same directory
        const byDirStem = new Map<string, { raw?: SdScannedFileOut; jpeg?: SdScannedFileOut }>();
        const scannedFiles: SdScannedFileOut[] = [];
        let rawCount = 0;
        let jpegCount = 0;
        let videoCount = 0;
        let totalBytes = 0;
        let newBytes = 0;
        let newFiles = 0;
        let duplicateFiles = 0;

        for (const c of candidates) {
          const hit = dupMap[c.rel_path];
          const alreadyImported = Boolean(hit);
          if (alreadyImported) {
            duplicateFiles += 1;
          } else {
            newFiles += 1;
            newBytes += c.file.size;
          }
          totalBytes += c.file.size;

          const lowerExt = c.ext.toLowerCase();
          if (c.media_type === 'video') videoCount += 1;
          else if (c.is_raw) rawCount += 1;
          else if (JPEG_EXTS.has(lowerExt)) jpegCount += 1;

          const entry: SdScannedFileOut = {
            rel_path: c.rel_path,
            filename: c.filename,
            stem: c.stem,
            ext: c.ext,
            media_type: c.media_type,
            is_raw: c.is_raw,
            file_size: c.file.size,
            mtime_ns: (c.file.lastModified || 0) * 1_000_000,
            quick_hash_64: 0,
            captured_at_utc: c.captured_at_utc,
            shoot_date: c.shoot_date,
            camera_make: null,
            camera_model: null,
            iso: null,
            already_imported: alreadyImported,
            existing_asset_id: hit?.existing_asset_id ?? null,
            existing_rel_path: hit?.existing_rel_path ?? null,
            pair_rel_path: null,
          };
          scannedFiles.push(entry);

          const dirPart = c.rel_path.includes('/')
            ? c.rel_path.slice(0, c.rel_path.lastIndexOf('/'))
            : '';
          const pairKey = `${dirPart.toLowerCase()}::${c.stem.toLowerCase()}`;
          const bucket = byDirStem.get(pairKey) ?? {};
          if (c.is_raw && !bucket.raw) bucket.raw = entry;
          if (JPEG_EXTS.has(lowerExt) && !bucket.jpeg) bucket.jpeg = entry;
          byDirStem.set(pairKey, bucket);
        }

        const rawJpegPairs: SdRawJpegPairOut[] = [];
        for (const bucket of byDirStem.values()) {
          if (bucket.raw && bucket.jpeg) {
            bucket.raw.pair_rel_path = bucket.jpeg.rel_path;
            bucket.jpeg.pair_rel_path = bucket.raw.rel_path;
            rawJpegPairs.push({
              raw_rel_path: bucket.raw.rel_path,
              jpeg_rel_path: bucket.jpeg.rel_path,
              stem: bucket.raw.stem,
            });
          }
        }

        // Group by shoot_date descending
        const groupMap = new Map<string, SdDateGroupOut>();
        for (const f of scannedFiles) {
          let g = groupMap.get(f.shoot_date);
          if (!g) {
            g = {
              date: f.shoot_date,
              file_count: 0,
              new_count: 0,
              duplicate_count: 0,
              total_bytes: 0,
              files: [],
            };
            groupMap.set(f.shoot_date, g);
          }
          g.file_count += 1;
          if (f.already_imported) g.duplicate_count += 1;
          else g.new_count += 1;
          g.total_bytes += f.file_size;
          g.files.push(f);
        }
        const dateGroups = Array.from(groupMap.values()).sort((a, b) =>
          b.date.localeCompare(a.date),
        );

        const syntheticRes: SdImportScanResponse = {
          source_dir: `local://${label || 'This Computer'}`,
          total_files: scannedFiles.length,
          new_files: newFiles,
          duplicate_files: duplicateFiles,
          raw_count: rawCount,
          jpeg_count: jpegCount,
          video_count: videoCount,
          raw_jpeg_pair_count: rawJpegPairs.length,
          total_bytes: totalBytes,
          new_bytes: newBytes,
          date_groups: dateGroups,
          raw_jpeg_pairs: rawJpegPairs,
          files: scannedFiles,
        };

        setLocalFileMap(fileMap);
        setScanResult(syntheticRes);
        applyScanSelectionDefaults(syntheticRes);
      } catch (err) {
        setScanResult(null);
        setScanError(
          err instanceof Error ? err.message : 'Failed to inspect selected local files.',
        );
      } finally {
        setScanning(false);
      }
    },
    [applyScanSelectionDefaults],
  );

  const handleLocalInputPicked = (fileList: FileList | null, fromDirectory: boolean) => {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList);
    let label = `${files.length} selected ${files.length === 1 ? 'file' : 'files'}`;
    if (fromDirectory) {
      const firstRel = getFileRelPath(files[0]!);
      const topDir = firstRel.includes('/') ? firstRel.split('/')[0] : '';
      if (topDir) label = topDir;
    }
    void runLocalScan(files, label, includeVideos);
  };

  const runScan = useCallback(
    async (dirToScan: string, withVideos: boolean = includeVideos) => {
      const trimmed = dirToScan.trim();
      if (!trimmed) return;
      setSourceMode('server');
      setLocalPickedFiles([]);
      setLocalFileMap(new Map());
      setLocalSourceLabel('');
      setSourceDir(trimmed);
      setScanning(true);
      setScanError(null);
      setImportResult(null);
      setImportError(null);
      try {
        const res = await studioApi.scanImportSource({
          source_dir: trimmed,
          include_videos: withVideos,
        });
        setScanResult(res);
        applyScanSelectionDefaults(res);
      } catch (err) {
        setScanResult(null);
        setScanError(err instanceof Error ? err.message : 'Failed to scan source directory.');
      } finally {
        setScanning(false);
      }
    },
    [includeVideos, applyScanSelectionDefaults],
  );

  const handleToggleIncludeVideos = (checked: boolean) => {
    setIncludeVideos(checked);
    if (sourceMode === 'local' && localPickedFiles.length > 0) {
      void runLocalScan(localPickedFiles, localSourceLabel, checked);
    }
  };

  const toggleDateExpanded = (date: string) => {
    setExpandedDates((prev) => {
      const next = new Set(prev);
      if (next.has(date)) next.delete(date);
      else next.add(date);
      return next;
    });
  };

  const toggleFileSelected = (relPath: string) => {
    setSelectedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(relPath)) next.delete(relPath);
      else next.add(relPath);
      return next;
    });
  };

  const toggleDateGroupSelected = (
    files: Array<{ rel_path: string; already_imported: boolean }>,
  ) => {
    const eligible = skipDuplicates
      ? files.filter((f) => !f.already_imported)
      : files;
    const paths = eligible.map((f) => f.rel_path);
    if (paths.length === 0) return;
    setSelectedPaths((prev) => {
      const allSelected = paths.every((p) => prev.has(p));
      const next = new Set(prev);
      if (allSelected) {
        for (const p of paths) next.delete(p);
      } else {
        for (const p of paths) next.add(p);
      }
      return next;
    });
  };

  const filesToImport = useMemo(() => {
    if (!scanResult) return [];
    return (scanResult.files ?? []).filter((f) => {
      if (!selectedPaths.has(f.rel_path)) return false;
      if (skipDuplicates && f.already_imported) return false;
      return true;
    });
  }, [scanResult, selectedPaths, skipDuplicates]);

  const previewDate = scanResult?.date_groups?.[0]?.date ?? '2026-10-14';
  const renderedFolderPreview = useMemo(
    () => renderTemplatePreview(targetSubfolder, folderTemplate, previewDate, shootName),
    [targetSubfolder, folderTemplate, previewDate, shootName],
  );

  const existingFoldersForTargetLib = useMemo(() => {
    const root = folderTreeLibs.find((l) => l.library_id === targetLibraryId);
    if (!root) return [];
    return flattenFolderNodes(root.children ?? []);
  }, [folderTreeLibs, targetLibraryId]);

  const handleExecuteImport = async () => {
    if (!scanResult || targetLibraryId <= 0 || filesToImport.length === 0 || importing) {
      return;
    }
    setImporting(true);
    setImportError(null);
    setUploadProgress(null);

    const applyHouseStyle = presetSelection === 'house_style';
    const selectedPresetId = presetSelection.startsWith('preset:')
      ? Number(presetSelection.slice('preset:'.length))
      : null;
    const cleanSubfolder = normalizeSubfolder(targetSubfolder);

    try {
      if (sourceMode === 'local') {
        const importedAssetIds: number[] = [];
        const items: Array<Record<string, unknown>> = [];
        const errors: Array<Record<string, string>> = [];
        let importedCount = 0;
        let skippedDupCount = 0;
        let bytesCopied = 0;

        for (let i = 0; i < filesToImport.length; i += 1) {
          const entry = filesToImport[i]!;
          const fileObj = localFileMap.get(entry.rel_path);
          if (!fileObj) {
            errors.push({ rel_path: entry.rel_path, error: 'Local file handle unavailable' });
            continue;
          }
          setUploadProgress({
            current: i + 1,
            total: filesToImport.length,
            filename: entry.filename,
            phase: 'uploading',
          });
          try {
            const up = await studioApi.uploadLocalImportFile({
              file: fileObj,
              target_library_id: targetLibraryId,
              target_subfolder: cleanSubfolder,
              folder_template: folderTemplate,
              shoot_name: shootName.trim(),
              normalize_filenames: normalizeFilenames,
              last_modified_ms: fileObj.lastModified || undefined,
              skip_duplicates: skipDuplicates,
              enqueue_downstream: true,
            });
            if (up.status === 'skipped_duplicate') {
              skippedDupCount += 1;
            } else {
              importedCount += 1;
              bytesCopied += up.byte_size || fileObj.size;
              if (typeof up.asset_id === 'number') {
                importedAssetIds.push(up.asset_id);
              }
              items.push({
                asset_id: up.asset_id,
                target_rel_path: up.target_rel_path,
                target_folder: up.target_folder,
              });
            }
          } catch (err) {
            errors.push({
              rel_path: entry.rel_path,
              error: err instanceof Error ? err.message : 'Upload failed',
            });
          }
        }

        let presetAppliedCount = 0;
        let autoEnhancedCount = 0;
        let opticsAppliedCount = 0;
        let horizonAdjustedCount = 0;
        let denoiseQueuedCount = 0;

        const needsBatchDevelop =
          applyHouseStyle ||
          selectedPresetId !== null ||
          autoEnhance ||
          autoLensOptics ||
          autoHorizon ||
          enqueueAiDenoise;

        if (importedAssetIds.length > 0 && needsBatchDevelop) {
          setUploadProgress({
            current: filesToImport.length,
            total: filesToImport.length,
            filename: '',
            phase: 'finalizing',
          });
          try {
            const fin = await studioApi.finalizeLocalImport({
              asset_ids: importedAssetIds,
              preset_id: selectedPresetId,
              apply_house_style: applyHouseStyle,
              auto_enhance: autoEnhance,
              auto_lens_optics: autoLensOptics,
              auto_horizon: autoHorizon,
              enqueue_ai_denoise: enqueueAiDenoise,
              min_denoise_iso: enqueueAiDenoise ? minDenoiseIso : undefined,
            });
            presetAppliedCount = fin.preset_applied_count;
            autoEnhancedCount = fin.auto_enhanced_count ?? 0;
            opticsAppliedCount = fin.optics_applied_count ?? 0;
            horizonAdjustedCount = fin.horizon_adjusted_count;
            denoiseQueuedCount = fin.denoise_queued_count;
          } catch (err) {
            errors.push({
              rel_path: 'Batch Develop',
              error: err instanceof Error ? err.message : 'Batch Develop post-processing failed',
            });
          }
        }

        const result: SdImportExecuteResponse = {
          import_id: `local-${Date.now()}`,
          source_dir: scanResult.source_dir,
          target_library_id: targetLibraryId,
          imported_count: importedCount,
          skipped_duplicate_count: skippedDupCount,
          failed_count: errors.length,
          preset_applied_count: presetAppliedCount,
          auto_enhanced_count: autoEnhancedCount,
          optics_applied_count: opticsAppliedCount,
          horizon_adjusted_count: horizonAdjustedCount,
          denoise_queued_count: denoiseQueuedCount,
          bytes_copied: bytesCopied,
          imported_asset_ids: importedAssetIds,
          items,
          errors,
        };
        setImportResult(result);
        onImportComplete?.(result);
      } else {
        const result = await studioApi.executeCardImport({
          source_dir: scanResult.source_dir,
          target_library_id: targetLibraryId,
          selected_rel_paths: filesToImport.map((f) => f.rel_path),
          skip_duplicates: skipDuplicates,
          ...(cleanSubfolder ? { target_subfolder: cleanSubfolder } : {}),
          folder_template: folderTemplate,
          shoot_name: shootName.trim(),
          normalize_filenames: normalizeFilenames,
          include_videos: includeVideos,
          apply_house_style: applyHouseStyle,
          preset_id: selectedPresetId,
          auto_enhance: autoEnhance,
          auto_lens_optics: autoLensOptics,
          auto_horizon: autoHorizon,
          enqueue_ai_denoise: enqueueAiDenoise,
          min_denoise_iso: enqueueAiDenoise ? minDenoiseIso : undefined,
          enqueue_downstream: true,
        });
        setImportResult(result);
        onImportComplete?.(result);
      }
    } catch (err) {
      setImportError(err instanceof Error ? err.message : 'Card import failed.');
    } finally {
      setImporting(false);
      setUploadProgress(null);
    }
  };

  if (!open) return null;

  const targetLib = libraries.find((l) => l.id === targetLibraryId) ?? null;
  const targetLibName = targetLib?.name ?? 'Library';
  const importedFolderPath = importResult
    ? deriveImportedFolderFromResult(importResult, renderedFolderPreview)
    : renderedFolderPreview;

  return (
    <>
      <div
        className="fixed inset-0 z-[55] flex items-center justify-center bg-black/75 p-4"
        role="dialog"
        aria-modal="true"
        aria-label="Import from SD Card or Camera"
        data-testid="card-import-modal"
        onClick={() => {
          if (!importing) onClose();
        }}
      >
        <div
          className="w-full max-w-4xl max-h-[90vh] border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius flex flex-col overflow-hidden text-xs text-[var(--mm-fg)]"
          onClick={(e) => e.stopPropagation()}
        >
          {/* Header */}
          <header className="shrink-0 px-5 py-3.5 border-b border-[var(--mm-border)] flex items-center justify-between gap-3">
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="w-8 h-8 rounded-lg border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 flex items-center justify-center text-[var(--mm-accent)] shrink-0">
                <Camera className="w-4 h-4" />
              </div>
              <div className="min-w-0">
                <h2 className="text-sm font-semibold text-[var(--mm-fg)]">
                  SD Card &amp; Camera Shoot Importer
                </h2>
                <p className="text-[11px] text-[var(--mm-fg-muted)]">
                  Import from an SD card plugged into this computer or directly on Homelab — with duplicate detection &amp; Batch Develop
                </p>
              </div>
            </div>

            <button
              type="button"
              disabled={importing}
              onClick={onClose}
              aria-label="Close SD Card Importer"
              className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-40"
            >
              <X className="w-4 h-4" />
            </button>
          </header>

          {/* Body */}
          {importResult ? (
            /* Summary Screen */
            <div
              data-testid="card-import-summary"
              className="flex-1 overflow-y-auto p-6 flex flex-col items-center justify-center text-center space-y-5"
            >
              <div className="w-12 h-12 rounded-full border border-emerald-500/45 bg-emerald-500/15 flex items-center justify-center text-emerald-400">
                <CheckCircle2 className="w-6 h-6" />
              </div>
              <div className="space-y-1">
                <h3 className="text-base font-semibold text-[var(--mm-fg)]">
                  Import Complete — {importResult.imported_count}{' '}
                  {importResult.imported_count === 1 ? 'File' : 'Files'} Imported
                </h3>
                <p className="text-xs text-[var(--mm-fg-muted)]">
                  {sourceMode === 'local' ? 'Uploaded' : 'Copied'}{' '}
                  {formatBytes(importResult.bytes_copied)} into{' '}
                  <strong className="text-[var(--mm-fg)]">{targetLibName}</strong>
                  {importedFolderPath ? ` / ${importedFolderPath}` : ''}.
                </p>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 w-full max-w-2xl text-left">
                <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                  <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">Imported</div>
                  <div
                    data-testid="card-import-summary-imported"
                    className="text-lg font-semibold font-mono-tabular text-emerald-400"
                  >
                    {importResult.imported_count}
                  </div>
                </div>
                <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                  <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    Skipped Duplicates
                  </div>
                  <div
                    data-testid="card-import-summary-skipped"
                    className="text-lg font-semibold font-mono-tabular text-[var(--mm-fg)]"
                  >
                    {importResult.skipped_duplicate_count}
                  </div>
                </div>
                <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                  <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    Auto / Optics / Horizon
                  </div>
                  <div
                    data-testid="card-import-summary-develop"
                    className="text-lg font-semibold font-mono-tabular text-[var(--mm-accent)]"
                  >
                    {importResult.auto_enhanced_count ?? importResult.preset_applied_count} /{' '}
                    {importResult.optics_applied_count ?? 0} / {importResult.horizon_adjusted_count}
                  </div>
                </div>
                <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                  <div className="text-[10px] uppercase text-[var(--mm-fg-muted)]">
                    AI Denoise Queued
                  </div>
                  <div
                    data-testid="card-import-summary-denoise"
                    className="text-lg font-semibold font-mono-tabular text-purple-300"
                  >
                    {importResult.denoise_queued_count}
                  </div>
                </div>
              </div>

              {importResult.failed_count > 0 && (
                <div className="w-full max-w-2xl p-3 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-left text-[var(--mm-danger)] mm-radius space-y-1">
                  <div className="font-semibold">
                    {importResult.failed_count} file(s) could not be imported:
                  </div>
                  {importResult.errors.slice(0, 5).map((errObj, idx) => (
                    <div key={idx} className="text-[11px] font-mono-tabular">
                      {errObj.rel_path ?? errObj.file ?? 'File'}:{' '}
                      {errObj.error ?? JSON.stringify(errObj)}
                    </div>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-center gap-2.5 pt-2">
                <button
                  type="button"
                  data-testid="card-import-open-folder-btn"
                  onClick={() => {
                    onOpenImportedFolder?.(importResult.target_library_id, importedFolderPath);
                    onClose();
                  }}
                  className="inline-flex items-center gap-1.5 h-9 px-4 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                >
                  <FolderOpen className="w-4 h-4" />
                  <span>Open Imported Folder</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setImportResult(null);
                    setScanResult(null);
                    setLocalPickedFiles([]);
                    setLocalFileMap(new Map());
                    setLocalSourceLabel('');
                  }}
                  className="h-9 px-3.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] mm-radius"
                >
                  Import Another Card
                </button>
                <button
                  type="button"
                  onClick={onClose}
                  className="h-9 px-3.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                >
                  Done
                </button>
              </div>
            </div>
          ) : (
            <div className="flex-1 overflow-y-auto p-5 grid grid-cols-1 lg:grid-cols-12 gap-5">
              {/* Left Column: Local Computer SD Picker + Server Volumes + Pre-Scan */}
              <div className="lg:col-span-7 space-y-4">
                {/* Improvement #1: Choose SD Card / Folder from THIS Computer */}
                <section
                  data-testid="card-import-local-section"
                  className={`p-3.5 border mm-radius space-y-2.5 transition-colors ${
                    sourceMode === 'local' && scanResult
                      ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/8'
                      : 'border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/5'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Laptop className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
                      <div>
                        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                          From This Computer (SD Card or Folder)
                        </h3>
                        <p className="text-[11px] text-[var(--mm-fg-muted)] mt-0.5">
                          Plug an SD card into this laptop/PC and select its DCIM or shoot folder to stream-upload directly to your library.
                        </p>
                      </div>
                    </div>
                  </div>

                  {/* Hidden file inputs */}
                  <input
                    ref={localFolderInputRef}
                    type="file"
                    multiple
                    data-testid="card-import-local-folder-input"
                    className="hidden"
                    onChange={(e) => {
                      handleLocalInputPicked(e.target.files, true);
                      e.target.value = '';
                    }}
                  />
                  <input
                    ref={localFilesInputRef}
                    type="file"
                    multiple
                    accept="image/*,video/*,.dng,.cr2,.cr3,.nef,.nrw,.arw,.raf,.orf,.rw2,.pef,.srw"
                    data-testid="card-import-local-files-input"
                    className="hidden"
                    onChange={(e) => {
                      handleLocalInputPicked(e.target.files, false);
                      e.target.value = '';
                    }}
                  />

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={scanning || importing}
                      data-testid="card-import-choose-local-folder"
                      onClick={() => localFolderInputRef.current?.click()}
                      className="inline-flex items-center gap-1.5 h-8 px-3 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-45 mm-radius"
                    >
                      <FolderOpen className="w-3.5 h-3.5" />
                      <span>Choose SD Card / Folder…</span>
                    </button>
                    <button
                      type="button"
                      disabled={scanning || importing}
                      data-testid="card-import-choose-local-files"
                      onClick={() => localFilesInputRef.current?.click()}
                      className="inline-flex items-center gap-1.5 h-8 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] disabled:opacity-45 mm-radius"
                    >
                      <Upload className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Pick Files…</span>
                    </button>
                    {sourceMode === 'local' && localSourceLabel && (
                      <span
                        data-testid="card-import-local-badge"
                        className="inline-flex items-center gap-1.5 px-2 py-1 text-[11px] font-mono-tabular border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
                      >
                        <span className="truncate max-w-[160px]">{localSourceLabel}</span>
                        <button
                          type="button"
                          aria-label="Clear local selection"
                          onClick={() => {
                            setSourceMode('server');
                            setLocalPickedFiles([]);
                            setLocalFileMap(new Map());
                            setLocalSourceLabel('');
                            setScanResult(null);
                          }}
                          className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </span>
                    )}
                  </div>
                </section>

                {/* Server / Homelab Detected Volumes */}
                <section className="space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                      Server / Homelab SD Cards &amp; Folders
                    </h3>
                    <button
                      type="button"
                      data-testid="card-import-refresh-volumes"
                      disabled={loadingVolumes}
                      onClick={() => void loadVolumes()}
                      className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                    >
                      <RefreshCw className={`w-3 h-3 ${loadingVolumes ? 'animate-spin' : ''}`} />
                      <span>Refresh</span>
                    </button>
                  </div>

                  {volumesError && (
                    <div className="px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius">
                      {volumesError}
                    </div>
                  )}

                  {loadingVolumes && volumes.length === 0 ? (
                    <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius flex items-center gap-2 text-[var(--mm-fg-muted)]">
                      <Loader2 className="w-3.5 h-3.5 animate-spin text-[var(--mm-accent)]" />
                      <span>Scanning removable media on server…</span>
                    </div>
                  ) : volumes.length === 0 ? (
                    <div
                      data-testid="card-import-no-volumes"
                      className="p-2.5 border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg)]/40 text-[11px] text-[var(--mm-fg-muted)] mm-radius"
                    >
                      No removable SD cards attached directly to the server. Use{' '}
                      <strong>Choose SD Card / Folder…</strong> above for a card in this computer, or browse a server path below.
                    </div>
                  ) : (
                    <div className="space-y-2" data-testid="card-import-volumes-list">
                      {volumes.map((vol) => {
                        const volPath = vol.dcim_path || vol.path;
                        const isActive =
                          sourceMode === 'server' &&
                          (sourceDir === volPath || sourceDir === vol.path);
                        const usedPct =
                          vol.total_bytes > 0
                            ? Math.min(100, Math.round((vol.used_bytes / vol.total_bytes) * 100))
                            : 0;
                        return (
                          <button
                            key={vol.path}
                            type="button"
                            data-testid={`card-import-volume-${vol.label}`}
                            onClick={() => void runScan(volPath)}
                            className={`w-full text-left p-3 border transition-colors mm-radius space-y-1.5 ${
                              isActive
                                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/10'
                                : 'border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)]/60'
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex items-center gap-2 min-w-0">
                                <HardDrive className="w-4 h-4 text-[var(--mm-accent)] shrink-0" />
                                <span className="font-semibold text-[var(--mm-fg)] truncate">
                                  {vol.label}
                                </span>
                                {vol.has_dcim && (
                                  <span className="px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wide border border-emerald-500/45 bg-emerald-500/15 text-emerald-300 mm-radius">
                                    DCIM
                                  </span>
                                )}
                              </div>
                              <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] shrink-0">
                                ~{vol.media_count_estimate.toLocaleString()} items
                              </span>
                            </div>
                            <div className="flex items-center justify-between gap-2 text-[10px] font-mono-tabular text-[var(--mm-fg-muted)]">
                              <span className="truncate">{volPath}</span>
                              <span className="shrink-0">
                                {formatBytes(vol.used_bytes)} used · {formatBytes(vol.free_bytes)} free
                              </span>
                            </div>
                            <div className="h-1.5 w-full bg-[var(--mm-bg-elevated)] rounded overflow-hidden">
                              <div
                                className="h-full bg-[var(--mm-accent)]"
                                style={{ width: `${usedPct}%` }}
                              />
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {/* Server Path Input + Improvement #4: Browse Server button */}
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      void runScan(sourceDir);
                    }}
                    className="flex flex-wrap items-center gap-2 pt-1"
                  >
                    <input
                      type="text"
                      spellCheck={false}
                      value={sourceDir}
                      onChange={(e) => setSourceDir(e.target.value)}
                      placeholder="/run/media/user/EOS_DIGITAL/DCIM or server folder path…"
                      aria-label="Custom import folder path"
                      data-testid="card-import-custom-path"
                      className="flex-1 min-w-[170px] h-8 px-2.5 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                    <button
                      type="button"
                      disabled={scanning || importing}
                      data-testid="card-import-browse-server-btn"
                      onClick={() => setServerBrowseOpen(true)}
                      className="inline-flex items-center gap-1 h-8 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] disabled:opacity-45 mm-radius"
                    >
                      <FolderSearch className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Browse Server…</span>
                    </button>
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)] cursor-pointer select-none">
                      <input
                        type="checkbox"
                        checked={includeVideos}
                        onChange={(e) => handleToggleIncludeVideos(e.target.checked)}
                        data-testid="card-import-include-videos"
                        className="accent-[var(--mm-accent)]"
                      />
                      <span>Include videos</span>
                    </label>
                    <button
                      type="submit"
                      disabled={scanning || !sourceDir.trim()}
                      data-testid="card-import-scan-btn"
                      className="inline-flex items-center gap-1.5 h-8 px-3 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-45 mm-radius"
                    >
                      {scanning && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
                      <span>Scan Source</span>
                    </button>
                  </form>

                  {scanError && (
                    <div
                      data-testid="card-import-scan-error"
                      className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius"
                    >
                      <AlertCircle className="w-4 h-4 shrink-0" />
                      <span>{scanError}</span>
                    </div>
                  )}
                </section>

                {/* Pre-Scan Summary & Date-Grouped Expandable Preview */}
                {scanResult && (
                  <section
                    data-testid="card-import-scan-preview"
                    className="border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius overflow-hidden"
                  >
                    <div className="px-3.5 py-2.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/80 space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5 font-mono-tabular text-[11px]">
                          <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                            <Image className="w-3 h-3 inline mr-1 text-[var(--mm-accent)]" />
                            {scanResult.raw_count} RAW
                          </span>
                          <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                            {scanResult.jpeg_count} JPEG
                          </span>
                          <span className="px-2 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius">
                            <Video className="w-3 h-3 inline mr-1 text-[var(--mm-accent)]" />
                            {scanResult.video_count} Video
                          </span>
                          {scanResult.raw_jpeg_pair_count > 0 && (
                            <span
                              data-testid="card-import-pair-count"
                              className="px-2 py-0.5 border border-sky-500/40 bg-sky-500/12 text-sky-300 mm-radius"
                            >
                              {scanResult.raw_jpeg_pair_count} RAW+JPEG pairs
                            </span>
                          )}
                        </div>
                        <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                          {formatBytes(scanResult.new_bytes)} new / {formatBytes(scanResult.total_bytes)}
                        </span>
                      </div>

                      <label className="inline-flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                        <input
                          type="checkbox"
                          checked={skipDuplicates}
                          onChange={(e) => setSkipDuplicates(e.target.checked)}
                          data-testid="card-import-skip-duplicates"
                          className="accent-[var(--mm-accent)]"
                        />
                        <span>
                          Skip already imported duplicates ({scanResult.duplicate_files})
                        </span>
                      </label>
                    </div>

                    {/* Date Groups */}
                    <div
                      data-testid="card-import-date-groups"
                      className="max-h-64 overflow-y-auto divide-y divide-[var(--mm-border)]/60"
                    >
                      {scanResult.date_groups.length === 0 ? (
                        <div className="p-4 text-center text-[var(--mm-fg-muted)]">
                          No media files found in this selection.
                        </div>
                      ) : (
                        scanResult.date_groups.map((group) => {
                          const expanded = expandedDates.has(group.date);
                          const eligible = skipDuplicates
                            ? group.files.filter((f) => !f.already_imported)
                            : group.files;
                          const selectedInGroup = eligible.filter((f) =>
                            selectedPaths.has(f.rel_path),
                          ).length;
                          const allChecked =
                            eligible.length > 0 && selectedInGroup === eligible.length;

                          return (
                            <div key={group.date} data-testid={`card-import-date-group-${group.date}`}>
                              <div className="flex items-center justify-between gap-2 px-3 py-2 hover:bg-[var(--mm-bg-elevated)]/60">
                                <div className="flex items-center gap-2 min-w-0">
                                  <button
                                    type="button"
                                    onClick={() => toggleDateExpanded(group.date)}
                                    aria-label={
                                      expanded ? `Collapse ${group.date}` : `Expand ${group.date}`
                                    }
                                    data-testid={`card-import-toggle-date-${group.date}`}
                                    className="text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                                  >
                                    {expanded ? (
                                      <ChevronDown className="w-3.5 h-3.5" />
                                    ) : (
                                      <ChevronRight className="w-3.5 h-3.5" />
                                    )}
                                  </button>
                                  <input
                                    type="checkbox"
                                    checked={allChecked}
                                    disabled={eligible.length === 0}
                                    onChange={() => toggleDateGroupSelected(group.files)}
                                    aria-label={`Select all files from ${group.date}`}
                                    className="accent-[var(--mm-accent)]"
                                  />
                                  <span className="font-mono-tabular font-semibold text-[var(--mm-fg)]">
                                    {group.date}
                                  </span>
                                  <span className="text-[11px] text-[var(--mm-fg-muted)]">
                                    {group.new_count} new
                                    {group.duplicate_count > 0
                                      ? ` · ${group.duplicate_count} dup`
                                      : ''}
                                  </span>
                                </div>
                                <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                                  {formatBytes(group.total_bytes)}
                                </span>
                              </div>

                              {expanded && (
                                <div className="px-6 pb-2 space-y-1 bg-[var(--mm-bg)]/50">
                                  {group.files.map((file) => {
                                    const disabled = skipDuplicates && file.already_imported;
                                    const checked = !disabled && selectedPaths.has(file.rel_path);
                                    return (
                                      <label
                                        key={file.rel_path}
                                        className={`flex items-center justify-between gap-2 py-1 text-[11px] ${
                                          disabled ? 'opacity-50' : 'cursor-pointer'
                                        }`}
                                      >
                                        <span className="flex items-center gap-2 min-w-0">
                                          <input
                                            type="checkbox"
                                            checked={checked}
                                            disabled={disabled}
                                            onChange={() => toggleFileSelected(file.rel_path)}
                                            className="accent-[var(--mm-accent)]"
                                          />
                                          <span className="font-mono-tabular truncate text-[var(--mm-fg)]">
                                            {file.filename}
                                          </span>
                                          {file.is_raw && (
                                            <span className="px-1 py-0.2 text-[9px] font-semibold border border-[var(--mm-accent)]/45 text-[var(--mm-accent)] rounded">
                                              RAW
                                            </span>
                                          )}
                                          {file.pair_rel_path && (
                                            <span className="px-1 py-0.2 text-[9px] border border-sky-500/40 text-sky-300 rounded">
                                              +JPEG
                                            </span>
                                          )}
                                          {file.already_imported && (
                                            <span className="px-1 py-0.2 text-[9px] border border-amber-500/45 bg-amber-500/12 text-amber-300 rounded">
                                              Already imported
                                            </span>
                                          )}
                                        </span>
                                        <span className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] shrink-0">
                                          {file.iso ? `ISO ${file.iso} · ` : ''}
                                          {formatBytes(file.file_size)}
                                        </span>
                                      </label>
                                    );
                                  })}
                                </div>
                              )}
                            </div>
                          );
                        })
                      )}
                    </div>
                  </section>
                )}
              </div>

              {/* Right Column: Destination, Naming & Batch Develop on Import */}
              <div className="lg:col-span-5 space-y-4">
                {/* Destination & Naming */}
                <section className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/55 mm-radius space-y-3">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    Destination &amp; Organization
                  </h3>

                  {/* Improvement #2: All Libraries (Main + Inbox) + "+ Add Library" */}
                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <label
                        htmlFor="card-import-library-select"
                        className="text-[11px] text-[var(--mm-fg-muted)]"
                      >
                        Target Library
                      </label>
                      {onOpenSettings && (
                        <button
                          type="button"
                          data-testid="card-import-add-library-btn"
                          onClick={() => onOpenSettings(0)}
                          className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--mm-accent)] hover:underline"
                        >
                          <Plus className="w-3 h-3" />
                          <span>Add Library</span>
                        </button>
                      )}
                    </div>
                    <select
                      id="card-import-library-select"
                      aria-label="Target library"
                      data-testid="card-import-library-select"
                      value={targetLibraryId}
                      onChange={(e) => {
                        setTargetLibraryId(Number(e.target.value));
                        setTargetSubfolder('');
                      }}
                      className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    >
                      {mainLibraries.length > 0 && inboxLibraries.length > 0 ? (
                        <>
                          <optgroup label="Main Libraries">
                            {mainLibraries.map((lib) => (
                              <option key={lib.id} value={lib.id}>
                                {lib.name}
                              </option>
                            ))}
                          </optgroup>
                          <optgroup label="Inbox Libraries">
                            {inboxLibraries.map((lib) => (
                              <option key={lib.id} value={lib.id}>
                                {lib.name} (Inbox)
                              </option>
                            ))}
                          </optgroup>
                        </>
                      ) : (
                        libraries.map((lib) => (
                          <option key={lib.id} value={lib.id}>
                            {lib.role === 'inbox' || lib.is_inbox
                              ? `${lib.name} (Inbox)`
                              : lib.name}
                          </option>
                        ))
                      )}
                    </select>
                  </div>

                  {/* Improvement #3: Optional Target Subfolder Picker */}
                  <div className="space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)] block">
                      Target Subfolder (Optional)
                    </span>
                    <div className="flex items-center gap-1.5">
                      <div
                        data-testid="card-import-target-subfolder-value"
                        className="flex-1 min-w-0 h-8 px-2.5 flex items-center bg-[var(--mm-bg)] border border-[var(--mm-border)] text-xs font-mono-tabular mm-radius truncate"
                      >
                        {targetSubfolder ? (
                          <span className="text-[var(--mm-fg)] truncate">{targetSubfolder}</span>
                        ) : (
                          <span className="text-[var(--mm-fg-muted)]">Library root</span>
                        )}
                      </div>
                      {targetSubfolder && (
                        <button
                          type="button"
                          aria-label="Clear target subfolder"
                          data-testid="card-import-clear-subfolder-btn"
                          onClick={() => setTargetSubfolder('')}
                          className="h-8 px-2 border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                        >
                          <X className="w-3.5 h-3.5" />
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={targetLibraryId <= 0 || importing}
                        data-testid="card-import-choose-subfolder-btn"
                        onClick={() => setSubfolderPickerOpen(true)}
                        className="inline-flex items-center gap-1 h-8 px-2.5 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-accent)] text-[var(--mm-fg)] disabled:opacity-45 shrink-0 mm-radius"
                      >
                        <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Choose…</span>
                      </button>
                    </div>
                  </div>

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">Folder Template</span>
                    <select
                      aria-label="Folder template"
                      data-testid="card-import-folder-template"
                      value={folderTemplate}
                      onChange={(e) => setFolderTemplate(e.target.value)}
                      className="w-full h-8 px-2 text-xs font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    >
                      {FOLDER_TEMPLATES.map((tpl) => (
                        <option key={tpl.value || '__direct__'} value={tpl.value}>
                          {tpl.label}
                        </option>
                      ))}
                    </select>
                  </label>

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">Shoot Name</span>
                    <input
                      type="text"
                      value={shootName}
                      onChange={(e) => setShootName(e.target.value)}
                      placeholder="e.g. Evie's 11th Birthday or Kyoto Autumn"
                      aria-label="Shoot name"
                      data-testid="card-import-shoot-name"
                      className="w-full h-8 px-2.5 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </label>

                  <div
                    data-testid="card-import-folder-preview"
                    className="px-2.5 py-1.5 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)]/70 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] mm-radius truncate"
                  >
                    {targetLibName}
                    {renderedFolderPreview ? (
                      <>
                        {' '}
                        / <span className="text-[var(--mm-fg)]">{renderedFolderPreview}</span>
                      </>
                    ) : (
                      <> / (Library root)</>
                    )}
                  </div>

                  <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none pt-0.5">
                    <input
                      type="checkbox"
                      checked={normalizeFilenames}
                      onChange={(e) => setNormalizeFilenames(e.target.checked)}
                      data-testid="card-import-normalize-filenames"
                      className="accent-[var(--mm-accent)]"
                    />
                    <span>Normalize filenames (YYYYMMDD-HHMMSS_Camera)</span>
                  </label>
                </section>

                {/* Batch Develop on Import */}
                <section
                  data-testid="card-import-batch-develop"
                  className="p-3.5 border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/5 mm-radius space-y-3"
                >
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)]">
                    <Sliders className="w-3.5 h-3.5" />
                    <span>Batch Develop on Import</span>
                  </div>

                  <label className="block space-y-1">
                    <span className="text-[11px] text-[var(--mm-fg-muted)]">
                      Apply House Style / Preset
                    </span>
                    <select
                      aria-label="Apply House Style or Preset"
                      data-testid="card-import-preset-select"
                      value={presetSelection}
                      onChange={(e) => setPresetSelection(e.target.value)}
                      className="w-full h-8 px-2 text-xs bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    >
                      <option value="none">None (keep camera defaults)</option>
                      <option value="house_style">
                        House Style
                        {houseStylePreset
                          ? ` (${houseStylePreset.name})`
                          : ' (uses My Darkroom Style)'}
                      </option>
                      {presets.map((preset) => (
                        <option key={preset.id} value={`preset:${preset.id}`}>
                          {preset.name} ({preset.category})
                        </option>
                      ))}
                    </select>
                  </label>

                  {presetSelection === 'house_style' && !houseStylePreset && (
                    <p className="text-[10px] text-[var(--mm-fg-muted)] leading-snug -mt-1">
                      Uses your learned My Darkroom Style automatically, or pin a custom House Style under Develop → Presets.
                    </p>
                  )}

                  <label className="flex items-start gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={autoLensOptics}
                      onChange={(e) => setAutoLensOptics(e.target.checked)}
                      data-testid="card-import-lens-optics"
                      className="accent-[var(--mm-accent)] mt-0.5"
                    />
                    <Aperture className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0 mt-0.5" />
                    <span className="min-w-0">
                      <span className="block">Optical Corrections &amp; Lens Sharpness</span>
                      <span className="block text-[10px] text-[var(--mm-fg-muted)] leading-tight">
                        Sony / Lensfun distortion, lateral CA, vignetting &amp; corner sharpness
                      </span>
                    </span>
                  </label>

                  <label className="flex items-start gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={autoEnhance}
                      onChange={(e) => setAutoEnhance(e.target.checked)}
                      data-testid="card-import-auto-enhance"
                      className="accent-[var(--mm-accent)] mt-0.5"
                    />
                    <Wand2 className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0 mt-0.5" />
                    <span className="min-w-0">
                      <span className="block">Smart Auto Enhance</span>
                      <span className="block text-[10px] text-[var(--mm-fg-muted)] leading-tight">
                        Face-aware exposure, Smart Lighting, 2-axis WB &amp; ClearView Plus
                      </span>
                    </span>
                  </label>

                  <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={autoHorizon}
                      onChange={(e) => setAutoHorizon(e.target.checked)}
                      data-testid="card-import-auto-horizon"
                      className="accent-[var(--mm-accent)]"
                    />
                    <Compass className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                    <span>Auto-Straighten Horizon</span>
                  </label>

                  <div className="space-y-2">
                    <label className="flex items-center gap-2 text-xs text-[var(--mm-fg)] cursor-pointer select-none">
                      <input
                        type="checkbox"
                        checked={enqueueAiDenoise}
                        onChange={(e) => setEnqueueAiDenoise(e.target.checked)}
                        data-testid="card-import-ai-denoise"
                        className="accent-[var(--mm-accent)]"
                      />
                      <Sparkles className="w-3.5 h-3.5 text-purple-300 shrink-0" />
                      <span>Queue RAW AI Denoise</span>
                    </label>

                    {enqueueAiDenoise && (
                      <label className="flex items-center gap-2 pl-6 text-[11px] text-[var(--mm-fg-muted)]">
                        <span>for RAWs with ISO &gt;=</span>
                        <input
                          type="number"
                          min={100}
                          max={102400}
                          step={100}
                          value={minDenoiseIso}
                          onChange={(e) =>
                            setMinDenoiseIso(Math.max(100, Number(e.target.value) || 1600))
                          }
                          aria-label="Minimum ISO for RAW AI Denoise"
                          data-testid="card-import-denoise-iso"
                          className="w-24 h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[var(--mm-fg)] mm-radius"
                        />
                      </label>
                    )}
                  </div>
                </section>

                {importError && (
                  <div
                    data-testid="card-import-error"
                    className="flex items-center gap-2 px-3 py-2 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius"
                  >
                    <AlertCircle className="w-4 h-4 shrink-0" />
                    <span>{importError}</span>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Footer */}
          {!importResult && (
            <footer className="shrink-0 px-5 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex flex-wrap items-center justify-between gap-3">
              <div className="text-xs text-[var(--mm-fg-muted)] font-mono-tabular min-w-0 flex-1">
                {importing ? (
                  <div className="space-y-1">
                    <span className="inline-flex items-center gap-2 text-[var(--mm-accent)]">
                      <Loader2 className="w-3.5 h-3.5 animate-spin shrink-0" />
                      <span className="truncate">
                        {uploadProgress
                          ? uploadProgress.phase === 'finalizing'
                            ? `Applying Batch Develop to imported files…`
                            : `Uploading ${uploadProgress.current} / ${uploadProgress.total}: ${uploadProgress.filename}`
                          : `Importing ${filesToImport.length} files & queuing Batch Develop…`}
                      </span>
                    </span>
                    {uploadProgress && uploadProgress.total > 0 && (
                      <div className="h-1 w-full max-w-xs bg-[var(--mm-bg-elevated)] rounded overflow-hidden">
                        <div
                          className="h-full bg-[var(--mm-accent)] transition-all"
                          style={{
                            width: `${Math.min(100, Math.round((uploadProgress.current / uploadProgress.total) * 100))}%`,
                          }}
                        />
                      </div>
                    )}
                  </div>
                ) : scanResult ? (
                  <span>
                    <strong className="text-[var(--mm-fg)]">{filesToImport.length}</strong>{' '}
                    {filesToImport.length === 1 ? 'file' : 'files'} selected to{' '}
                    {sourceMode === 'local' ? 'upload' : 'import'}
                  </span>
                ) : (
                  <span>Choose a local SD card/folder or scan a server volume to preview</span>
                )}
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={importing}
                  onClick={onClose}
                  className="h-8 px-3 text-xs border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-45 mm-radius"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  data-testid="card-import-execute-btn"
                  disabled={
                    importing ||
                    !scanResult ||
                    filesToImport.length === 0 ||
                    targetLibraryId <= 0
                  }
                  onClick={() => void handleExecuteImport()}
                  className="inline-flex items-center gap-1.5 h-8 px-4 text-xs font-semibold bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 transition-opacity mm-radius"
                >
                  {importing ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Upload className="w-3.5 h-3.5" />
                  )}
                  <span>
                    {importing
                      ? sourceMode === 'local'
                        ? 'Uploading…'
                        : 'Importing…'
                      : `Import ${filesToImport.length} ${filesToImport.length === 1 ? 'File' : 'Files'}`}
                  </span>
                </button>
              </div>
            </footer>
          )}
        </div>
      </div>

      {/* Improvement #4: Server Directory Browser Modal */}
      <FolderPickerModal
        open={serverBrowseOpen}
        title="Browse Server Folder to Import"
        initialPath={sourceDir.trim() || undefined}
        selectLabel="Scan This Folder"
        onSelect={(pickedPath) => {
          setServerBrowseOpen(false);
          void runScan(pickedPath);
        }}
        onClose={() => setServerBrowseOpen(false)}
      />

      {/* Improvement #3: Target Library Subfolder Picker Modal */}
      <LibraryFolderPickerModal
        isOpen={subfolderPickerOpen}
        libraryId={targetLibraryId}
        libraryName={targetLibName}
        libraryRootPath={targetLib?.root_path}
        libraries={libraries.map((l) => ({
          id: l.id,
          name: l.role === 'inbox' || l.is_inbox ? `${l.name} (Inbox)` : l.name,
          root_path: l.root_path,
        }))}
        currentFolder={targetSubfolder}
        existingFolders={existingFoldersForTargetLib}
        title="Choose Destination Subfolder"
        confirmLabel="Use This Folder"
        onSelect={(folderPath) => {
          setTargetSubfolder(normalizeSubfolder(folderPath));
          setSubfolderPickerOpen(false);
        }}
        onSelectWithLibrary={(libId, folderPath) => {
          setTargetLibraryId(libId);
          setTargetSubfolder(normalizeSubfolder(folderPath));
          setSubfolderPickerOpen(false);
        }}
        onClose={() => setSubfolderPickerOpen(false)}
      />
    </>
  );
}
