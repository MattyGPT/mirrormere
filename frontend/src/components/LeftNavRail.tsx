import {
  Activity,
  BookOpen,
  CalendarHeart,
  Compass,
  Copy,
  FolderKanban,
  HelpCircle,
  Images,
  Map as MapIcon,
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
}

const NAV_ITEMS: Array<{
  id: NavView;
  label: string;
  shortcut: string;
  icon: typeof Images;
}> = [
  { id: 'timeline', label: 'Timeline', shortcut: 'g t', icon: Images },
  { id: 'people', label: 'People', shortcut: 'g f', icon: Users },
  { id: 'collections', label: 'Collections', shortcut: 'g c', icon: FolderKanban },
  { id: 'trips', label: 'Trips', shortcut: 'g r', icon: Compass },
  { id: 'map', label: 'Map', shortcut: 'g m', icon: MapIcon },
  { id: 'books', label: 'Books', shortcut: 'g b', icon: BookOpen },
  { id: 'on_this_day', label: 'On This Day', shortcut: 'g o', icon: CalendarHeart },
  { id: 'duplicates', label: 'Duplicates', shortcut: 'g d', icon: Copy },
];

export function LeftNavRail({
  activeView,
  onSelectView,
  onOpenCommandSearch,
  onOpenAsk,
  onOpenPipeline,
  onOpenHelp,
  onOpenSettings,
  pipelineActiveCount = 0,
}: LeftNavRailProps) {
  return (
    <aside
      aria-label="Primary navigation"
      data-testid="left-nav-rail"
      className="w-14 shrink-0 h-full border-r border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/85 flex flex-col items-center justify-between py-2.5 select-none"
    >
      {/* Top: Brand + Primary Views */}
      <div className="flex flex-col items-center gap-1.5 w-full px-1.5">
        <button
          type="button"
          onClick={() => onSelectView('timeline')}
          title="Mirrormere"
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
              <span className="text-[9px] font-medium leading-none truncate max-w-full px-0.5">
                {item.id === 'on_this_day' ? 'Memory' : item.label}
              </span>
            </button>
          );
        })}
      </div>

      {/* Bottom: Ask, Command Search, Pipeline, Help, Settings */}
      <div className="flex flex-col items-center gap-1.5 w-full px-1.5 pt-2 border-t border-[var(--mm-border)]/70">
        {onOpenAsk && (
          <button
            type="button"
            onClick={onOpenAsk}
            aria-label="Ask Mirrormere"
            title="Ask Mirrormere (a)"
            data-testid="nav-ask-button"
            className="w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-accent)]/50 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/15 transition-colors"
          >
            <Sparkles className="w-4 h-4" />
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
          aria-label="Background Tasks"
          title="Background Tasks (g p)"
          className="relative w-9 h-8 flex items-center justify-center mm-radius border border-transparent hover:border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
        >
          <Activity className="w-4 h-4" />
          {pipelineActiveCount > 0 && (
            <span className="absolute top-1 right-1 w-1.5 h-1.5 rounded-full bg-[var(--mm-accent)]" />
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
  );
}
