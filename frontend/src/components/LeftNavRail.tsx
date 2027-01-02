import { useState } from 'react';
import {
  Activity,
  BarChart3,
  BookOpen,
  CalendarHeart,
  Compass,
  Copy,
  FolderKanban,
  FolderTree,
  HardDriveDownload,
  HelpCircle,
  Images,
  Inbox,
  Link2,
  LogOut,
  Map as MapIcon,
  Menu,
  MessageSquare,
  Search,
  Settings,
  Sparkles,
  Upload,
  Users,
  X,
} from 'lucide-react';
import type { NavView } from '../keyboard/useVimRouter';
import { useAppStore } from '../stores/appStore';

interface LeftNavRailProps {
  activeView: NavView;
  onSelectView: (view: NavView) => void;
  onOpenCommandSearch: () => void;
  onOpenAsk?: () => void;
  onOpenPipeline: () => void;
  onOpenHelp: () => void;
  onOpenSettings: () => void;
  onOpenCardImport?: () => void;
  pipelineActiveCount?: number;
  inboxCount?: number;
  isRemote?: boolean;
  readOnly?: boolean;
  onLogout?: () => void;
  onTriggerMobileUpload?: () => void;
}

interface NavItemConfig {
  id: NavView;
  label: string;
  ariaLabel: string;
  title: string;
  shortcut: string;
  icon: typeof Images;
  section: 'library' | 'explore' | 'studio';
}

const NAV_ITEMS: NavItemConfig[] = [
  // Library
  {
    id: 'timeline',
    label: 'Photos',
    ariaLabel: 'Photos (Timeline)',
    title: 'Photos (g t)',
    shortcut: 'g t',
    icon: Images,
    section: 'library',
  },
  {
    id: 'inbox',
    label: 'Inbox',
    ariaLabel: 'Inbox',
    title: 'Inbox (g i)',
    shortcut: 'g i',
    icon: Inbox,
    section: 'library',
  },
  {
    id: 'folders',
    label: 'Folders',
    ariaLabel: 'Folders',
    title: 'Folders (g l)',
    shortcut: 'g l',
    icon: FolderTree,
    section: 'library',
  },
  // Explore
  {
    id: 'people',
    label: 'People',
    ariaLabel: 'People',
    title: 'People (g f)',
    shortcut: 'g f',
    icon: Users,
    section: 'explore',
  },
  {
    id: 'map',
    label: 'Map',
    ariaLabel: 'Map',
    title: 'Map (g m)',
    shortcut: 'g m',
    icon: MapIcon,
    section: 'explore',
  },
  {
    id: 'collections',
    label: 'Collections',
    ariaLabel: 'Albums & Collections',
    title: 'Albums & Memories (g c)',
    shortcut: 'g c',
    icon: FolderKanban,
    section: 'explore',
  },
  {
    id: 'on_this_day',
    label: 'Memories',
    ariaLabel: 'Memories (On This Day)',
    title: 'On This Day Memories (g o)',
    shortcut: 'g o',
    icon: CalendarHeart,
    section: 'explore',
  },
  {
    id: 'trips',
    label: 'Trips',
    ariaLabel: 'Trips',
    title: 'Trips (g r)',
    shortcut: 'g r',
    icon: Compass,
    section: 'explore',
  },
  // Studio & Hygiene
  {
    id: 'books',
    label: 'Studio',
    ariaLabel: 'Print Studio (Photo Books)',
    title: 'Print Studio — Photo Books (g b)',
    shortcut: 'g b',
    icon: BookOpen,
    section: 'studio',
  },
  {
    id: 'duplicates',
    label: 'Duplicates',
    ariaLabel: 'Clean Up (Duplicates & Clutter)',
    title: 'Clean Up — Duplicates & Clutter (g d)',
    shortcut: 'g d',
    icon: Copy,
    section: 'studio',
  },
];

const MOBILE_PRIMARY_IDS: NavView[] = ['timeline', 'map', 'inbox', 'people'];

