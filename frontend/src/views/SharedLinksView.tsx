import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  BarChart3,
  BookOpen,
  Calendar as CalendarIcon,
  Check,
  Clock,
  Cloud,
  CloudUpload,
  Copy,
  Download,
  ExternalLink,
  Eye,
  Heart,
  Image as ImageIcon,
  Link2,
  Lock,
  MessageSquare,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  Users,
} from 'lucide-react';
import {
  getSharesAnalyticsSummary,
  type ShareAnalyticsSummaryItem,
} from '../api/analytics';
import {
  printStudioApi,
  type CalendarProjectOut,
  type ShareGuestNoteOut,
} from '../api/printStudio';
import {
  getShareLinkFavorites,
  listShareLinks,
  resolveShareUrl,
  revokeShareLink,
  shareProxyThumbUrl,
  syncShareLinkEdge,
  type ShareLink,
  type ShareLinkFavoriteItem,
} from '../api/sharing';
import type { PhotoBookDetailOut } from '../api/types';
import { MiniSparkline, ShareAnalyticsDrawer } from './AnalyticsView';

export interface SharedLinksViewProps {
  onBack?: () => void;
  onOpenBook?: (bookId: number) => void;
  onCreatedBook?: (book: PhotoBookDetailOut) => void;
  onOpenCalendar?: (calendarId: number) => void;
  onCreatedCalendar?: (calendar: CalendarProjectOut) => void;
  onOpenAnalytics?: (shareLinkId?: number | null) => void;
}

type ShareLinkWithProofing = ShareLink & {
  pick_goal_count?: number | null;
};

type LinkFilter = 'all' | 'active' | 'revoked';

function formatShortDate(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleDateString(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  });
}

