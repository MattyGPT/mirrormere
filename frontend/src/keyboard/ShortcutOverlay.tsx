import { Keyboard, X } from 'lucide-react';

interface ShortcutOverlayProps {
  open: boolean;
  onClose: () => void;
}

interface ShortcutGroup {
  title: string;
  items: Array<{ keys: string[]; desc: string }>;
}

const GROUPS: ShortcutGroup[] = [
  {
    title: 'Grid Navigation',
    items: [
      { keys: ['h', 'j', 'k', 'l'], desc: 'Move selection in Timeline, Folders & Collections (or Arrows)' },
      { keys: ['g g'], desc: 'Jump to newest (top)' },
      { keys: ['G'], desc: 'Jump to oldest loaded (bottom)' },
      { keys: ['Enter'], desc: 'Open selected photo in Loupe (Timeline, Folders, Collections)' },
      { keys: ['-', '+'], desc: 'Adjust Timeline tile density (Cozy / Balanced / Dense)' },
      { keys: ['Shift+Click'], desc: 'Range multi-select photos (Ctrl+Click to toggle)' },
      { keys: ['/'], desc: 'Focus quick search bar' },
      { keys: ['Ctrl+K'], desc: 'Open Search & Filters bar' },
      { keys: ['a'], desc: 'Open Ask Mirrormere assistant' },
    ],
  },
  {
    title: 'Photo Viewer, Edits & Bursts',
    items: [
      { keys: ['h', 'l'], desc: 'Previous / Next photo (or ← / →)' },
      { keys: ['i'], desc: 'Toggle Photo Info & AI Tags sidebar' },
      { keys: ['e'], desc: 'Toggle Photo Edit panel' },
      { keys: ['\\'], desc: 'Compare Original vs. Edited / Cleaned photo' },
      { keys: ['Dbl-Click'], desc: 'Reset any edit slider or label to default' },
      { keys: ['f'], desc: 'Show / Hide Face Boxes' },
      { keys: ['z'], desc: 'Toggle Faces Close-Up strip' },
      { keys: ['Space'], desc: 'Play / Pause video or Live Photo motion' },
      { keys: ['[', ']', 'b'], desc: 'Step Burst shots / Pick Best Shot' },
      { keys: ['Del'], desc: 'Move photo to Trash or delete from disk' },
      { keys: ['Esc'], desc: 'Return to grid' },
    ],
  },
  {
    title: 'Views & Panels (g + key)',
    items: [
      { keys: ['g t'], desc: 'Go to Timeline' },
      { keys: ['g l'], desc: 'Go to Folders' },
      { keys: ['g i'], desc: 'Go to Phone Inbox' },
      { keys: ['g f'], desc: 'Go to People & Faces' },
      { keys: ['g c'], desc: 'Go to Collections (Manual & Smart)' },
      { keys: ['g r'], desc: 'Go to Trips' },
      { keys: ['g m'], desc: 'Go to Photo Map' },
      { keys: ['g b'], desc: 'Go to Photo Books' },
      { keys: ['g o'], desc: 'Go to On This Day memories' },
      { keys: ['g d'], desc: 'Go to Duplicates review' },
      { keys: ['g s'], desc: 'Go to Shared Links' },
      { keys: ['g h'], desc: 'Open Darkroom Briefing (local)' },
      { keys: ['g p'], desc: 'Toggle Background Tasks drawer' },
    ],
  },
  {
    title: 'Curation & Global',
    items: [
      { keys: ['1', '…', '5'], desc: 'Set star rating (1–5)' },
      { keys: ['0'], desc: 'Clear star rating' },
      { keys: ['p', 'x', 'u'], desc: 'Pick / Reject / Clear flag' },
      { keys: ['Ctrl+Z'], desc: 'Undo last People/Face action' },
      { keys: [','], desc: 'Open Settings (also Ctrl+,)' },
      { keys: ['?'], desc: 'Toggle this Keyboard Shortcuts guide' },
      { keys: ['Esc'], desc: 'Close overlay, modal, or leave text box' },
    ],
  },
];

export function ShortcutOverlay({ open, onClose }: ShortcutOverlayProps) {
  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Keyboard Shortcuts"
      onClick={onClose}
    >
      <div
        className="w-full max-w-2xl border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-[var(--mm-border)]">
          <div className="flex items-center gap-2 text-sm font-medium text-[var(--mm-fg)]">
            <Keyboard className="w-4 h-4 text-[var(--mm-accent)]" />
            <span>Keyboard Shortcuts</span>
            <span className="text-xs text-[var(--mm-fg-muted)] font-normal ml-1">
              Single-key shortcuts pause while typing
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close shortcuts"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 p-4">
          {GROUPS.map((group) => (
            <div
              key={group.title}
              className="border border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/60 p-3 mm-radius"
            >
              <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--mm-accent)] mb-2.5">
                {group.title}
              </h3>
              <ul className="space-y-1.5">
                {group.items.map((item) => (
                  <li
                    key={item.desc}
                    className="flex items-center justify-between gap-2 text-xs"
                  >
                    <span className="text-[var(--mm-fg)]/90">{item.desc}</span>
                    <span className="flex items-center gap-1 shrink-0">
                      {item.keys.map((k) => (
                        <kbd
                          key={k}
                          className="font-mono-tabular text-[11px] px-1.5 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] rounded"
                        >
                          {k}
                        </kbd>
                      ))}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