export function LeftNavRail({
  activeView,
  onSelectView,
  onOpenCommandSearch,
  onOpenAsk,
  onOpenPipeline,
  onOpenHelp,
  onOpenSettings,
  onOpenCardImport,
  pipelineActiveCount = 0,
  inboxCount = 0,
  isRemote = false,
  readOnly = false,
  onLogout,
  onTriggerMobileUpload,
}: LeftNavRailProps) {
  const [mobileMoreOpen, setMobileMoreOpen] = useState(false);
  const setCardImportOpen = useAppStore((s) => s.setCardImportOpen);

  const handleOpenCardImport = () => {
    setCardImportOpen(true);
    onOpenCardImport?.();
  };

  const libraryItems = NAV_ITEMS.filter((i) => i.section === 'library');
  const exploreItems = NAV_ITEMS.filter((i) => i.section === 'explore');
  const studioItems = NAV_ITEMS.filter((i) => i.section === 'studio');

  const mobilePrimaryItems = NAV_ITEMS.filter((item) => MOBILE_PRIMARY_IDS.includes(item.id));
  const mobileOverflowItems = NAV_ITEMS.filter((item) => !MOBILE_PRIMARY_IDS.includes(item.id));

  const renderDesktopItem = (item: NavItemConfig) => {
    const Icon = item.icon;
    const active = activeView === item.id;
    return (
      <button
        key={item.id}
        type="button"
        onClick={() => onSelectView(item.id)}
        aria-label={item.ariaLabel}
        aria-current={active ? 'page' : undefined}
        title={item.title}
        data-testid={`nav-${item.id}`}
        className={`group relative w-full py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius border transition-colors ${
          active
            ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
            : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
        }`}
      >
        <Icon className="w-4 h-4 shrink-0" />
        {item.id === 'inbox' && inboxCount > 0 && (
          <span
            data-testid="nav-inbox-count"
            className="absolute top-1 right-1.5 min-w-[16px] h-[15px] px-1 rounded-full bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] font-mono-tabular text-[0.6875rem] font-semibold flex items-center justify-center leading-none"
          >
            {inboxCount > 99 ? '99+' : inboxCount}
          </span>
        )}
        <span className="text-[0.6875rem] font-medium leading-tight whitespace-nowrap">
          {item.label}
        </span>
      </button>
    );
  };

  return (
    <>
      <aside
        aria-label="Primary navigation"
        data-testid="left-nav-rail"
        className="hidden md:flex w-[72px] shrink-0 h-full border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 flex-col items-center justify-between py-2 select-none"
      >
        {/* Top: Brand + Calmly Grouped Primary Views */}
        <div className="flex flex-col items-center gap-1 w-full px-1 overflow-y-auto min-h-0 flex-1">
          <button
            type="button"
            onClick={() => onSelectView('timeline')}
            title="Mirrormere"
            aria-label="Mirrormere Home"
            data-testid="nav-brand-button"
            className="w-9 h-9 mb-1 shrink-0 flex items-center justify-center rounded-md border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]"
          >
            <Sparkles className="w-4 h-4" />
          </button>

          {/* Prominent Import SD Card CTA */}
          {!readOnly && (
            <button
              type="button"
              onClick={handleOpenCardImport}
              aria-label="Import SD Card"
              title="Import SD Card / Camera Shoot"
              data-testid="nav-import-sd-card"
              className="w-full py-1.5 mb-1 shrink-0 flex flex-col items-center justify-center gap-0.5 mm-radius border border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/14 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)] hover:text-[var(--mm-accent-fg)] transition-colors"
            >
              <HardDriveDownload className="w-4 h-4 shrink-0" />
              <span className="text-[0.6875rem] font-semibold leading-tight whitespace-nowrap">
                Import
              </span>
            </button>
          )}

          {/* Library */}
          <div className="w-full flex flex-col gap-0.5">{libraryItems.map(renderDesktopItem)}</div>

          <div className="w-9 h-px bg-[var(--mm-border)]/70 my-1 shrink-0" aria-hidden="true" />

          {/* Explore (People, Map, Albums & Memories, Trips) */}
          <div className="w-full flex flex-col gap-0.5">{exploreItems.map(renderDesktopItem)}</div>

          <div className="w-9 h-px bg-[var(--mm-border)]/70 my-1 shrink-0" aria-hidden="true" />

          {/* Studio, Clean Up & Shared Links */}
          <div className="w-full flex flex-col gap-0.5">
            {studioItems.map(renderDesktopItem)}
            <button
              type="button"
              onClick={() => onSelectView('shared_links')}
              aria-label="Shared Links"
              aria-current={activeView === 'shared_links' ? 'page' : undefined}
              title="Shared Links (g s)"
              data-testid="nav-shared-links"
              className={`w-full py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius border transition-colors ${
                activeView === 'shared_links'
                  ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                  : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
              }`}
            >
              <Link2 className="w-4 h-4 shrink-0" />
              <span className="text-[0.6875rem] font-medium leading-tight whitespace-nowrap">
                Shares
              </span>
            </button>
            <button
              type="button"
              onClick={() => onSelectView('analytics')}
              aria-label="Analytics and Usage"
              aria-current={activeView === 'analytics' ? 'page' : undefined}
              title="Analytics & Usage (g a)"
              data-testid="nav-analytics"
              className={`w-full py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius border transition-colors ${
                activeView === 'analytics'
                  ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                  : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
              }`}
            >
              <BarChart3 className="w-4 h-4 shrink-0" />
              <span className="text-[0.6875rem] font-medium leading-tight whitespace-nowrap">
                Analytics
              </span>
            </button>
          </div>
        </div>

        {/* Bottom: Ask, Command Search, Pipeline, Help, Settings, Sign Out */}
        <div className="flex flex-col items-center gap-1 w-full px-1 pt-2 shrink-0 border-t border-[var(--mm-border)]/70">
          {onOpenAsk && (
            <button
              type="button"
              onClick={onOpenAsk}
              aria-label="Ask Mirrormere"
              title="Ask Mirrormere (a)"
              data-testid="nav-ask-button"
              className="w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-accent)]/50 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 transition-colors"
            >
              <MessageSquare className="w-4 h-4" data-testid="nav-ask-icon" />
            </button>
          )}
          <button
            type="button"
            onClick={onOpenCommandSearch}
            aria-label="Search and Filters"
            title="Search & Filters (Ctrl+K)"
            className="w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-accent)]/50 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] transition-colors"
          >
            <Search className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={onOpenPipeline}
            aria-label="Open background tasks"
            title="Background Tasks (g p)"
            data-testid="nav-pipeline-button"
            className="relative w-full py-1 flex flex-col items-center justify-center gap-0.5 mm-radius border border-transparent hover:border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
          >
            <Activity className="w-4 h-4" />
            {pipelineActiveCount > 0 && (
              <>
                <span className="absolute top-1 right-2 w-1.5 h-1.5 rounded-full bg-[var(--mm-accent)]" />
                <span
                  data-testid="topbar-pipeline-count"
                  className="font-mono-tabular tabular-nums text-[0.6875rem] leading-none text-[var(--mm-accent)]"
                >
                  {pipelineActiveCount.toLocaleString()}
                </span>
              </>
            )}
          </button>
          <button
            type="button"
            onClick={() => onSelectView('help')}
            aria-label="Help and Reference"
            aria-current={activeView === 'help' ? 'page' : undefined}
            title="Help & Reference Guide (/help)"
            data-testid="nav-help-guide"
            className={`w-9 h-8 flex items-center justify-center mm-radius border transition-colors ${
              activeView === 'help'
                ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                : 'border-transparent hover:border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
            }`}
          >
            <BookOpen className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={onOpenHelp}
            aria-label="Shortcuts Guide"
            title="Shortcuts (?)"
            className="w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
          >
            <HelpCircle className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={onOpenSettings}
            aria-label="App Settings"
            title="Settings (, or Ctrl+,)"
            className="w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
          >
            <Settings className="w-4 h-4" />
          </button>
          {isRemote && onLogout && (
            <button
              type="button"
              onClick={onLogout}
              aria-label="Sign Out"
              title="Sign Out"
              data-testid="nav-logout-button"
              className="w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-danger)]/50 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)] transition-colors"
            >
              <LogOut className="w-4 h-4" />
            </button>
          )}
        </div>
      </aside>

      {/* Mobile Overflow Sheet (< 768px) */}
      {mobileMoreOpen && (
        <div
          className="md:hidden fixed inset-0 z-40 bg-[var(--mm-scrim)] flex items-end"
          onClick={() => setMobileMoreOpen(false)}
          data-testid="mobile-more-sheet"
        >
          <div
            className="w-full bg-[var(--mm-bg-elevated)] border-t border-[var(--mm-border)] rounded-t-2xl p-4 pb-6 space-y-3 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 mm-text-base font-semibold">
                <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>More Views &amp; Actions</span>
              </div>
              <button
                type="button"
                aria-label="Close menu"
                onClick={() => setMobileMoreOpen(false)}
                className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="grid grid-cols-3 gap-2">
              {!readOnly && (
                <button
                  type="button"
                  data-testid="mobile-import-sd-btn"
                  onClick={() => {
                    setMobileMoreOpen(false);
                    handleOpenCardImport();
                  }}
                  className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] mm-radius mm-text-xs font-medium"
                >
                  <HardDriveDownload className="w-4 h-4" />
                  <span>Import SD</span>
                </button>
              )}

              {mobileOverflowItems.map((item) => {
                const Icon = item.icon;
                const active = activeView === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    data-testid={`mobile-nav-${item.id}`}
                    onClick={() => {
                      onSelectView(item.id);
                      setMobileMoreOpen(false);
                    }}
                    className={`py-2.5 px-2 flex flex-col items-center justify-center gap-1 border mm-radius mm-text-xs ${
                      active
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg)]'
                    }`}
                  >
                    <Icon className="w-4 h-4" />
                    <span className="truncate max-w-full">{item.label}</span>
                  </button>
                );
              })}

              <button
                type="button"
                onClick={() => {
                  onSelectView('shared_links');
                  setMobileMoreOpen(false);
                }}
                className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg)] mm-radius mm-text-xs"
              >
                <Link2 className="w-4 h-4" />
                <span>Shares</span>
              </button>

              <button
                type="button"
                data-testid="mobile-nav-analytics"
                onClick={() => {
                  onSelectView('analytics');
                  setMobileMoreOpen(false);
                }}
                className={`py-2.5 px-2 flex flex-col items-center justify-center gap-1 border mm-radius mm-text-xs ${
                  activeView === 'analytics'
                    ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                    : 'border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg)]'
                }`}
              >
                <BarChart3 className="w-4 h-4" />
                <span>Analytics</span>
              </button>

              {onOpenAsk && (
                <button
                  type="button"
                  onClick={() => {
                    setMobileMoreOpen(false);
                    onOpenAsk();
                  }}
                  className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] mm-radius mm-text-xs"
                >
                  <MessageSquare className="w-4 h-4" />
                  <span>Ask AI</span>
                </button>
              )}

              {onTriggerMobileUpload && !readOnly && (
                <button
                  type="button"
                  data-testid="mobile-upload-btn"
                  onClick={() => {
                    setMobileMoreOpen(false);
                    onTriggerMobileUpload();
                  }}
                  className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)] mm-radius mm-text-xs"
                >
                  <Upload className="w-4 h-4" />
                  <span>Upload</span>
                </button>
              )}

              <button
                type="button"
                onClick={() => {
                  setMobileMoreOpen(false);
                  onOpenPipeline();
                }}
                className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg)] mm-radius mm-text-xs"
              >
                <Activity className="w-4 h-4" />
                <span>Tasks</span>
              </button>

              <button
                type="button"
                data-testid="mobile-nav-help"
                onClick={() => {
                  setMobileMoreOpen(false);
                  onSelectView('help');
                }}
                className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg)] mm-radius mm-text-xs"
              >
                <HelpCircle className="w-4 h-4" />
                <span>Help</span>
              </button>

              <button
                type="button"
                data-testid="mobile-nav-settings"
                onClick={() => {
                  setMobileMoreOpen(false);
                  onOpenSettings();
                }}
                className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 text-[var(--mm-fg)] mm-radius mm-text-xs"
              >
                <Settings className="w-4 h-4" />
                <span>Settings</span>
              </button>

              {isRemote && onLogout && (
                <button
                  type="button"
                  onClick={() => {
                    setMobileMoreOpen(false);
                    onLogout();
                  }}
                  className="py-2.5 px-2 flex flex-col items-center justify-center gap-1 border border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/10 text-[var(--mm-danger)] mm-radius mm-text-xs"
                >
                  <LogOut className="w-4 h-4" />
                  <span>Sign Out</span>
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Responsive Compact Mobile Bottom Navigation Bar (< 768px) */}
      <nav
        aria-label="Mobile navigation"
        data-testid="mobile-nav-bar"
        className="flex md:hidden fixed bottom-0 inset-x-0 z-20 h-14 px-1 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 backdrop-blur-xs items-center justify-around gap-0.5 select-none"
      >
        {mobilePrimaryItems.map((item) => {
          const Icon = item.icon;
          const active = activeView === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectView(item.id)}
              aria-current={active ? 'page' : undefined}
              data-testid={`mobile-nav-${item.id}`}
              className={`relative flex-1 min-w-0 py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius transition-colors ${
                active
                  ? 'text-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Icon className="w-4 h-4 shrink-0" />
              {item.id === 'inbox' && inboxCount > 0 && (
                <span className="absolute top-1 right-2 min-w-[14px] h-[14px] px-0.5 rounded-full bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] font-mono-tabular text-[0.625rem] font-semibold flex items-center justify-center leading-none">
                  {inboxCount > 99 ? '99+' : inboxCount}
                </span>
              )}
              <span className="text-[0.6875rem] font-medium leading-none truncate max-w-full px-0.5">
                {item.label}
              </span>
            </button>
          );
        })}

        <button
          type="button"
          onClick={onOpenCommandSearch}
          aria-label="Mobile Search"
          data-testid="mobile-nav-search"
          className="flex-1 min-w-0 py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] transition-colors"
        >
          <Search className="w-4 h-4 shrink-0" />
          <span className="text-[0.6875rem] font-medium leading-none">Search</span>
        </button>

        <button
          type="button"
          onClick={() => setMobileMoreOpen(true)}
          aria-label="More views and settings"
          data-testid="mobile-nav-more"
          className={`flex-1 min-w-0 py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius transition-colors ${
            mobileMoreOpen
              ? 'text-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
              : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
          }`}
        >
          <Menu className="w-4 h-4 shrink-0" />
          <span className="text-[0.6875rem] font-medium leading-none">More</span>
        </button>
      </nav>
    </>
  );
}
