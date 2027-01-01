import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Archive,
  Check,
  CheckCircle2,
  ClipboardCopy,
  Cloud,
  CloudUpload,
  Copy,
  Download,
  ExternalLink,
  FolderOpen,
  Globe,
  HardDrive,
  Heart,
  Image as ImageIcon,
  Link2,
  Lock,
  Palette,
  Plus,
  Server,
  Share2,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Star,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import {
  copyAssetToClipboard,
  createShareDestination,
  createShareLink,
  deleteShareDestination,
  downloadShareZip,
  exportShareFolder,
  fetchRenderedShareFile,
  getShareEdgeStatus,
  listShareDestinations,
  publishShare,
  resolveShareUrl,
  revealInFileManager,
  shareProxyThumbUrl,
  type CreateShareLinkRequest,
  type ShareClipboardResponse,
  type ShareDestination,
  type ShareEdgeStatus,
  type ShareExportFolderResponse,
  type ShareGalleryTheme,
  type ShareLink,
  type ShareOutputFormat,
  type SharePublishResponse,
  type ShareSizePreset,
  type ShareZipDownloadResult,
} from '../api/sharing';
import { FolderPickerModal } from './FolderPickerModal';

export interface ShareModalProps {
  isOpen: boolean;
  assetIds: number[];
  defaultTitle?: string;
  onClose: () => void;
  onOpenSharedLinks?: () => void;
}

type ChannelTab = 'quick' | 'link' | 'google_photos' | 'encrypted' | 'hosted';
type HostedMode = 'self_hosted_static' | 's3_r2';
type FolderTarget = 'quick_folder' | 'encrypted' | 'self_hosted';

const SIZE_PRESETS: Array<{ value: ShareSizePreset; label: string; hint: string }> = [
  { value: 'original', label: 'Original', hint: 'Full resolution' },
  { value: '4k', label: '4K', hint: '3840px long edge' },
  { value: '2k', label: '2K', hint: '2048px long edge' },
  { value: 'compact', label: 'Compact', hint: '1280px long edge' },
];

const EXPIRY_OPTIONS: Array<{ value: string; label: string; hours: number | null }> = [
  { value: '24', label: '24 hours', hours: 24 },
  { value: '168', label: '7 days', hours: 168 },
  { value: '720', label: '30 days', hours: 720 },
  { value: 'never', label: 'Never', hours: null },
];

const GALLERY_THEMES: Array<{
  id: ShareGalleryTheme;
  label: string;
  hint: string;
  swatchBg: string;
  swatchAccent: string;
}> = [
  {
    id: 'obsidian',
    label: 'Obsidian',
    hint: 'Mirrormere darkroom glass',
    swatchBg: '#0b0d14',
    swatchAccent: '#7aa2f7',
  },
  {
    id: 'paper',
    label: 'Editorial Paper',
    hint: 'Warm museum-white gallery',
    swatchBg: '#faf9f6',
    swatchAccent: '#2457d6',
  },
  {
    id: 'cinema',
    label: 'Cinema',
    hint: 'Pure OLED minimal black',
    swatchBg: '#040406',
    swatchAccent: '#e5e7eb',
  },
];

const CHANNEL_TABS: Array<{ id: ChannelTab; label: string; icon: typeof Share2 }> = [
  { id: 'quick', label: 'Quick Share', icon: Share2 },
  { id: 'link', label: 'Share Link', icon: Link2 },
  { id: 'google_photos', label: 'Google Photos', icon: CloudUpload },
  { id: 'encrypted', label: 'Encrypted Gallery', icon: Lock },
  { id: 'hosted', label: 'Hosted Server / S3', icon: Server },
];

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to textarea fallback
    }
  }
  if (typeof document !== 'undefined') {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'fixed';
    el.style.opacity = '0';
    document.body.appendChild(el);
    el.select();
    try {
      const ok = document.execCommand('copy');
      document.body.removeChild(el);
      return ok;
    } catch {
      document.body.removeChild(el);
      return false;
    }
  }
  return false;
}

interface BrowserWritableFileStream {
  write(data: Blob): Promise<void>;
  close(): Promise<void>;
}

interface BrowserDirectoryHandle {
  name: string;
  getFileHandle(
    name: string,
    options?: { create?: boolean },
  ): Promise<{ createWritable(): Promise<BrowserWritableFileStream> }>;
}

type ShowDirectoryPickerFn = (options?: {
  id?: string;
  mode?: 'read' | 'readwrite';
}) => Promise<BrowserDirectoryHandle>;

function isRemoteBrowserOrigin(): boolean {
  if (typeof window === 'undefined') return false;
  const host = (window.location?.hostname ?? '').trim().toLowerCase();
  return Boolean(host) && host !== 'localhost' && host !== '127.0.0.1' && host !== '::1' && host !== '[::1]';
}

function getShowDirectoryPicker(): ShowDirectoryPickerFn | null {
  if (typeof window === 'undefined') return null;
  const fn = (window as unknown as { showDirectoryPicker?: unknown }).showDirectoryPicker;
  return typeof fn === 'function' ? (fn as ShowDirectoryPickerFn) : null;
}

function deduplicateFilename(suggested: string, used: Set<string>): string {
  const clean = suggested.replace(/[\\/]/g, '_').trim() || 'photo.jpg';
  if (!used.has(clean.toLowerCase())) {
    used.add(clean.toLowerCase());
    return clean;
  }
  const dotIdx = clean.lastIndexOf('.');
  const stem = dotIdx > 0 ? clean.slice(0, dotIdx) : clean;
  const ext = dotIdx > 0 ? clean.slice(dotIdx) : '';
  let idx = 2;
  while (used.has(`${stem}_${idx}${ext}`.toLowerCase())) {
    idx += 1;
  }
  const next = `${stem}_${idx}${ext}`;
  used.add(next.toLowerCase());
  return next;
}