function formatNoteTimestamp(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

function formatPresetLabel(preset: string): string {
  const lower = preset.toLowerCase();
  if (lower === 'original') return 'Original';
  if (lower === '4k') return '4K';
  if (lower === '2k') return '2K';
  if (lower === 'compact') return 'Compact';
  return preset;
}

async function copyUrlToClipboard(url: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(url);
      return true;
    } catch {
      // fallback below
    }
  }
  if (typeof document !== 'undefined') {
    const el = document.createElement('textarea');
    el.value = url;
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

export function SharedLinksView({
  onBack,
  onOpenBook,
  onCreatedBook,
  onOpenCalendar,
  onCreatedCalendar,
  onOpenAnalytics,
}: SharedLinksViewProps) {
  const [links, setLinks] = useState<ShareLinkWithProofing[]>([]);
  const [analyticsByLink, setAnalyticsByLink] = useState<
    Record<number, ShareAnalyticsSummaryItem>
  >({});
  const [expandedAnalyticsId, setExpandedAnalyticsId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<LinkFilter>('all');
  const [copiedId, setCopiedId] = useState<number | null>(null);
  const [confirmingRevokeId, setConfirmingRevokeId] = useState<number | null>(null);
  const [revokingId, setRevokingId] = useState<number | null>(null);
  const [syncingId, setSyncingId] = useState<number | null>(null);
  const [expandedFavsId, setExpandedFavsId] = useState<number | null>(null);
  const [favsByLink, setFavsByLink] = useState<Record<number, ShareLinkFavoriteItem[]>>({});
  const [notesByLink, setNotesByLink] = useState<Record<number, ShareGuestNoteOut[]>>({});
  const [pickGoalByLink, setPickGoalByLink] = useState<Record<number, number | null>>({});
  const [favsLoadingId, setFavsLoadingId] = useState<number | null>(null);
  const [creatingBookLinkId, setCreatingBookLinkId] = useState<number | null>(null);
  const [creatingCalLinkId, setCreatingCalLinkId] = useState<number | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const loadLinks = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const [res, statsRes] = await Promise.all([
        listShareLinks(signal),
        getSharesAnalyticsSummary({ range: '30d' }, signal).catch(() => null),
      ]);
      setLinks((res.links ?? []) as ShareLinkWithProofing[]);
      if (statsRes?.shares) {
        const mapped: Record<number, ShareAnalyticsSummaryItem> = {};
        for (const [key, item] of Object.entries(statsRes.shares)) {
          const numId = Number(key);
          if (Number.isFinite(numId)) {
            mapped[numId] = item;
          }
        }
        setAnalyticsByLink(mapped);
      }
    } catch (err) {
      if (signal?.aborted) return;
      setError(`Could not load shared links: ${String(err)}`);
    } finally {
      if (!signal?.aborted) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadLinks(controller.signal);
    return () => controller.abort();
  }, [loadLinks]);

  const counts = useMemo(() => {
    let active = 0;
    let revoked = 0;
    let totalViews = 0;
    for (const link of links) {
      if (link.status === 'active') active += 1;
      if (link.status === 'revoked') revoked += 1;
      totalViews += link.view_count;
    }
    return { all: links.length, active, revoked, totalViews };
  }, [links]);

  const filteredLinks = useMemo(() => {
    if (filter === 'all') return links;
    return links.filter((link) => link.status === filter);
  }, [links, filter]);

  const handleCopyUrl = async (link: ShareLink) => {
    const fullUrl = resolveShareUrl(link.share_url);
    const ok = await copyUrlToClipboard(fullUrl);
    if (ok) {
      setCopiedId(link.id);
    }
  };

  const handleConfirmRevoke = async (link: ShareLink) => {
    setRevokingId(link.id);
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await revokeShareLink(link.id);
      setLinks((prev) =>
        prev.map((item) => (item.id === link.id ? (updated as ShareLinkWithProofing) : item)),
      );
      setConfirmingRevokeId(null);
      setStatusMessage(`Revoked "${link.title}". Public access has been disabled.`);
    } catch (err) {
      setError(`Could not revoke share link: ${String(err)}`);
    } finally {
      setRevokingId(null);
    }
  };

  const handleSyncEdge = async (link: ShareLink) => {
    setSyncingId(link.id);
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await syncShareLinkEdge(link.id);
      setLinks((prev) =>
        prev.map((item) => (item.id === link.id ? (updated as ShareLinkWithProofing) : item)),
      );
      setStatusMessage(`Synced "${link.title}" directly to OCI Edge.`);
    } catch (err) {
      setError(`Could not sync "${link.title}" to OCI Edge: ${String(err)}`);
    } finally {
      setSyncingId(null);
    }
  };

  const handleToggleFavoritesDrawer = async (link: ShareLinkWithProofing) => {
    if (expandedFavsId === link.id) {
      setExpandedFavsId(null);
      return;
    }
    setExpandedFavsId(link.id);
    setFavsLoadingId(link.id);
    setError(null);
    try {
      const [favsRes, notesRes] = await Promise.all([
        getShareLinkFavorites(link.id),
        printStudioApi.getShareNotes(link.id).catch(() => null),
      ]);
      setFavsByLink((prev) => ({ ...prev, [link.id]: favsRes.items ?? [] }));
      if (notesRes) {
        setNotesByLink((prev) => ({ ...prev, [link.id]: notesRes.notes ?? [] }));
        if (notesRes.pick_goal_count != null) {
          setPickGoalByLink((prev) => ({ ...prev, [link.id]: notesRes.pick_goal_count }));
        }
      }
    } catch (err) {
      setError(`Could not load guest favorites: ${String(err)}`);
    } finally {
      setFavsLoadingId(null);
    }
  };

  const handleCreateBookFromShare = async (link: ShareLinkWithProofing) => {
    setCreatingBookLinkId(link.id);
    setError(null);
    setStatusMessage(null);
    try {
      const book = await printStudioApi.createBookFromShare(link.id, {
        title: `${link.title} — Guest Picks`,
        include_guest_notes: true,
      });
      setStatusMessage(
        `Created Photo Book "${book.title}" with ${book.slot_count} guest pick(s).`,
      );
      onCreatedBook?.(book);
      onOpenBook?.(book.id);
    } catch (err) {
      setError(`Could not create photo book from guest picks: ${String(err)}`);
    } finally {
      setCreatingBookLinkId(null);
    }
  };

  const handleCreateCalendarFromShare = async (link: ShareLinkWithProofing) => {
    setCreatingCalLinkId(link.id);
    setError(null);
    setStatusMessage(null);
    try {
      const now = new Date();
      const targetYear = now.getMonth() >= 8 ? now.getFullYear() + 1 : now.getFullYear();
      const cal = await printStudioApi.createCalendarFromShare(link.id, {
        title: `${link.title} Calendar`,
        year: targetYear,
        start_month: 1,
      });
      setStatusMessage(`Created Photo Calendar "${cal.title}" (${cal.year}) from guest picks.`);
      onCreatedCalendar?.(cal);
      onOpenCalendar?.(cal.id);
    } catch (err) {
      setError(`Could not create calendar from guest picks: ${String(err)}`);
    } finally {
      setCreatingCalLinkId(null);
    }
  };

  return (
    <div
      data-testid="shared-links-view"
      className="h-full w-full flex flex-col bg-[var(--mm-bg)] text-[var(--mm-fg)] overflow-hidden"
    >
      {/* Header */}
      <header className="shrink-0 px-6 py-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          {onBack && (
            <button
              type="button"
              onClick={onBack}
              aria-label="Back"
              data-testid="shared-links-back-btn"
              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Back</span>
            </button>
          )}
          <div className="w-8 h-8 rounded-md bg-[var(--mm-accent)]/15 border border-[var(--mm-accent)]/35 flex items-center justify-center shrink-0">
            <Link2 className="w-4 h-4 text-[var(--mm-accent)]" />
          </div>
          <div className="min-w-0">
            <h1 className="text-base font-semibold text-[var(--mm-fg)] leading-tight">
              Shared Links
            </h1>
            <p className="text-xs text-[var(--mm-fg-muted)] font-mono-tabular">
              {counts.active} active · {counts.revoked} revoked · {counts.totalViews} total{' '}
              {counts.totalViews === 1 ? 'view' : 'views'}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {/* Filter Pills */}
          <div
            role="tablist"
            aria-label="Filter shared links"
            className="inline-flex items-center p-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg)] mm-radius text-xs"
          >
            {(
              [
                { id: 'all', label: `All (${counts.all})` },
                { id: 'active', label: `Active (${counts.active})` },
                { id: 'revoked', label: `Revoked (${counts.revoked})` },
              ] as const
            ).map((tab) => {
              const selected = filter === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  data-testid={`shared-links-filter-${tab.id}`}
                  onClick={() => setFilter(tab.id)}
                  className={`px-2.5 py-1 rounded-sm transition-colors ${
                    selected
                      ? 'bg-[var(--mm-accent)] text-[#11121a] font-semibold'
                      : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                  }`}
                >
                  {tab.label}
                </button>
              );
            })}
          </div>

          {onOpenAnalytics && (
            <button
              type="button"
              onClick={() => onOpenAnalytics(null)}
              data-testid="shared-links-open-analytics-btn"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 mm-radius font-medium"
            >
              <BarChart3 className="w-3.5 h-3.5" />
              <span>Analytics</span>
            </button>
          )}

          <button
            type="button"
            onClick={() => void loadLinks()}
            disabled={loading}
            aria-label="Refresh shared links"
            data-testid="shared-links-refresh-btn"
            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] disabled:opacity-50 mm-radius"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
            <span>Refresh</span>
          </button>
        </div>
      </header>

      {/* Body */}
      <div className="flex-1 overflow-y-auto px-6 py-5 space-y-3">
        {error && (
          <div
            role="alert"
            data-testid="shared-links-error"
            className="p-3 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius text-xs flex items-center justify-between gap-2"
          >
            <span>{error}</span>
            <button
              type="button"
              onClick={() => void loadLinks()}
              className="px-2.5 py-1 border border-[var(--mm-danger)]/50 mm-radius hover:bg-[var(--mm-danger)]/15 shrink-0"
            >
              Retry
            </button>
          </div>
        )}

        {statusMessage && (
          <div
            data-testid="shared-links-status"
            className="p-3 border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)] mm-radius text-xs"
          >
            {statusMessage}
          </div>
        )}

        {loading && links.length === 0 ? (
          <div className="py-16 text-center text-xs text-[var(--mm-fg-muted)] font-mono-tabular">
            Loading shared links…
          </div>
        ) : filteredLinks.length === 0 ? (
          <div
            data-testid="shared-links-empty"
            className="py-16 px-4 text-center border border-dashed border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/30 mm-radius space-y-2"
          >
            <Link2 className="w-8 h-8 mx-auto text-[var(--mm-fg-muted)] opacity-50" />
            <div className="text-sm font-medium text-[var(--mm-fg)]">
              {links.length === 0 ? 'No shared links yet' : `No ${filter} shared links`}
            </div>
            <p className="text-xs text-[var(--mm-fg-muted)] max-w-md mx-auto">
              Select photos in Timeline, Folders, or Loupe and open Share to create a private LAN or
              Tailscale album link.
            </p>
          </div>
        ) : (
          <div className="space-y-2.5">
            {filteredLinks.map((link) => {
              const isActive = link.status === 'active';
              const isRevoked = link.status === 'revoked';
              const isConfirming = confirmingRevokeId === link.id;
              const isRevoking = revokingId === link.id;
              const isSyncing = syncingId === link.id;
              const isCopied = copiedId === link.id;
              const favCount = link.favorite_count ?? 0;
              const pickGoalCount =
                pickGoalByLink[link.id] !== undefined
                  ? pickGoalByLink[link.id]
                  : (link.pick_goal_count ?? null);
              const pickProgressPct =
                pickGoalCount && pickGoalCount > 0
                  ? Math.min(100, Math.round((favCount / pickGoalCount) * 100))
                  : 0;
              const isFavsExpanded = expandedFavsId === link.id;
              const isAnalyticsExpanded = expandedAnalyticsId === link.id;
              const linkAnalytics = analyticsByLink[link.id];
              const favItems = favsByLink[link.id] ?? [];
              const guestNotes = notesByLink[link.id] ?? [];
              const isCreatingBook = creatingBookLinkId === link.id;
              const isCreatingCal = creatingCalLinkId === link.id;

              // Group guest proofing notes by asset_id cleanly
              const favNameByAsset = new Map<number, string>();
              for (const fi of favItems) {
                favNameByAsset.set(fi.asset_id, fi.filename);
              }
              const groupedNotes = new Map<
                number,
                { assetId: number; filename: string; notes: ShareGuestNoteOut[] }
              >();
              for (const note of guestNotes) {
                const existing = groupedNotes.get(note.asset_id);
                if (existing) {
                  existing.notes.push(note);
                } else {
                  groupedNotes.set(note.asset_id, {
                    assetId: note.asset_id,
                    filename:
                      note.filename ||
                      favNameByAsset.get(note.asset_id) ||
                      `Photo #${note.asset_id}`,
                    notes: [note],
                  });
                }
              }

              const showProofingPrintActions =
                favCount > 0 || (pickGoalCount != null && pickGoalCount > 0) || isFavsExpanded;

              return (
                <article
                  key={link.id}
                  data-testid={`shared-link-card-${link.id}`}
                  className={`p-3.5 border mm-radius bg-[var(--mm-bg-elevated)]/75 flex flex-col gap-3 transition-colors ${
                    isRevoked
                      ? 'border-[var(--mm-border)] opacity-75'
                      : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]/50'
                  }`}
                >
                  <div className="flex flex-col md:flex-row md:items-center gap-4">
                    {/* Cover Thumbnail */}
                    <div className="w-16 h-16 rounded overflow-hidden border border-[var(--mm-border)] bg-[var(--mm-bg)] shrink-0 flex items-center justify-center">
                      {link.cover_asset_id !== null ? (
                        <img
                          src={shareProxyThumbUrl(link.cover_asset_id)}
                          alt={link.title}
                          loading="lazy"
                          className="w-full h-full object-cover"
                        />
                      ) : (
                        <ImageIcon className="w-6 h-6 text-[var(--mm-fg-muted)] opacity-50" />
                      )}
                    </div>

                    {/* Metadata & Badges */}
                    <div className="flex-1 min-w-0 space-y-1.5">
                      <div className="flex items-center gap-2 flex-wrap">
                        <h2 className="text-sm font-semibold text-[var(--mm-fg)] truncate">
                          {link.title}
                        </h2>
                        <span
                          data-testid={`shared-link-status-${link.id}`}
                          className={`inline-flex items-center px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider rounded-full border ${
                            isActive
                              ? 'border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]'
                              : isRevoked
                                ? 'border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/15 text-[var(--mm-danger)]'
                                : 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                          }`}
                        >
                          {link.status}
                        </span>
                        {link.edge_status === 'synced' && (
                          <span
                            data-testid={`shared-link-edge-${link.id}`}
                            className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-semibold rounded-full border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]"
                          >
                            <Cloud className="w-3 h-3" />
                            <span>OCI Edge</span>
                          </span>
                        )}
                        {link.slug && (
                          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                            /s/{link.slug}
                          </span>
                        )}
                      </div>

                      {/* Counts row */}
                      <div className="flex items-center gap-3 flex-wrap text-xs text-[var(--mm-fg-muted)] font-mono-tabular">
                        <span>
                          {link.asset_count} {link.asset_count === 1 ? 'photo' : 'photos'}
                        </span>
                        <span className="inline-flex items-center gap-1">
                          <Eye className="w-3.5 h-3.5" />
                          <span>
                            {link.view_count} {link.view_count === 1 ? 'view' : 'views'}
                          </span>
                        </span>
                        {linkAnalytics && (
                          <>
                            <span
                              className="inline-flex items-center gap-1 text-[var(--mm-success)]"
                              title="Unique visitors over the last 30 days"
                            >
                              <Users className="w-3.5 h-3.5" />
                              <span>{linkAnalytics.unique_visitors} unique (30d)</span>
                            </span>
                            {linkAnalytics.total_downloads > 0 && (
                              <span
                                className="inline-flex items-center gap-1 text-[var(--mm-warning)]"
                                title={`${linkAnalytics.zip_downloads} ZIP · ${linkAnalytics.photo_downloads} single photo downloads (30d)`}
                              >
                                <Download className="w-3.5 h-3.5" />
                                <span>{linkAnalytics.total_downloads} dl</span>
                              </span>
                            )}
                            <span className="inline-flex items-center" title="14-day view trend">
                              <MiniSparkline
                                values={linkAnalytics.sparkline_14d}
                                width={60}
                                height={18}
                              />
                            </span>
                          </>
                        )}
                        {favCount > 0 ? (
                          <button
                            type="button"
                            data-testid={`shared-link-favs-btn-${link.id}`}
                            onClick={() => void handleToggleFavoritesDrawer(link)}
                            className="inline-flex items-center gap-1 text-[var(--mm-danger)] hover:underline font-medium"
                          >
                            <Heart className="w-3.5 h-3.5 fill-current" />
                            <span>
                              {favCount} {favCount === 1 ? 'favorite' : 'favorites'}
                            </span>
                          </button>
                        ) : (
                          isActive && (
                            <button
                              type="button"
                              data-testid={`shared-link-notes-btn-${link.id}`}
                              onClick={() => void handleToggleFavoritesDrawer(link)}
                              className="inline-flex items-center gap-1 text-[var(--mm-accent)] hover:underline font-sans text-[11px]"
                            >
                              <MessageSquare className="w-3 h-3" />
                              <span>Proofing &amp; Notes</span>
                            </button>
                          )
                        )}
                        <span>Created {formatShortDate(link.created_at)}</span>
                        <span className="px-1.5 py-0.2 rounded bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[10px]">
                          {formatPresetLabel(link.size_preset)}
                        </span>
                        {link.theme && link.theme !== 'obsidian' && (
                          <span className="px-1.5 py-0.2 rounded bg-[var(--mm-bg)] border border-[var(--mm-border)] text-[10px] capitalize">
                            {link.theme}
                          </span>
                        )}
                      </div>

                      {/* Guest Proofing Pick Goal Progress Bar */}
                      {pickGoalCount != null && pickGoalCount > 0 && (
                        <div
                          data-testid={`shared-link-pick-goal-${link.id}`}
                          className="max-w-md pt-1 space-y-1"
                        >
                          <div className="flex items-center justify-between text-[11px]">
                            <span className="font-medium text-[var(--mm-fg)]">
                              Guest Proofing Progress
                            </span>
                            <span
                              className={`font-mono-tabular font-semibold ${
                                favCount >= pickGoalCount
                                  ? 'text-[var(--mm-success)]'
                                  : 'text-[var(--mm-accent)]'
                              }`}
                            >
                              {favCount} / {pickGoalCount} picks selected
                            </span>
                          </div>
                          <div
                            role="progressbar"
                            aria-valuenow={favCount}
                            aria-valuemin={0}
                            aria-valuemax={pickGoalCount}
                            aria-label="Guest proofing pick progress"
                            className="h-1.5 w-full rounded-full bg-[var(--mm-bg)] border border-[var(--mm-border)] overflow-hidden"
                          >
                            <div
                              style={{ width: `${pickProgressPct}%` }}
                              className={`h-full transition-all duration-300 ${
                                favCount >= pickGoalCount
                                  ? 'bg-[var(--mm-success)]'
                                  : 'bg-[var(--mm-accent)]'
                              }`}
                            />
                          </div>
                        </div>
                      )}

                      {/* Privacy Badges */}
                      <div className="flex items-center gap-1.5 flex-wrap text-[11px]">
                        {link.strip_metadata ? (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)]">
                            <ShieldCheck className="w-3 h-3" />
                            <span>GPS Stripped</span>
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]">
                            <ShieldAlert className="w-3 h-3" />
                            <span>EXIF Included</span>
                          </span>
                        )}

                        {link.has_password && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-[var(--mm-accent)]/45 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]">
                            <Lock className="w-3 h-3" />
                            <span>Password</span>
                          </span>
                        )}

                        {link.expires_at && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]">
                            <Clock className="w-3 h-3" />
                            <span>Expires {formatShortDate(link.expires_at)}</span>
                          </span>
                        )}
                      </div>
                    </div>

                    {/* Actions */}
                    <div className="flex items-center gap-2 flex-wrap shrink-0 text-xs">
                      <button
                        type="button"
                        data-testid={`shared-link-analytics-${link.id}`}
                        onClick={() =>
                          setExpandedAnalyticsId((prev) => (prev === link.id ? null : link.id))
                        }
                        className={`inline-flex items-center gap-1.5 px-3 py-1.5 border mm-radius font-medium transition-colors ${
                          isAnalyticsExpanded
                            ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/16 text-[var(--mm-accent)]'
                            : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
                        }`}
                      >
                        <BarChart3 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Analytics</span>
                      </button>

                      <button
                        type="button"
                        data-testid={`shared-link-copy-${link.id}`}
                        onClick={() => void handleCopyUrl(link)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius font-medium"
                      >
                        {isCopied ? (
                          <>
                            <Check className="w-3.5 h-3.5 text-[var(--mm-success)]" />
                            <span className="text-[var(--mm-success)]">Copied!</span>
                          </>
                        ) : (
                          <>
                            <Copy className="w-3.5 h-3.5" />
                            <span>Copy URL</span>
                          </>
                        )}
                      </button>

                      {isActive && (
                        <button
                          type="button"
                          data-testid={`shared-link-sync-${link.id}`}
                          disabled={isSyncing}
                          onClick={() => void handleSyncEdge(link)}
                          title="Rebuild pre-rendered WebP bundle and push directly to OCI Edge"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius font-medium"
                        >
                          <CloudUpload className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>{isSyncing ? 'Syncing…' : 'Sync OCI'}</span>
                        </button>
                      )}

                      {isActive ? (
                        <a
                          href={link.share_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          data-testid={`shared-link-preview-${link.id}`}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius font-medium"
                        >
                          <ExternalLink className="w-3.5 h-3.5" />
                          <span>Open Preview</span>
                        </a>
                      ) : (
                        <span
                          aria-disabled="true"
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-border)] bg-[var(--mm-bg)]/40 text-[var(--mm-fg-muted)] opacity-50 mm-radius cursor-not-allowed"
                        >
                          <ExternalLink className="w-3.5 h-3.5" />
                          <span>Open Preview</span>
                        </span>
                      )}

                      {isActive && !isConfirming && (
                        <button
                          type="button"
                          data-testid={`shared-link-revoke-${link.id}`}
                          onClick={() => setConfirmingRevokeId(link.id)}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 border border-[var(--mm-danger)]/45 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/20 mm-radius font-medium"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                          <span>Revoke</span>
                        </button>
                      )}

                      {isActive && isConfirming && (
                        <div
                          data-testid={`shared-link-revoke-confirm-group-${link.id}`}
                          className="inline-flex items-center gap-1.5 p-1 border border-[var(--mm-danger)]/60 bg-[var(--mm-danger)]/12 mm-radius"
                        >
                          <button
                            type="button"
                            data-testid={`shared-link-confirm-revoke-${link.id}`}
                            disabled={isRevoking}
                            onClick={() => void handleConfirmRevoke(link)}
                            className="px-2.5 py-1 bg-[var(--mm-danger)] text-[#11121a] font-semibold rounded-sm hover:opacity-90 disabled:opacity-50"
                          >
                            {isRevoking ? 'Revoking…' : 'Confirm Revoke'}
                          </button>
                          <button
                            type="button"
                            data-testid={`shared-link-cancel-revoke-${link.id}`}
                            disabled={isRevoking}
                            onClick={() => setConfirmingRevokeId(null)}
                            className="px-2 py-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
                          >
                            Cancel
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Proofing -> Print Studio 1-Click Actions */}
                  {showProofingPrintActions && (
                    <div className="pt-2 border-t border-[var(--mm-border)]/70 flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        Turn guest favorites &amp; notes directly into a print project:
                      </span>
                      <div className="flex items-center gap-2 flex-wrap">
                        <button
                          type="button"
                          data-testid={`shared-link-create-book-${link.id}`}
                          disabled={isCreatingBook || isCreatingCal}
                          onClick={() => void handleCreateBookFromShare(link)}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/20 disabled:opacity-50 mm-radius font-medium"
                        >
                          <BookOpen className="w-3.5 h-3.5" />
                          <span>
                            {isCreatingBook
                              ? 'Creating Book…'
                              : 'Create Photo Book from Guest Picks'}
                          </span>
                        </button>

                        <button
                          type="button"
                          data-testid={`shared-link-create-calendar-${link.id}`}
                          disabled={isCreatingBook || isCreatingCal}
                          onClick={() => void handleCreateCalendarFromShare(link)}
                          className="inline-flex items-center gap-1.5 px-2.5 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] disabled:opacity-50 mm-radius font-medium"
                        >
                          <CalendarIcon className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                          <span>
                            {isCreatingCal
                              ? 'Creating Calendar…'
                              : 'Create Calendar from Guest Picks'}
                          </span>
                        </button>
                      </div>
                    </div>
                  )}

                  {/* Expandable Per-Share Analytics Drawer */}
                  {isAnalyticsExpanded && (
                    <ShareAnalyticsDrawer
                      linkId={link.id}
                      linkTitle={link.title}
                      onClose={() => setExpandedAnalyticsId(null)}
                      onOpenFullAnalytics={
                        onOpenAnalytics ? (sid) => onOpenAnalytics(sid) : undefined
                      }
                    />
                  )}

                  {/* Expandable Guest Favorites & Proofing Notes Drawer */}
                  {isFavsExpanded && (
                    <div
                      data-testid={`shared-link-favs-drawer-${link.id}`}
                      className="pt-3 border-t border-[var(--mm-border)] space-y-3"
                    >
                      <div className="space-y-2">
                        <div className="text-[11px] font-semibold text-[var(--mm-fg-muted)] uppercase tracking-wider">
                          Guest Favorite Picks
                        </div>
                        {favsLoadingId === link.id ? (
                          <div className="text-xs text-[var(--mm-fg-muted)]">Loading picks…</div>
                        ) : favItems.length === 0 ? (
                          <div className="text-xs text-[var(--mm-fg-muted)]">
                            No favorites yet.
                          </div>
                        ) : (
                          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">
                            {favItems.map((fi) => (
                              <div
                                key={fi.asset_id}
                                className="flex items-center gap-2 p-1.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/70"
                              >
                                <img
                                  src={shareProxyThumbUrl(fi.asset_id)}
                                  alt={fi.filename}
                                  loading="lazy"
                                  className="w-10 h-10 object-cover rounded shrink-0"
                                />
                                <div className="min-w-0 flex-1">
                                  <div className="text-[11px] font-medium text-[var(--mm-fg)] truncate">
                                    {fi.filename}
                                  </div>
                                  <div className="text-[10px] text-[var(--mm-danger)] truncate">
                                    ♥ {fi.count} · {fi.visitors.join(', ')}
                                  </div>
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>

                      {/* Guest Proofing Notes grouped cleanly per photo */}
                      {favsLoadingId !== link.id && (
                        <div
                          data-testid={`shared-link-notes-section-${link.id}`}
                          className="pt-2 border-t border-[var(--mm-border)]/70 space-y-2"
                        >
                          <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[var(--mm-fg-muted)] uppercase tracking-wider">
                            <MessageSquare className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                            <span>Guest Proofing Notes ({guestNotes.length})</span>
                          </div>

                          {groupedNotes.size === 0 ? (
                            <div className="text-xs text-[var(--mm-fg-muted)]">
                              No guest notes yet.
                            </div>
                          ) : (
                            <div className="space-y-2">
                              {Array.from(groupedNotes.values()).map((group) => (
                                <div
                                  key={group.assetId}
                                  data-testid={`shared-link-note-group-${link.id}-${group.assetId}`}
                                  className="p-2.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg)]/75 flex items-start gap-2.5"
                                >
                                  <img
                                    src={shareProxyThumbUrl(group.assetId)}
                                    alt={group.filename}
                                    loading="lazy"
                                    className="w-10 h-10 object-cover rounded shrink-0 border border-[var(--mm-border)]"
                                  />
                                  <div className="min-w-0 flex-1 space-y-1.5">
                                    <div className="text-[11px] font-semibold text-[var(--mm-fg)] truncate">
                                      {group.filename}
                                    </div>
                                    <ul className="space-y-1">
                                      {group.notes.map((note) => (
                                        <li
                                          key={note.id}
                                          className="text-xs text-[var(--mm-fg)] bg-[var(--mm-bg-elevated)]/70 px-2 py-1 rounded border border-[var(--mm-border)]/60"
                                        >
                                          <div className="flex items-center justify-between gap-2 text-[10px] text-[var(--mm-fg-muted)] mb-0.5">
                                            <span className="font-semibold text-[var(--mm-accent)]">
                                              {note.guest_name?.trim() || 'Guest'}
                                            </span>
                                            <span className="font-mono-tabular">
                                              {formatNoteTimestamp(note.created_at)}
                                            </span>
                                          </div>
                                          <p className="text-[11px] leading-snug">
                                            {note.note_text}
                                          </p>
                                        </li>
                                      ))}
                                    </ul>
                                  </div>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
