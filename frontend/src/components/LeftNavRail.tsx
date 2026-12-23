import {
  Activity,
  BookOpen,
  CalendarHeart,
  Compass,
  Copy,
  FolderKanban,
  FolderTree,
  HelpCircle,
  Images,
  Inbox,
  Link2,
  Map as MapIcon,
  MessageSquare,
  Search,
  Settings,
  Sparkles,
  Users,
} from 'lucide-react';
import type { NavView } from '../keyboard/useVimRouter';

interface LeftNavRailProps {
  activeView: NavView;
  onSelectView: (view: NavView) => void;
  onOpenCommandSearch: () => void;
  onOpenAsk?: () => void;
  onOpenPipeline: () => void;
  onOpenHelp: () => void;
  onOpenSettings: () => void;
  pipelineActiveCount?: number;
  inboxCount?: number;
}

const NAV_ITEMS: Array<{
  id: NavView;
  label: string;
  shortcut: string;
  icon: typeof Images;
}> = [
  { id: 'timeline', label: 'Timeline', shortcut: 'g t', icon: Images },
  { id: 'folders', label: 'Folders', shortcut: 'g l', icon: FolderTree },
  { id: 'inbox', label: 'Inbox', shortcut: 'g i', icon: Inbox },
  { id: 'people', label: 'People', shortcut: 'g f', icon: Users },
  { id: 'collections', label: 'Collections', shortcut: 'g c', icon: FolderKanban },
  { id: 'trips', label: 'Trips', shortcut: 'g r', icon: Compass },
  { id: 'map', label: 'Map', shortcut: 'g m', icon: MapIcon },
  { id: 'books', label: 'Books', shortcut: 'g b', icon: BookOpen },
  { id: 'on_this_day', label: 'On This Day', shortcut: 'g o', icon: CalendarHeart },
  { id: 'duplicates', label: 'Duplicates', shortcut: 'g d', icon: Copy },
];

const MOBILE_NAV_IDS: NavView[] = ['timeline', 'people', 'collections', 'trips', 'on_this_day'];

export function LeftNavRail({
  activeView,
  onSelectView,
  onOpenCommandSearch,
  onOpenAsk,
  onOpenPipeline,
  onOpenHelp,
  onOpenSettings,
  pipelineActiveCount = 0,
  inboxCount = 0,
}: LeftNavRailProps) {
  const mobileItems = NAV_ITEMS.filter((item) => MOBILE_NAV_IDS.includes(item.id));

  return (
    <>
      <aside
        aria-label="Primary navigation"
        data-testid="left-nav-rail"
        className="hidden md:flex w-[72px] shrink-0 h-full border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 flex-col items-center justify-between py-2.5 select-none"
      >
      {/* Top: Brand + Primary Views */}
      <div className="flex flex-col items-center gap-1.5 w-full px-1">
        <button
          type="button"
          onClick={() => onSelectView('timeline')}
          title="Mirrormere"
          data-testid="nav-brand-button"
          className="w-9 h-9 mb-1.5 flex items-center justify-center rounded-md border border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]"
        >
          <Sparkles className="w-4 h-4" />
        </button>

        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = activeView === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectView(item.id)}
              aria-label={item.label}
              aria-current={active ? 'page' : undefined}
              title={`${item.label} (${item.shortcut})`}
              data-testid={`nav-${item.id}`}
              className={`group relative w-full py-2 flex flex-col items-center justify-center gap-0.5 mm-radius border transition-colors ${
                active
                  ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
                  : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] hover:bg-[var(--mm-bg)]/60'
              }`}
            >
              <Icon className="w-4 h-4" />
              {item.id === 'inbox' && inboxCount > 0 && (
                <span
                  data-testid="nav-inbox-count"
                  className="absolute top-1 right-1.5 min-w-[16px] h-[15px] px-1 rounded-full bg-[var(--mm-accent)] text-[#11121a] font-mono-tabular text-[9px] font-semibold flex items-center justify-center leading-none"
                >
                  {inboxCount > 99 ? '99+' : inboxCount}
                </span>
              )}
              <span className="text-[9.5px] font-medium leading-none whitespace-nowrap">
                {item.id === 'on_this_day' ? 'Memory' : item.label}
              </span>
            </button>
          );
        })}
      </div>

      {/* Bottom: Shared Links, Ask, Command Search, Pipeline, Help, Settings */}
      <div className="flex flex-col items-center gap-1.5 w-full px-1 pt-2 border-t border-[var(--mm-border)]/70">
        <button
          type="button"
          onClick={() => onSelectView('shared_links')}
          aria-label="Shared Links"
          aria-current={activeView === 'shared_links' ? 'page' : undefined}
          title="Shared Links (g s)"
          data-testid="nav-shared-links"
          className={`w-9 h-8 flex items-center justify-center mm-radius border transition-colors ${
            activeView === 'shared_links'
              ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/18 text-[var(--mm-accent)]'
              : 'border-transparent hover:border-[var(--mm-accent)]/50 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)]'
          }`}
        >
          <Link2 className="w-4 h-4" />
        </button>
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
                className="font-mono-tabular tabular-nums text-[9px] leading-none text-[var(--mm-accent)]"
              >
                {pipelineActiveCount.toLocaleString()}
              </span>
            </>
          )}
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
      </div>
      </aside>

      {/* Responsive Compact Mobile Bottom Navigation Bar (< 768px) */}
      <nav
        aria-label="Mobile navigation"
        data-testid="mobile-nav-bar"
        className="flex md:hidden fixed bottom-0 inset-x-0 z-20 h-14 px-1.5 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 backdrop-blur-xs items-center justify-around gap-0.5 select-none"
      >
        {mobileItems.map((item) => {
          const Icon = item.icon;
          const active = activeView === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onSelectView(item.id)}
              aria-current={active ? 'page' : undefined}
              data-testid={`mobile-nav-${item.id}`}
              className={`flex-1 min-w-0 py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius transition-colors ${
                active
                  ? 'text-[var(--mm-accent)] bg-[var(--mm-accent)]/15'
                  : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
              }`}
            >
              <Icon className="w-4 h-4 shrink-0" />
              <span className="text-[10px] font-medium leading-none truncate max-w-full px-0.5">
                {item.id === 'on_this_day' ? 'Memory' : item.label}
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
          <span className="text-[10px] font-medium leading-none">Search</span>
        </button>

        <button
          type="button"
          onClick={onOpenSettings}
          aria-label="Mobile Settings"
          data-testid="mobile-nav-settings"
          className="flex-1 min-w-0 py-1.5 flex flex-col items-center justify-center gap-0.5 mm-radius text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
        >
          <Settings className="w-4 h-4 shrink-0" />
          <span className="text-[10px] font-medium leading-none">Settings</span>
        </button>
      </nav>
    </>
  );
}