export function ShareModal({
  isOpen,
  assetIds,
  defaultTitle,
  onClose,
  onOpenSharedLinks,
}: ShareModalProps) {
  // Shared header + privacy & quality controls
  const [activeTab, setActiveTab] = useState<ChannelTab>('quick');
  const [title, setTitle] = useState('');
  const [stripMetadata, setStripMetadata] = useState(true);
  const [bakeEdits, setBakeEdits] = useState(true);
  const [sizePreset, setSizePreset] = useState<ShareSizePreset>('2k');

  // Shared folder picker modal state
  const [folderPickerTarget, setFolderPickerTarget] = useState<FolderTarget | null>(null);
  const [pickingFolder, setPickingFolder] = useState(false);

  // Quick Share state
  const [clipboardBusy, setClipboardBusy] = useState(false);
  const [clipboardResult, setClipboardResult] = useState<ShareClipboardResponse | null>(null);
  const [zipBusy, setZipBusy] = useState(false);
  const [zipResult, setZipResult] = useState<ShareZipDownloadResult | null>(null);
  const [exportOutputDir, setExportOutputDir] = useState('');
  const [localDirHandle, setLocalDirHandle] = useState<BrowserDirectoryHandle | null>(null);
  const [exportFormat, setExportFormat] = useState<ShareOutputFormat>('jpeg');
  const [exportBusy, setExportBusy] = useState(false);
  const [exportProgress, setExportProgress] = useState<{ done: number; total: number } | null>(null);
  const [exportResult, setExportResult] = useState<
    (ShareExportFolderResponse & { saved_locally?: boolean }) | null
  >(null);

  // Share Link state
  const [linkPassword, setLinkPassword] = useState('');
  const [linkExpiry, setLinkExpiry] = useState('168');
  const [allowDownload, setAllowDownload] = useState(true);
  const [allowFavorites, setAllowFavorites] = useState(true);
  const [linkTheme, setLinkTheme] = useState<ShareGalleryTheme>('obsidian');
  const [linkSlug, setLinkSlug] = useState('');
  const [linkDescription, setLinkDescription] = useState('');
  const [coverAssetId, setCoverAssetId] = useState<number | null>(null);
  const [edgeStatus, setEdgeStatus] = useState<ShareEdgeStatus | null>(null);
  const [linkBusy, setLinkBusy] = useState(false);
  const [createdLink, setCreatedLink] = useState<ShareLink | null>(null);
  const [copiedLinkUrl, setCopiedLinkUrl] = useState(false);

  // Google Photos handoff state
  const [gphotosBusy, setGphotosBusy] = useState(false);
  const [gphotosResult, setGphotosResult] = useState<ShareExportFolderResponse | null>(null);

  // Encrypted Gallery state
  const [encryptedPassword, setEncryptedPassword] = useState('');
  const [encryptedOutputDir, setEncryptedOutputDir] = useState('');
  const [encryptedBusy, setEncryptedBusy] = useState(false);
  const [encryptedResult, setEncryptedResult] = useState<SharePublishResponse | null>(null);

  // Hosted Server / S3 state
  const [hostedMode, setHostedMode] = useState<HostedMode>('self_hosted_static');
  const [staticOutputDir, setStaticOutputDir] = useState('');
  const [staticBusy, setStaticBusy] = useState(false);
  const [staticResult, setStaticResult] = useState<SharePublishResponse | null>(null);

  const [destinations, setDestinations] = useState<ShareDestination[]>([]);
  const [destinationsLoading, setDestinationsLoading] = useState(false);
  const [selectedDestinationId, setSelectedDestinationId] = useState<number | null>(null);
  const [showAddDestination, setShowAddDestination] = useState(false);
  const [destName, setDestName] = useState('');
  const [destEndpointUrl, setDestEndpointUrl] = useState('');
  const [destBucket, setDestBucket] = useState('');
  const [destRegion, setDestRegion] = useState('auto');
  const [destPublicBaseUrl, setDestPublicBaseUrl] = useState('');
  const [destAccessKeyId, setDestAccessKeyId] = useState('');
  const [destSecretKey, setDestSecretKey] = useState('');
  const [destSaving, setDestSaving] = useState(false);
  const [s3PublishBusy, setS3PublishBusy] = useState(false);
  const [s3PublishResult, setS3PublishResult] = useState<SharePublishResponse | null>(null);
  const [copiedPublishedUrl, setCopiedPublishedUrl] = useState(false);

  // Global status / error feedback inside modal
  const [error, setError] = useState<string | null>(null);
  const [revealMessage, setRevealMessage] = useState<string | null>(null);

  const previewIds = useMemo(() => assetIds.slice(0, 6), [assetIds]);
  const overflowCount = Math.max(0, assetIds.length - 6);
  const isSinglePhoto = assetIds.length === 1;
  const resolvedTitle = title.trim() || (isSinglePhoto ? 'Shared Photo' : 'Shared Album');

  // Reset modal state on open
  useEffect(() => {
    if (!isOpen) return;
    setActiveTab('quick');
    setTitle(defaultTitle?.trim() || (assetIds.length === 1 ? 'Shared Photo' : 'Shared Album'));
    setStripMetadata(true);
    setBakeEdits(true);
    setSizePreset('2k');
    setClipboardResult(null);
    setZipResult(null);
    setExportResult(null);
    setCreatedLink(null);
    setCopiedLinkUrl(false);
    setLinkPassword('');
    setLinkExpiry('168');
    setAllowDownload(true);
    setAllowFavorites(true);
    setLinkTheme('obsidian');
    setLinkSlug('');
    setLinkDescription('');
    setCoverAssetId(null);
    setGphotosResult(null);
    setEncryptedPassword('');
    setEncryptedResult(null);
    setHostedMode('self_hosted_static');
    setStaticResult(null);
    setS3PublishResult(null);
    setCopiedPublishedUrl(false);
    setShowAddDestination(false);
    setError(null);
    setRevealMessage(null);
  }, [isOpen, defaultTitle, assetIds.length]);

  // Escape key closes modal (when FolderPickerModal is not open on top)
  useEffect(() => {
    if (!isOpen || folderPickerTarget !== null) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown, true);
    return () => window.removeEventListener('keydown', handleKeyDown, true);
  }, [isOpen, folderPickerTarget, onClose]);

  const loadDestinations = useCallback(async () => {
    setDestinationsLoading(true);
    try {
      const res = await listShareDestinations();
      const s3List = (res.destinations ?? []).filter((d) => d.provider === 's3_r2');
      setDestinations(s3List);
      setSelectedDestinationId((prev) => {
        if (prev !== null && s3List.some((d) => d.id === prev)) return prev;
        return s3List[0]?.id ?? null;
      });
    } catch (err) {
      setError(`Could not load share destinations: ${String(err)}`);
    } finally {
      setDestinationsLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!isOpen || activeTab !== 'hosted') return;
    void loadDestinations();
  }, [isOpen, activeTab, loadDestinations]);

  useEffect(() => {
    if (!isOpen || activeTab !== 'link') return;
    const controller = new AbortController();
    Promise.resolve()
      .then(() => getShareEdgeStatus(controller.signal))
      .then((res) => {
        if (res && typeof res.public_origin === 'string') {
          setEdgeStatus(res);
        }
      })
      .catch(() => {
        // Non-fatal in offline / unit test environments
      });
    return () => controller.abort();
  }, [isOpen, activeTab]);

  if (!isOpen) return null;

  const currentFolderForTarget = (target: FolderTarget): string => {
    if (target === 'quick_folder') return exportOutputDir;
    if (target === 'encrypted') return encryptedOutputDir;
    return staticOutputDir;
  };

  const applyFolderForTarget = (target: FolderTarget, path: string) => {
    if (target === 'quick_folder') {
      setExportOutputDir(path);
    } else if (target === 'encrypted') {
      setEncryptedOutputDir(path);
    } else {
      setStaticOutputDir(path);
    }
  };

  const handleBrowseFolder = async (target: FolderTarget, pickerTitle: string) => {
    setPickingFolder(true);
    setError(null);
    try {
      // On remote access (e.g. Tailscale / mirrormere.app), browse this device's local
      // filesystem via the browser File System Access API instead of the server's disk.
      if (target === 'quick_folder' && isRemoteBrowserOrigin()) {
        const picker = getShowDirectoryPicker();
        if (picker) {
          try {
            const dirHandle = await picker({ id: 'mirrormere-export', mode: 'readwrite' });
            setLocalDirHandle(dirHandle);
            setExportOutputDir(dirHandle.name);
          } catch (err) {
            if (!(err instanceof DOMException && err.name === 'AbortError')) {
              setError(`Could not pick local folder: ${String(err)}`);
            }
          }
          return;
        }
        setError(
          'Direct folder export requires Chrome, Edge, or Vivaldi over HTTPS. Use "Download ZIP Archive" above to save to this device.',
        );
        return;
      }

      const current = currentFolderForTarget(target).trim();
      const res = await apiClient.pickDirectory({
        title: pickerTitle,
        initial_path: current || undefined,
      });
      if (res.status === 'selected' && res.path) {
        setLocalDirHandle(null);
        applyFolderForTarget(target, res.path);
      } else if (res.status === 'unavailable') {
        setFolderPickerTarget(target);
      }
    } catch {
      setFolderPickerTarget(target);
    } finally {
      setPickingFolder(false);
    }
  };

  const handleRevealPath = async (path: string) => {
    setError(null);
    setRevealMessage(null);
    try {
      const res = await revealInFileManager(path);
      setRevealMessage(
        res.opened
          ? `Opened ${res.path} in file manager.`
          : `Could not open ${res.path} automatically.`,
      );
    } catch (err) {
      setError(`Could not reveal folder: ${String(err)}`);
    }
  };

  // --- Quick Share actions ---
  const handleCopyClipboard = async () => {
    const firstId = assetIds[0];
    if (!isSinglePhoto || firstId === undefined) return;
    setClipboardBusy(true);
    setError(null);
    setClipboardResult(null);
    try {
      if (
        isRemoteBrowserOrigin() &&
        typeof navigator !== 'undefined' &&
        typeof navigator.clipboard?.write === 'function' &&
        typeof ClipboardItem !== 'undefined'
      ) {
        const rendered = await fetchRenderedShareFile({
          asset_id: firstId,
          strip_metadata: stripMetadata,
          bake_edits: bakeEdits,
          size_preset: sizePreset,
          output_format: 'png',
        });
        await navigator.clipboard.write([new ClipboardItem({ 'image/png': rendered.blob })]);
        setClipboardResult({
          copied: true,
          method: 'browser-clipboard',
          byte_size: rendered.byte_size,
          filename: rendered.filename,
          message: `Copied ${rendered.filename} to clipboard.`,
        });
        return;
      }

      const res = await copyAssetToClipboard({
        asset_id: firstId,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
      });
      setClipboardResult(res);
    } catch (err) {
      setError(`Could not copy image to clipboard: ${String(err)}`);
    } finally {
      setClipboardBusy(false);
    }
  };

  const handleDownloadZip = async () => {
    if (assetIds.length === 0) return;
    setZipBusy(true);
    setError(null);
    setZipResult(null);
    try {
      const res = await downloadShareZip({
        asset_ids: assetIds,
        album_name: resolvedTitle,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
        output_format: exportFormat,
      });
      setZipResult(res);
    } catch (err) {
      setError(`Could not download ZIP archive: ${String(err)}`);
    } finally {
      setZipBusy(false);
    }
  };

  const handleExportFolder = async () => {
    if (assetIds.length === 0) return;
    setError(null);
    setRevealMessage(null);
    setExportResult(null);

    // Remote browser device export via File System Access API (writes directly to this device!)
    const isRemote = isRemoteBrowserOrigin();
    const picker = getShowDirectoryPicker();
    if (localDirHandle || (isRemote && picker)) {
      let targetHandle = localDirHandle;
      if (!targetHandle && picker) {
        try {
          targetHandle = await picker({ id: 'mirrormere-export', mode: 'readwrite' });
          setLocalDirHandle(targetHandle);
          setExportOutputDir(targetHandle.name);
        } catch (err) {
          if (!(err instanceof DOMException && err.name === 'AbortError')) {
            setError(`Could not open local folder picker: ${String(err)}`);
          }
          return;
        }
      }
      if (!targetHandle) return;

      setExportBusy(true);
      setExportProgress({ done: 0, total: assetIds.length });
      try {
        const usedNames = new Set<string>();
        const writtenFiles: string[] = [];
        let totalBytes = 0;
        let doneCount = 0;
        let cursor = 0;
        const concurrency = Math.min(3, assetIds.length);

        const worker = async () => {
          while (true) {
            const idx = cursor;
            cursor += 1;
            if (idx >= assetIds.length) break;
            const aid = assetIds[idx];
            if (aid === undefined) continue;
            const rendered = await fetchRenderedShareFile({
              asset_id: aid,
              strip_metadata: stripMetadata,
              bake_edits: bakeEdits,
              size_preset: sizePreset,
              output_format: exportFormat,
            });
            const uniqueName = deduplicateFilename(rendered.filename, usedNames);
            const fileHandle = await targetHandle.getFileHandle(uniqueName, { create: true });
            const writable = await fileHandle.createWritable();
            try {
              await writable.write(rendered.blob);
            } finally {
              await writable.close();
            }
            writtenFiles.push(uniqueName);
            totalBytes += rendered.byte_size;
            doneCount += 1;
            setExportProgress({ done: doneCount, total: assetIds.length });
          }
        };

        await Promise.all(Array.from({ length: concurrency }, () => worker()));
        setExportResult({
          exported_count: writtenFiles.length,
          output_dir: `${targetHandle.name} (saved on this device)`,
          files: writtenFiles,
          total_bytes: totalBytes,
          handoff_url: null,
          saved_locally: true,
        });
      } catch (err) {
        setError(`Could not export photos to local folder: ${String(err)}`);
      } finally {
        setExportBusy(false);
        setExportProgress(null);
      }
      return;
    }

    if (isRemote) {
      await handleDownloadZip();
      return;
    }

    setExportBusy(true);
    try {
      const res = await exportShareFolder({
        asset_ids: assetIds,
        mode: 'folder',
        output_dir: exportOutputDir.trim() || null,
        album_name: resolvedTitle,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
        output_format: exportFormat,
      });
      setExportResult(res);
    } catch (err) {
      setError(`Could not export photos to folder: ${String(err)}`);
    } finally {
      setExportBusy(false);
    }
  };

  // --- Share Link actions ---
  const handleCreateShareLink = async (e: React.FormEvent) => {
    e.preventDefault();
    if (assetIds.length === 0) return;
    setLinkBusy(true);
    setError(null);
    setCopiedLinkUrl(false);
    try {
      const selectedExpiry = EXPIRY_OPTIONS.find((opt) => opt.value === linkExpiry);
      const payload: CreateShareLinkRequest = {
        title: resolvedTitle,
        asset_ids: assetIds,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
        allow_download: allowDownload,
        password: linkPassword.trim() ? linkPassword : null,
        expires_in_hours: selectedExpiry?.hours ?? null,
      };
      if (linkSlug.trim()) {
        payload.slug = linkSlug.trim();
      }
      if (linkDescription.trim()) {
        payload.description = linkDescription.trim();
      }
      if (linkTheme !== 'obsidian') {
        payload.theme = linkTheme;
      }
      if (coverAssetId !== null) {
        payload.cover_asset_id = coverAssetId;
      }
      if (!allowFavorites) {
        payload.allow_favorites = false;
      }
      const res = await createShareLink(payload);
      setCreatedLink(res);
    } catch (err) {
      setError(`Could not create share link: ${String(err)}`);
    } finally {
      setLinkBusy(false);
    }
  };

  const handleCopyShareLinkUrl = async () => {
    if (!createdLink) return;
    const fullUrl = resolveShareUrl(createdLink.share_url);
    const ok = await copyTextToClipboard(fullUrl);
    if (ok) {
      setCopiedLinkUrl(true);
    }
  };

  // --- Google Photos handoff ---
  const handleGooglePhotosHandoff = async () => {
    if (assetIds.length === 0) return;
    setGphotosBusy(true);
    setError(null);
    setRevealMessage(null);
    setGphotosResult(null);
    try {
      const res = await exportShareFolder({
        asset_ids: assetIds,
        mode: 'google_photos_handoff',
        album_name: resolvedTitle,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
      });
      setGphotosResult(res);
    } catch (err) {
      setError(`Could not prepare Google Photos batch: ${String(err)}`);
    } finally {
      setGphotosBusy(false);
    }
  };

  // --- Encrypted Gallery ---
  const handlePublishEncrypted = async (e: React.FormEvent) => {
    e.preventDefault();
    if (assetIds.length === 0) return;
    if (!encryptedPassword.trim()) {
      setError('Enter a passphrase to encrypt this gallery with AES-256-GCM.');
      return;
    }
    setEncryptedBusy(true);
    setError(null);
    setRevealMessage(null);
    setEncryptedResult(null);
    try {
      const res = await publishShare({
        provider: 'encrypted_gallery',
        title: resolvedTitle,
        asset_ids: assetIds,
        output_dir: encryptedOutputDir.trim() || null,
        password: encryptedPassword,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
      });
      setEncryptedResult(res);
    } catch (err) {
      setError(`Could not export encrypted gallery: ${String(err)}`);
    } finally {
      setEncryptedBusy(false);
    }
  };

  // --- Hosted Server / S3 ---
  const handlePublishStatic = async () => {
    if (assetIds.length === 0) return;
    setStaticBusy(true);
    setError(null);
    setRevealMessage(null);
    setStaticResult(null);
    try {
      const res = await publishShare({
        provider: 'self_hosted_static',
        title: resolvedTitle,
        asset_ids: assetIds,
        output_dir: staticOutputDir.trim() || null,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
      });
      setStaticResult(res);
    } catch (err) {
      setError(`Could not build static album bundle: ${String(err)}`);
    } finally {
      setStaticBusy(false);
    }
  };

  const handleSaveDestination = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!destName.trim() || !destEndpointUrl.trim() || !destBucket.trim()) {
      setError('Destination name, endpoint URL, and bucket are required.');
      return;
    }
    setDestSaving(true);
    setError(null);
    try {
      const created = await createShareDestination({
        name: destName.trim(),
        provider: 's3_r2',
        config: {
          endpoint_url: destEndpointUrl.trim(),
          bucket: destBucket.trim(),
          region: destRegion.trim() || 'auto',
          public_base_url: destPublicBaseUrl.trim() || undefined,
          access_key_id: destAccessKeyId.trim() || undefined,
          secret_access_key: destSecretKey.trim() || undefined,
        },
      });
      setDestinations((prev) => [...prev, created]);
      setSelectedDestinationId(created.id);
      setShowAddDestination(false);
      setDestName('');
      setDestEndpointUrl('');
      setDestBucket('');
      setDestRegion('auto');
      setDestPublicBaseUrl('');
      setDestAccessKeyId('');
      setDestSecretKey('');
    } catch (err) {
      setError(`Could not save S3/R2 destination: ${String(err)}`);
    } finally {
      setDestSaving(false);
    }
  };

  const handleDeleteDestination = async (destId: number) => {
    setError(null);
    try {
      await deleteShareDestination(destId);
      setDestinations((prev) => {
        const next = prev.filter((d) => d.id !== destId);
        if (selectedDestinationId === destId) {
          setSelectedDestinationId(next[0]?.id ?? null);
        }
        return next;
      });
    } catch (err) {
      setError(`Could not delete destination: ${String(err)}`);
    }
  };

  const handlePublishS3 = async () => {
    if (assetIds.length === 0 || selectedDestinationId === null) return;
    setS3PublishBusy(true);
    setError(null);
    setS3PublishResult(null);
    setCopiedPublishedUrl(false);
    try {
      const res = await publishShare({
        provider: 's3_r2',
        title: resolvedTitle,
        asset_ids: assetIds,
        destination_id: selectedDestinationId,
        strip_metadata: stripMetadata,
        bake_edits: bakeEdits,
        size_preset: sizePreset,
      });
      setS3PublishResult(res);
    } catch (err) {
      setError(`Could not publish to S3 / R2: ${String(err)}`);
    } finally {
      setS3PublishBusy(false);
    }
  };

  const fullCreatedShareUrl = createdLink ? resolveShareUrl(createdLink.share_url) : '';

  return (
    <>
      <div
        className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-xs p-4"
        role="dialog"
        aria-modal="true"
        aria-label="Share Photos"
        data-testid="share-modal-backdrop"
        onClick={onClose}
      >
        <div
          data-testid="share-modal"
          onClick={(e) => e.stopPropagation()}
          className="w-full max-w-3xl max-h-[90vh] flex flex-col border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] shadow-2xl mm-radius overflow-hidden text-xs"
        >
          {/* Selection Header */}
          <div className="shrink-0 px-5 py-3.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/55 space-y-3">
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-2.5 min-w-0">
                <div className="w-8 h-8 rounded-md bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/35 flex items-center justify-center shrink-0">
                  <Share2 className="w-4 h-4 text-[var(--mm-accent)]" />
                </div>
                <div className="min-w-0">
                  <h2 className="text-sm font-semibold text-[var(--mm-fg)] leading-tight">
                    Share {assetIds.length} {assetIds.length === 1 ? 'Photo' : 'Photos'}
                  </h2>
                  <p className="text-[11px] text-[var(--mm-fg-muted)]">
                    Privacy-first local exports, LAN links, and self-hosted albums
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={onClose}
                aria-label="Close Share modal"
                className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg-elevated)] mm-radius"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {/* Thumbnail Preview Strip + Editable Album Title */}
            <div className="flex flex-col sm:flex-row sm:items-center gap-3">
              <div
                data-testid="share-thumbnail-strip"
                className="flex items-center gap-1.5 shrink-0"
              >
                {previewIds.map((id) => {
                  const isCover = activeTab === 'link' && coverAssetId === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      onClick={() => {
                        if (activeTab === 'link') {
                          setCoverAssetId((prev) => (prev === id ? null : id));
                        }
                      }}
                      title={
                        activeTab === 'link'
                          ? isCover
                            ? 'Hero cover photo (click to reset to Auto-Best)'
                            : 'Click to set as Hero cover photo'
                          : undefined
                      }
                      className={`relative w-10 h-10 rounded overflow-hidden border bg-[var(--mm-bg)] shrink-0 ${
                        isCover
                          ? 'border-[var(--mm-accent)] ring-1 ring-[var(--mm-accent)]'
                          : 'border-[var(--mm-border)]'
                      } ${activeTab === 'link' ? 'cursor-pointer hover:border-[var(--mm-accent)]' : 'cursor-default'}`}
                    >
                      <img
                        src={shareProxyThumbUrl(id)}
                        alt={`Selected photo ${id}`}
                        loading="lazy"
                        className="w-full h-full object-cover"
                      />
                      {isCover && (
                        <span
                          aria-label="Cover photo"
                          className="absolute bottom-0 inset-x-0 bg-[var(--mm-accent)] text-[#0b0e14] text-[8px] font-bold uppercase text-center leading-tight"
                        >
                          Cover
                        </span>
                      )}
                    </button>
                  );
                })}
                {overflowCount > 0 && (
                  <span
                    data-testid="share-overflow-pill"
                    className="inline-flex items-center justify-center h-10 px-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[11px] font-mono-tabular font-medium text-[var(--mm-fg-muted)]"
                  >
                    +{overflowCount} more
                  </span>
                )}
              </div>

              <label className="flex-1 min-w-0 space-y-1">
                <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                  Album / Share Title
                </span>
                <input
                  type="text"
                  aria-label="Album or Share Title"
                  data-testid="share-title-input"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="Summer Weekend Highlights"
                  className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius text-[var(--mm-fg)]"
                />
              </label>
            </div>
          </div>

          {/* Shared Privacy & Quality Strip */}
          <div
            data-testid="share-privacy-strip"
            className="shrink-0 px-5 py-2.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg)]/30 flex flex-wrap items-center justify-between gap-3"
          >
            <div className="flex flex-wrap items-center gap-2.5">
              {/* Strip GPS & Camera Info toggle */}
              <button
                type="button"
                role="switch"
                aria-checked={stripMetadata}
                aria-label="Strip GPS & Camera Info"
                data-testid="toggle-strip-metadata"
                onClick={() => setStripMetadata((prev) => !prev)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 border mm-radius transition-colors font-medium ${
                  stripMetadata
                    ? 'border-[var(--mm-success)]/55 bg-[var(--mm-success)]/14 text-[var(--mm-success)]'
                    : 'border-[var(--mm-warning)]/55 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                }`}
              >
                {stripMetadata ? (
                  <ShieldCheck className="w-3.5 h-3.5 shrink-0" />
                ) : (
                  <ShieldAlert className="w-3.5 h-3.5 shrink-0" />
                )}
                <span>Strip GPS &amp; Camera Info</span>
                <span className="text-[10px] font-mono-tabular px-1.5 py-0.2 rounded bg-black/25">
                  {stripMetadata ? 'ON' : 'OFF'}
                </span>
              </button>

              {/* Include Edits & AI Cleanup toggle */}
              <button
                type="button"
                role="switch"
                aria-checked={bakeEdits}
                aria-label="Include Edits & AI Cleanup"
                data-testid="toggle-bake-edits"
                onClick={() => setBakeEdits((prev) => !prev)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 border mm-radius transition-colors font-medium ${
                  bakeEdits
                    ? 'border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/14 text-[var(--mm-accent)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Sparkles className="w-3.5 h-3.5 shrink-0" />
                <span>Include Edits &amp; AI Cleanup</span>
                <span className="text-[10px] font-mono-tabular px-1.5 py-0.2 rounded bg-black/25">
                  {bakeEdits ? 'ON' : 'OFF'}
                </span>
              </button>
            </div>

            {/* Size Preset Pills */}
            <div
              role="radiogroup"
              aria-label="Size Preset"
              data-testid="size-preset-group"
              className="inline-flex items-center p-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius"
            >
              {SIZE_PRESETS.map((preset) => {
                const selected = sizePreset === preset.value;
                return (
                  <button
                    key={preset.value}
                    type="button"
                    role="radio"
                    aria-checked={selected}
                    title={preset.hint}
                    data-testid={`size-preset-${preset.value}`}
                    onClick={() => setSizePreset(preset.value)}
                    className={`px-2.5 py-1 text-[11px] font-medium rounded-sm transition-colors ${
                      selected
                        ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                        : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                    }`}
                  >
                    {preset.label}
                  </button>
                );
              })}
            </div>
          </div>

          {/* Channel Tabs */}
          <div
            role="tablist"
            aria-label="Share Channels"
            className="shrink-0 px-5 pt-2.5 border-b border-[var(--mm-border)] flex items-center gap-1 overflow-x-auto bg-[var(--mm-bg)]/20"
          >
            {CHANNEL_TABS.map((tab) => {
              const Icon = tab.icon;
              const selected = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  data-testid={`share-tab-${tab.id}`}
                  onClick={() => {
                    setActiveTab(tab.id);
                    setError(null);
                    setRevealMessage(null);
                  }}
                  className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium border-b-2 transition-colors whitespace-nowrap -mb-px ${
                    selected
                      ? 'border-[var(--mm-accent)] text-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]'
                      : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  <Icon className="w-3.5 h-3.5 shrink-0" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          {/* Active Channel Content */}
          <div className="flex-1 overflow-y-auto p-5 space-y-4">
            {error && (
              <div
                role="alert"
                data-testid="share-modal-error"
                className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
              >
                {error}
              </div>
            )}

            {revealMessage && (
              <div
                data-testid="share-reveal-feedback"
                className="p-2.5 border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] mm-radius font-mono-tabular text-[11px]"
              >
                {revealMessage}
              </div>
            )}

            {/* TAB 1: QUICK SHARE */}
            {activeTab === 'quick' && (
              <div data-testid="share-panel-quick" className="space-y-3.5">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {/* Copy Image to Clipboard */}
                  <div className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius flex flex-col justify-between gap-3">
                    <div className="space-y-1">
                      <div className="flex items-center gap-2 font-semibold text-[var(--mm-fg)]">
                        <ClipboardCopy className="w-4 h-4 text-[var(--mm-accent)]" />
                        <span>Copy Image to Clipboard</span>
                      </div>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                        {isSinglePhoto
                          ? 'Copies a clean rendered image directly to your system clipboard to paste into chats or email.'
                          : 'Select a single photo to copy directly to your system clipboard.'}
                      </p>
                    </div>
                    <div className="space-y-2">
                      <button
                        type="button"
                        data-testid="quick-copy-clipboard-btn"
                        disabled={!isSinglePhoto || clipboardBusy}
                        onClick={() => void handleCopyClipboard()}
                        className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                      >
                        <ClipboardCopy className="w-3.5 h-3.5" />
                        <span>
                          {clipboardBusy ? 'Copying…' : 'Copy Image to Clipboard'}
                        </span>
                      </button>
                      {clipboardResult && (
                        <div
                          data-testid="clipboard-result"
                          className={`p-2 mm-radius text-[11px] flex items-center gap-1.5 border ${
                            clipboardResult.copied
                              ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)]'
                              : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]'
                          }`}
                        >
                          <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                          <span>
                            {clipboardResult.copied
                              ? `Copied to clipboard! (${formatBytes(clipboardResult.byte_size)})`
                              : clipboardResult.message}
                          </span>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Download ZIP Archive */}
                  <div className="p-3.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius flex flex-col justify-between gap-3">
                    <div className="space-y-1">
                      <div className="flex items-center gap-2 font-semibold text-[var(--mm-fg)]">
                        <Archive className="w-4 h-4 text-[var(--mm-accent)]" />
                        <span>Download .zip Archive</span>
                      </div>
                      <p className="text-[11px] text-[var(--mm-fg-muted)] leading-snug">
                        Bundles all {assetIds.length} selected{' '}
                        {assetIds.length === 1 ? 'photo' : 'photos'} with your current privacy and
                        size settings in one click.
                      </p>
                    </div>
                    <div className="space-y-2">
                      <button
                        type="button"
                        data-testid="quick-download-zip-btn"
                        disabled={assetIds.length === 0 || zipBusy}
                        onClick={() => void handleDownloadZip()}
                        className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 disabled:opacity-40 mm-radius"
                      >
                        <Download className="w-3.5 h-3.5" />
                        <span>{zipBusy ? 'Preparing ZIP…' : 'Download .zip Archive'}</span>
                      </button>
                      {zipResult && (
                        <div
                          data-testid="zip-download-result"
                          className="p-2 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius text-[11px] flex items-center gap-1.5"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5 shrink-0" />
                          <span className="truncate font-mono-tabular">
                            Downloaded {zipResult.filename} ({formatBytes(zipResult.byte_size)})
                          </span>
                        </div>
                      )}
                    </div>
                  </div>
                </div>

                {/* Export Clean Copies to Folder */}
                <div className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius space-y-3">
                  <div className="flex items-center justify-between gap-2 flex-wrap">
                    <div className="flex items-center gap-2 font-semibold text-[var(--mm-fg)]">
                      <HardDrive className="w-4 h-4 text-[var(--mm-accent)]" />
                      <span>Export Clean Copies to Folder</span>
                    </div>
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-[var(--mm-fg-muted)]">
                      <span>Format</span>
                      <select
                        aria-label="Export Output Format"
                        value={exportFormat}
                        onChange={(e) => setExportFormat(e.target.value as ShareOutputFormat)}
                        className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius text-[var(--mm-fg)] font-mono-tabular"
                      >
                        <option value="jpeg">JPEG</option>
                        <option value="png">PNG</option>
                        <option value="webp">WebP</option>
                      </select>
                    </label>
                  </div>

                  <div className="flex gap-2">
                    <input
                      type="text"
                      aria-label="Export Output Folder"
                      data-testid="quick-export-folder-input"
                      spellCheck={false}
                      value={exportOutputDir}
                      readOnly={Boolean(localDirHandle)}
                      onChange={(e) => {
                        setLocalDirHandle(null);
                        setExportOutputDir(e.target.value);
                      }}
                      placeholder={
                        isRemoteBrowserOrigin()
                          ? 'Click Browse… to pick a folder on this device…'
                          : 'Choose destination folder or leave blank for Mirrormere exports…'
                      }
                      className="flex-1 h-8 px-2.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                    <button
                      type="button"
                      data-testid="quick-export-browse-btn"
                      disabled={pickingFolder || exportBusy}
                      onClick={() =>
                        void handleBrowseFolder('quick_folder', 'Choose Export Destination Folder')
                      }
                      className="inline-flex items-center gap-1.5 px-3 h-8 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius shrink-0"
                    >
                      <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Browse…</span>
                    </button>
                    <button
                      type="button"
                      data-testid="quick-export-folder-btn"
                      disabled={assetIds.length === 0 || exportBusy}
                      onClick={() => void handleExportFolder()}
                      className="inline-flex items-center gap-1.5 px-3.5 h-8 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius shrink-0"
                    >
                      <span>
                        {exportBusy
                          ? exportProgress
                            ? `Exporting ${exportProgress.done}/${exportProgress.total}…`
                            : 'Exporting…'
                          : 'Export Clean Copies'}
                      </span>
                    </button>
                  </div>

                  {exportResult && (
                    <div
                      data-testid="quick-export-result"
                      className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius flex flex-wrap items-center justify-between gap-2"
                    >
                      <div className="space-y-0.5 min-w-0">
                        <div className="flex items-center gap-1.5 font-semibold">
                          <CheckCircle2 className="w-4 h-4 shrink-0" />
                          <span>
                            Exported {exportResult.exported_count}{' '}
                            {exportResult.exported_count === 1 ? 'file' : 'files'} (
                            {formatBytes(exportResult.total_bytes)})
                          </span>
                        </div>
                        <div className="font-mono-tabular text-[11px] text-[var(--mm-fg)] break-all">
                          {exportResult.output_dir}
                        </div>
                      </div>
                      {!exportResult.saved_locally && (
                        <button
                          type="button"
                          data-testid="quick-export-reveal-btn"
                          onClick={() => void handleRevealPath(exportResult.output_dir)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-success)]/60 bg-[var(--mm-bg)]/80 text-[var(--mm-fg)] hover:border-[var(--mm-accent)] mm-radius font-medium shrink-0"
                        >
                          <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                          <span>Reveal in File Manager</span>
                        </button>
                      )}
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* TAB 2: PUBLIC SHARE GALLERY (OCI EDGE / MIRRORMERE.APP) */}
            {activeTab === 'link' && (
              <form
                data-testid="share-panel-link"
                onSubmit={(e) => void handleCreateShareLink(e)}
                className="space-y-3.5"
              >
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <div>
                    <div className="flex items-center gap-2 flex-wrap">
                      <h3 className="font-semibold text-[var(--mm-fg)]">
                        Public Share Gallery
                      </h3>
                      {edgeStatus?.oci_configured ? (
                        <span
                          data-testid="share-oci-edge-pill"
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)]"
                        >
                          <Cloud className="w-3 h-3" />
                          <span>OCI Edge · 24/7 CDN</span>
                        </span>
                      ) : edgeStatus?.public_origin ? (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-mono-tabular border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]">
                          <Globe className="w-3 h-3 text-[var(--mm-accent)]" />
                          <span>{edgeStatus.public_origin.replace(/^https?:\/\//, '')}</span>
                        </span>
                      ) : null}
                    </div>
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Editorial justified gallery with instant WebP streaming, 0ms lightbox, OpenGraph
                      cards &amp; ZIP downloads. Click any thumbnail above to pick the Hero cover.
                    </p>
                  </div>
                  {onOpenSharedLinks && (
                    <button
                      type="button"
                      data-testid="manage-links-header-btn"
                      onClick={onOpenSharedLinks}
                      className="text-[11px] text-[var(--mm-accent)] hover:underline font-medium"
                    >
                      Manage all links
                    </button>
                  )}
                </div>

                {/* Editorial Theme Picker */}
                <div className="space-y-1.5">
                  <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)]">
                    <span className="inline-flex items-center gap-1">
                      <Palette className="w-3 h-3" />
                      <span>Gallery Theme</span>
                    </span>
                    {coverAssetId !== null && (
                      <span className="inline-flex items-center gap-1 text-[var(--mm-accent)] normal-case font-medium">
                        <Star className="w-3 h-3" />
                        <span>Custom hero cover selected</span>
                      </span>
                    )}
                  </div>
                  <div
                    role="radiogroup"
                    aria-label="Gallery Theme"
                    className="grid grid-cols-3 gap-2"
                  >
                    {GALLERY_THEMES.map((t) => {
                      const selected = linkTheme === t.id;
                      return (
                        <button
                          key={t.id}
                          type="button"
                          role="radio"
                          aria-checked={selected}
                          data-testid={`link-theme-${t.id}`}
                          onClick={() => setLinkTheme(t.id)}
                          className={`flex items-center gap-2.5 p-2 border mm-radius text-left transition-colors ${
                            selected
                              ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                              : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/50 hover:border-[var(--mm-accent)]/50'
                          }`}
                        >
                          <span
                            className="w-5 h-5 rounded-full border border-white/20 shrink-0 flex items-center justify-center"
                            style={{ backgroundColor: t.swatchBg }}
                          >
                            <span
                              className="w-2 h-2 rounded-full"
                              style={{ backgroundColor: t.swatchAccent }}
                            />
                          </span>
                          <span className="min-w-0">
                            <span className="block font-medium text-[var(--mm-fg)] leading-tight truncate">
                              {t.label}
                            </span>
                            <span className="block text-[10px] text-[var(--mm-fg-muted)] truncate">
                              {t.hint}
                            </span>
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Custom URL Slug & Personal Note */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <label className="space-y-1">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      Custom URL Slug (Optional)
                    </span>
                    <div className="flex items-center h-8 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus-within:border-[var(--mm-accent)] mm-radius overflow-hidden">
                      <span className="px-2 text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 h-full inline-flex items-center shrink-0">
                        /s/
                      </span>
                      <input
                        type="text"
                        aria-label="Custom URL Slug"
                        data-testid="link-slug-input"
                        spellCheck={false}
                        value={linkSlug}
                        onChange={(e) => setLinkSlug(e.target.value)}
                        placeholder="blank = private random token"
                        className="flex-1 min-w-0 h-full px-2 bg-transparent font-mono-tabular text-[11px] focus:outline-none text-[var(--mm-fg)]"
                      />
                    </div>
                  </label>

                  <label className="space-y-1">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      Album Note / Subtitle (Optional)
                    </span>
                    <input
                      type="text"
                      aria-label="Album Description"
                      data-testid="link-description-input"
                      value={linkDescription}
                      onChange={(e) => setLinkDescription(e.target.value)}
                      placeholder="Tap the heart on favorites you'd like printed!"
                      className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </label>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <label className="space-y-1">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      Optional Password
                    </span>
                    <input
                      type="password"
                      autoComplete="new-password"
                      aria-label="Share Link Password"
                      data-testid="link-password-input"
                      value={linkPassword}
                      onChange={(e) => setLinkPassword(e.target.value)}
                      placeholder="Leave blank for link-only access"
                      className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </label>

                  <label className="space-y-1">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      Link Expiry
                    </span>
                    <select
                      aria-label="Link Expiry"
                      data-testid="link-expiry-select"
                      value={linkExpiry}
                      onChange={(e) => setLinkExpiry(e.target.value)}
                      className="w-full h-8 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    >
                      {EXPIRY_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {opt.label}
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/50 mm-radius">
                  <div className="flex flex-wrap items-center gap-4">
                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="checkbox"
                        aria-label="Allow Downloads"
                        data-testid="link-allow-download-checkbox"
                        checked={allowDownload}
                        onChange={(e) => setAllowDownload(e.target.checked)}
                        className="accent-[var(--mm-accent)]"
                      />
                      <span className="font-medium text-[var(--mm-fg)]">Allow Downloads</span>
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        (single + .zip)
                      </span>
                    </label>

                    <label className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="checkbox"
                        aria-label="Allow Guest Favorites"
                        data-testid="link-allow-favorites-checkbox"
                        checked={allowFavorites}
                        onChange={(e) => setAllowFavorites(e.target.checked)}
                        className="accent-[var(--mm-accent)]"
                      />
                      <Heart className="w-3.5 h-3.5 text-[var(--mm-danger)]" />
                      <span className="font-medium text-[var(--mm-fg)]">Guest Favorites</span>
                    </label>
                  </div>

                  <button
                    type="submit"
                    data-testid="create-share-link-btn"
                    disabled={assetIds.length === 0 || linkBusy}
                    className="inline-flex items-center gap-1.5 px-4 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius shrink-0"
                  >
                    <Link2 className="w-3.5 h-3.5" />
                    <span>{linkBusy ? 'Rendering & Publishing…' : 'Create Share Link'}</span>
                  </button>
                </div>

                {createdLink && (
                  <div
                    data-testid="created-share-link-card"
                    className="p-3.5 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/10 mm-radius space-y-2.5"
                  >
                    <div className="flex items-center justify-between gap-2 flex-wrap">
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="flex items-center gap-1.5 font-semibold text-[var(--mm-success)]">
                          <CheckCircle2 className="w-4 h-4 shrink-0" />
                          <span>Share Link Ready</span>
                        </span>
                        {createdLink.edge_status === 'synced' && (
                          <span
                            data-testid="created-link-edge-badge"
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]"
                          >
                            <Cloud className="w-3 h-3" />
                            <span>Synced to OCI Edge</span>
                          </span>
                        )}
                        {createdLink.edge_status === 'bundled' && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]">
                            <span>Pre-rendered WebP Ready</span>
                          </span>
                        )}
                      </div>
                      {onOpenSharedLinks && (
                        <button
                          type="button"
                          data-testid="created-link-manage-all-btn"
                          onClick={onOpenSharedLinks}
                          className="text-[11px] text-[var(--mm-accent)] hover:underline font-medium"
                        >
                          Manage all links
                        </button>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        readOnly
                        aria-label="Generated Share Link URL"
                        data-testid="created-link-url-input"
                        spellCheck={false}
                        value={fullCreatedShareUrl}
                        className="flex-1 h-8 px-2.5 font-mono-tabular text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius text-[var(--mm-fg)]"
                      />
                      <button
                        type="button"
                        data-testid="created-link-copy-btn"
                        onClick={() => void handleCopyShareLinkUrl()}
                        className="inline-flex items-center gap-1.5 px-3 h-8 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius shrink-0"
                      >
                        {copiedLinkUrl ? (
                          <>
                            <Check className="w-3.5 h-3.5" />
                            <span>Copied!</span>
                          </>
                        ) : (
                          <>
                            <Copy className="w-3.5 h-3.5" />
                            <span>Copy Link</span>
                          </>
                        )}
                      </button>
                      <a
                        href={createdLink.share_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="created-link-open-btn"
                        className="inline-flex items-center gap-1.5 px-3 h-8 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shrink-0"
                      >
                        <ExternalLink className="w-3.5 h-3.5" />
                        <span>Open Album</span>
                      </a>
                    </div>
                  </div>
                )}
              </form>
            )}

            {/* TAB 3: GOOGLE PHOTOS */}
            {activeTab === 'google_photos' && (
              <div data-testid="share-panel-google-photos" className="space-y-4">
                <div className="p-3.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 mm-radius space-y-1.5">
                  <div className="flex items-center gap-2 font-semibold text-[var(--mm-fg)]">
                    <CloudUpload className="w-4 h-4 text-[var(--mm-accent)]" />
                    <span>Zero-OAuth Google Photos Handoff</span>
                  </div>
                  <p className="text-[11px] text-[var(--mm-fg)]/85 leading-relaxed">
                    Mirrormere prepares clean, edited, EXIF-controlled copies locally into a fresh
                    staging folder and opens <span className="font-mono-tabular">photos.google.com</span>{' '}
                    so you can drop them straight into an album in one step — no third-party OAuth
                    tokens or cloud credentials required.
                  </p>
                </div>

                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    data-testid="google-photos-prepare-btn"
                    disabled={assetIds.length === 0 || gphotosBusy}
                    onClick={() => void handleGooglePhotosHandoff()}
                    className="inline-flex items-center gap-2 px-4 py-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                  >
                    <CloudUpload className="w-4 h-4" />
                    <span>
                      {gphotosBusy
                        ? 'Preparing Batch…'
                        : 'Prepare Batch & Open Google Photos'}
                    </span>
                  </button>
                </div>

                {gphotosResult && (
                  <div
                    data-testid="google-photos-result"
                    className="p-3.5 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 mm-radius space-y-2.5"
                  >
                    <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-success)]">
                      <CheckCircle2 className="w-4 h-4 shrink-0" />
                      <span>
                        Staged {gphotosResult.exported_count}{' '}
                        {gphotosResult.exported_count === 1 ? 'photo' : 'photos'} (
                        {formatBytes(gphotosResult.total_bytes)})
                      </span>
                    </div>
                    <div
                      data-testid="google-photos-staged-path"
                      className="font-mono-tabular text-[11px] text-[var(--mm-fg)] bg-[var(--mm-bg)]/80 px-2.5 py-1.5 border border-[var(--mm-border)] mm-radius break-all"
                    >
                      {gphotosResult.output_dir}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        data-testid="google-photos-open-folder-btn"
                        onClick={() => void handleRevealPath(gphotosResult.output_dir)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius font-medium"
                      >
                        <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Open Folder</span>
                      </button>
                      <a
                        href={gphotosResult.handoff_url || 'https://photos.google.com'}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="google-photos-open-web-link"
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                      >
                        <ExternalLink className="w-3.5 h-3.5" />
                        <span>Open photos.google.com</span>
                      </a>
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* TAB 4: ENCRYPTED GALLERY */}
            {activeTab === 'encrypted' && (
              <form
                data-testid="share-panel-encrypted"
                onSubmit={(e) => void handlePublishEncrypted(e)}
                className="space-y-4"
              >
                <div className="p-3.5 border border-[var(--mm-success)]/40 bg-[var(--mm-success)]/10 mm-radius space-y-1">
                  <div className="flex items-center gap-2 font-semibold text-[var(--mm-success)]">
                    <Lock className="w-4 h-4 shrink-0" />
                    <span>Zero-Knowledge AES-256-GCM Static Gallery</span>
                  </div>
                  <p className="text-[11px] text-[var(--mm-fg)]/85 leading-relaxed">
                    Encrypts every photo locally with AES-256-GCM and outputs a standalone web
                    gallery that decrypts directly in the recipient&apos;s browser. Safe for any
                    untrusted static host or USB drive.
                  </p>
                </div>

                <div className="space-y-3">
                  <label className="block space-y-1">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      Gallery Passphrase (Required)
                    </span>
                    <input
                      type="password"
                      autoComplete="new-password"
                      aria-label="Encrypted Gallery Passphrase"
                      data-testid="encrypted-password-input"
                      value={encryptedPassword}
                      onChange={(e) => setEncryptedPassword(e.target.value)}
                      placeholder="Enter a strong passphrase…"
                      className="w-full h-8 px-2.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </label>

                  <div className="space-y-1">
                    <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                      Output Folder (Optional)
                    </span>
                    <div className="flex gap-2">
                      <input
                        type="text"
                        aria-label="Encrypted Gallery Output Folder"
                        data-testid="encrypted-output-dir-input"
                        spellCheck={false}
                        value={encryptedOutputDir}
                        onChange={(e) => setEncryptedOutputDir(e.target.value)}
                        placeholder="Leave blank for default Mirrormere exports folder…"
                        className="flex-1 h-8 px-2.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                      />
                      <button
                        type="button"
                        data-testid="encrypted-browse-btn"
                        disabled={pickingFolder || encryptedBusy}
                        onClick={() =>
                          void handleBrowseFolder('encrypted', 'Choose Encrypted Gallery Folder')
                        }
                        className="inline-flex items-center gap-1.5 px-3 h-8 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shrink-0"
                      >
                        <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Browse…</span>
                      </button>
                    </div>
                  </div>
                </div>

                <button
                  type="submit"
                  data-testid="encrypted-export-btn"
                  disabled={assetIds.length === 0 || encryptedBusy}
                  className="inline-flex items-center gap-1.5 px-4 py-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                >
                  <Lock className="w-3.5 h-3.5" />
                  <span>
                    {encryptedBusy ? 'Encrypting Gallery…' : 'Export Encrypted Gallery'}
                  </span>
                </button>

                {encryptedResult && (
                  <div
                    data-testid="encrypted-export-result"
                    className="p-3.5 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 mm-radius flex flex-wrap items-center justify-between gap-2"
                  >
                    <div className="space-y-0.5 min-w-0">
                      <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-success)]">
                        <CheckCircle2 className="w-4 h-4 shrink-0" />
                        <span>
                          Encrypted {encryptedResult.published_count}{' '}
                          {encryptedResult.published_count === 1 ? 'photo' : 'photos'}
                        </span>
                      </div>
                      <div className="text-[11px] text-[var(--mm-fg-muted)]">
                        {encryptedResult.message}
                      </div>
                      {encryptedResult.output_dir && (
                        <div className="font-mono-tabular text-[11px] text-[var(--mm-fg)] break-all">
                          {encryptedResult.output_dir}
                        </div>
                      )}
                    </div>
                    {encryptedResult.output_dir && (
                      <button
                        type="button"
                        data-testid="encrypted-reveal-btn"
                        onClick={() =>
                          encryptedResult.output_dir &&
                          void handleRevealPath(encryptedResult.output_dir)
                        }
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-success)]/60 bg-[var(--mm-bg)]/80 text-[var(--mm-fg)] hover:border-[var(--mm-accent)] mm-radius font-medium shrink-0"
                      >
                        <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                        <span>Reveal in File Manager</span>
                      </button>
                    )}
                  </div>
                )}
              </form>
            )}

            {/* TAB 5: HOSTED SERVER / S3 */}
            {activeTab === 'hosted' && (
              <div data-testid="share-panel-hosted" className="space-y-4">
                {/* Mode Toggle */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <button
                    type="button"
                    data-testid="hosted-mode-static"
                    onClick={() => {
                      setHostedMode('self_hosted_static');
                      setError(null);
                    }}
                    className={`p-3 border mm-radius text-left transition-colors space-y-0.5 ${
                      hostedMode === 'self_hosted_static'
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/40 hover:border-[var(--mm-fg-muted)]'
                    }`}
                  >
                    <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
                      <Globe className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>Self-Hosted Static Album Bundle</span>
                    </div>
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Generates clean index.html + photos/ ready for Caddy, Nginx, or any personal
                      server.
                    </p>
                  </button>

                  <button
                    type="button"
                    data-testid="hosted-mode-s3"
                    onClick={() => {
                      setHostedMode('s3_r2');
                      setError(null);
                    }}
                    className={`p-3 border mm-radius text-left transition-colors space-y-0.5 ${
                      hostedMode === 's3_r2'
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/40 hover:border-[var(--mm-fg-muted)]'
                    }`}
                  >
                    <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-fg)]">
                      <Server className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                      <span>S3 / Cloudflare R2 / Backblaze B2</span>
                    </div>
                    <p className="text-[11px] text-[var(--mm-fg-muted)]">
                      Publish directly to your own S3-compatible bucket with saved destinations.
                    </p>
                  </button>
                </div>

                {/* Self-Hosted Static Album Bundle */}
                {hostedMode === 'self_hosted_static' && (
                  <div
                    data-testid="hosted-static-section"
                    className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/45 mm-radius space-y-3"
                  >
                    <div className="space-y-1">
                      <span className="text-[10px] uppercase tracking-wider text-[var(--mm-fg-muted)] block">
                        Bundle Output Folder (Optional)
                      </span>
                      <div className="flex gap-2">
                        <input
                          type="text"
                          aria-label="Static Bundle Output Folder"
                          data-testid="static-output-dir-input"
                          spellCheck={false}
                          value={staticOutputDir}
                          onChange={(e) => setStaticOutputDir(e.target.value)}
                          placeholder="Choose folder or leave blank for default static exports…"
                          className="flex-1 h-8 px-2.5 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                        />
                        <button
                          type="button"
                          data-testid="static-browse-btn"
                          disabled={pickingFolder || staticBusy}
                          onClick={() =>
                            void handleBrowseFolder(
                              'self_hosted',
                              'Choose Static Album Bundle Folder',
                            )
                          }
                          className="inline-flex items-center gap-1.5 px-3 h-8 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius shrink-0"
                        >
                          <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>Browse…</span>
                        </button>
                      </div>
                    </div>

                    <button
                      type="button"
                      data-testid="static-publish-btn"
                      disabled={assetIds.length === 0 || staticBusy}
                      onClick={() => void handlePublishStatic()}
                      className="inline-flex items-center gap-1.5 px-4 py-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                    >
                      <Globe className="w-3.5 h-3.5" />
                      <span>
                        {staticBusy ? 'Building Bundle…' : 'Build Static Album Bundle'}
                      </span>
                    </button>

                    {staticResult && (
                      <div
                        data-testid="static-publish-result"
                        className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 mm-radius flex flex-wrap items-center justify-between gap-2"
                      >
                        <div className="space-y-0.5 min-w-0">
                          <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-success)]">
                            <CheckCircle2 className="w-4 h-4 shrink-0" />
                            <span>
                              Built bundle with {staticResult.published_count}{' '}
                              {staticResult.published_count === 1 ? 'photo' : 'photos'}
                            </span>
                          </div>
                          <div className="text-[11px] text-[var(--mm-fg-muted)]">
                            {staticResult.message}
                          </div>
                          {staticResult.output_dir && (
                            <div className="font-mono-tabular text-[11px] text-[var(--mm-fg)] break-all">
                              {staticResult.output_dir}
                            </div>
                          )}
                        </div>
                        {staticResult.output_dir && (
                          <button
                            type="button"
                            data-testid="static-reveal-btn"
                            onClick={() =>
                              staticResult.output_dir &&
                              void handleRevealPath(staticResult.output_dir)
                            }
                            className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-success)]/60 bg-[var(--mm-bg)]/80 text-[var(--mm-fg)] hover:border-[var(--mm-accent)] mm-radius font-medium shrink-0"
                          >
                            <FolderOpen className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                            <span>Reveal in File Manager</span>
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {/* S3 / R2 / B2 Destinations */}
                {hostedMode === 's3_r2' && (
                  <div
                    data-testid="hosted-s3-section"
                    className="p-4 border border-[var(--mm-border)] bg-[var(--mm-bg)]/45 mm-radius space-y-3"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-[var(--mm-fg)]">
                        Saved S3 / R2 Destinations
                      </span>
                      <button
                        type="button"
                        data-testid="s3-toggle-add-btn"
                        onClick={() => setShowAddDestination((prev) => !prev)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius"
                      >
                        <Plus className="w-3 h-3" />
                        <span>{showAddDestination ? 'Close Form' : 'Add Destination'}</span>
                      </button>
                    </div>

                    {showAddDestination && (
                      <form
                        data-testid="s3-add-destination-form"
                        onSubmit={(e) => void handleSaveDestination(e)}
                        className="p-3 border border-[var(--mm-accent)]/40 bg-[var(--mm-bg)]/70 mm-radius space-y-2.5"
                      >
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                          <label className="space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Destination Name
                            </span>
                            <input
                              type="text"
                              aria-label="Destination Name"
                              data-testid="s3-dest-name-input"
                              value={destName}
                              onChange={(e) => setDestName(e.target.value)}
                              placeholder="Cloudflare R2 Family"
                              className="w-full h-8 px-2 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Bucket
                            </span>
                            <input
                              type="text"
                              aria-label="S3 Bucket"
                              data-testid="s3-dest-bucket-input"
                              spellCheck={false}
                              value={destBucket}
                              onChange={(e) => setDestBucket(e.target.value)}
                              placeholder="shared-albums"
                              className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Endpoint URL
                            </span>
                            <input
                              type="text"
                              aria-label="S3 Endpoint URL"
                              data-testid="s3-dest-endpoint-input"
                              spellCheck={false}
                              value={destEndpointUrl}
                              onChange={(e) => setDestEndpointUrl(e.target.value)}
                              placeholder="https://account.r2.cloudflarestorage.com"
                              className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Public Base URL
                            </span>
                            <input
                              type="text"
                              aria-label="Public Base URL"
                              data-testid="s3-dest-public-url-input"
                              spellCheck={false}
                              value={destPublicBaseUrl}
                              onChange={(e) => setDestPublicBaseUrl(e.target.value)}
                              placeholder="https://albums.example.com"
                              className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Region
                            </span>
                            <input
                              type="text"
                              aria-label="S3 Region"
                              spellCheck={false}
                              value={destRegion}
                              onChange={(e) => setDestRegion(e.target.value)}
                              placeholder="auto"
                              className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                              Access Key ID
                            </span>
                            <input
                              type="text"
                              aria-label="Access Key ID"
                              spellCheck={false}
                              value={destAccessKeyId}
                              onChange={(e) => setDestAccessKeyId(e.target.value)}
                              className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          </label>
                        </div>
                        <label className="block space-y-1">
                          <span className="text-[10px] uppercase text-[var(--mm-fg-muted)] block">
                            Secret Access Key
                          </span>
                          <input
                            type="password"
                            autoComplete="new-password"
                            aria-label="Secret Access Key"
                            value={destSecretKey}
                            onChange={(e) => setDestSecretKey(e.target.value)}
                            className="w-full h-8 px-2 font-mono-tabular bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          />
                        </label>
                        <div className="flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setShowAddDestination(false)}
                            className="px-3 py-1 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)]"
                          >
                            Cancel
                          </button>
                          <button
                            type="submit"
                            data-testid="s3-save-dest-btn"
                            disabled={destSaving}
                            className="px-3 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] disabled:opacity-40 mm-radius"
                          >
                            {destSaving ? 'Saving…' : 'Save Destination'}
                          </button>
                        </div>
                      </form>
                    )}

                    {destinationsLoading ? (
                      <div className="py-4 text-center text-[var(--mm-fg-muted)] font-mono-tabular">
                        Loading destinations…
                      </div>
                    ) : destinations.length === 0 ? (
                      <div className="py-4 px-3 border border-dashed border-[var(--mm-border)] mm-radius text-center text-[var(--mm-fg-muted)]">
                        No S3 / R2 destinations configured yet. Click{' '}
                        <span className="text-[var(--mm-fg)] font-medium">Add Destination</span> to
                        connect a bucket.
                      </div>
                    ) : (
                      <div className="space-y-1.5">
                        {destinations.map((dest) => {
                          const selected = selectedDestinationId === dest.id;
                          const bucket =
                            typeof dest.config?.bucket === 'string' ? dest.config.bucket : '';
                          const endpoint =
                            typeof dest.config?.endpoint_url === 'string'
                              ? dest.config.endpoint_url
                              : '';
                          return (
                            <div
                              key={dest.id}
                              data-testid={`s3-destination-row-${dest.id}`}
                              onClick={() => setSelectedDestinationId(dest.id)}
                              className={`flex items-center justify-between gap-2 px-3 py-2 border mm-radius cursor-pointer transition-colors ${
                                selected
                                  ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/12'
                                  : 'border-[var(--mm-border)] bg-[var(--mm-bg)] hover:border-[var(--mm-fg-muted)]'
                              }`}
                            >
                              <div className="min-w-0">
                                <div className="font-medium text-[var(--mm-fg)] truncate">
                                  {dest.name}
                                </div>
                                <div className="font-mono-tabular text-[10px] text-[var(--mm-fg-muted)] truncate">
                                  {bucket}
                                  {bucket && endpoint ? ' · ' : ''}
                                  {endpoint}
                                </div>
                              </div>
                              <button
                                type="button"
                                aria-label={`Delete ${dest.name}`}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  void handleDeleteDestination(dest.id);
                                }}
                                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] shrink-0"
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    )}

                    <button
                      type="button"
                      data-testid="s3-publish-btn"
                      disabled={
                        assetIds.length === 0 || selectedDestinationId === null || s3PublishBusy
                      }
                      onClick={() => void handlePublishS3()}
                      className="inline-flex items-center gap-1.5 px-4 py-2 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                    >
                      <CloudUpload className="w-3.5 h-3.5" />
                      <span>{s3PublishBusy ? 'Publishing…' : 'Publish to S3 / R2'}</span>
                    </button>

                    {s3PublishResult && (
                      <div
                        data-testid="s3-publish-result"
                        className="p-3 border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/12 mm-radius space-y-2"
                      >
                        <div className="flex items-center gap-1.5 font-semibold text-[var(--mm-success)]">
                          <CheckCircle2 className="w-4 h-4 shrink-0" />
                          <span>
                            Published {s3PublishResult.published_count}{' '}
                            {s3PublishResult.published_count === 1 ? 'photo' : 'photos'}
                          </span>
                        </div>
                        <div className="text-[11px] text-[var(--mm-fg-muted)]">
                          {s3PublishResult.message}
                        </div>
                        {s3PublishResult.url && (
                          <div className="flex items-center gap-2">
                            <input
                              type="text"
                              readOnly
                              spellCheck={false}
                              value={s3PublishResult.url}
                              className="flex-1 h-8 px-2 font-mono-tabular text-[11px] bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
                            />
                            <button
                              type="button"
                              onClick={async () => {
                                if (!s3PublishResult.url) return;
                                const ok = await copyTextToClipboard(s3PublishResult.url);
                                if (ok) setCopiedPublishedUrl(true);
                              }}
                              className="inline-flex items-center gap-1 px-3 h-8 bg-[var(--mm-accent)] text-[#11121a] font-medium mm-radius"
                            >
                              {copiedPublishedUrl ? (
                                <>
                                  <Check className="w-3.5 h-3.5" />
                                  <span>Copied!</span>
                                </>
                              ) : (
                                <>
                                  <Copy className="w-3.5 h-3.5" />
                                  <span>Copy URL</span>
                                </>
                              )}
                            </button>
                            <a
                              href={s3PublishResult.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 px-3 h-8 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius"
                            >
                              <ExternalLink className="w-3.5 h-3.5" />
                              <span>Open</span>
                            </a>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Footer */}
          <div className="shrink-0 px-5 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/55 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-[11px] text-[var(--mm-fg-muted)]">
              <ImageIcon className="w-3.5 h-3.5 shrink-0" />
              <span>Originals stay untouched (read-only).</span>
            </div>
            <button
              type="button"
              onClick={onClose}
              className="px-3.5 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
            >
              Close
            </button>
          </div>
        </div>
      </div>

      <FolderPickerModal
        open={folderPickerTarget !== null}
        title="Choose Export Folder"
        initialPath={
          folderPickerTarget ? currentFolderForTarget(folderPickerTarget).trim() || undefined : undefined
        }
        selectLabel="Select Folder"
        onSelect={(path) => {
          if (folderPickerTarget) {
            applyFolderForTarget(folderPickerTarget, path);
          }
          setFolderPickerTarget(null);
        }}
        onClose={() => setFolderPickerTarget(null)}
      />
    </>
  );
}
