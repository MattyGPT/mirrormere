import { Keyboard, X } from 'lucide-react';
import { Dialog } from '../components/Dialog';

interface ShortcutOverlayProps {
  open: boolean;
  onClose: () => void;
  onOpenHelpGuide?: () => void;
}

interface ShortcutGroup {
  title: string;
  items: Array<{ keys: string[]; desc: string }>;
}

const GROUPS: ShortcutGroup[] = [
  {
    title: 'Grid Navigation & Layout',
    items: [
      { keys: ['h', 'j', 'k', 'l'], desc: 'Move selection in Timeline, Folders & Collections (or Arrows)' },
      { keys: ['g g'], desc: 'Jump to newest (top)' },
      { keys: ['G'], desc: 'Jump to oldest loaded (bottom)' },
      { keys: ['Enter'], desc: 'Open selected photo in Loupe (Timeline, Folders, Collections)' },
      { keys: ['V'], desc: 'Toggle Justified Aspect-Ratio vs. Square grid layout' },
      { keys: ['J'], desc: 'Cycle tile badge density (All → Minimal → None)' },
      { keys: ['-', '+'], desc: 'Adjust Timeline tile density (Cozy / Balanced / Dense)' },
      { keys: ['Shift+Click'], desc: 'Range multi-select photos (Ctrl+Click to toggle, Drag marquee)' },
      { keys: ['Ctrl+A'], desc: 'Select all loaded photos in current grid' },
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
      { keys: ['r'], desc: 'Crop & Straighten photo (Enter / Esc to finish)' },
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
      { keys: ['g t'], desc: 'Go to Photos / Timeline' },
      { keys: ['g l'], desc: 'Go to Folders' },
      { keys: ['g i'], desc: 'Go to Phone Inbox' },
      { keys: ['g f'], desc: 'Go to People & Faces' },
      { keys: ['g c'], desc: 'Go to Albums & Collections (Manual & Smart)' },
      { keys: ['g r'], desc: 'Go to Trips' },
      { keys: ['g m'], desc: 'Go to Photo Map' },
      { keys: ['g b'], desc: 'Go to Print Studio (Photo Books)' },
      { keys: ['g o'], desc: 'Go to On This Day memories' },
      { keys: ['g d'], desc: 'Go to Clean Up (Duplicates & Clutter)' },
      { keys: ['g s'], desc: 'Go to Shared Links' },
      { keys: ['g h'], desc: 'Open Darkroom Briefing (local)' },
      { keys: ['g p'], desc: 'Toggle Background Tasks drawer' },
    ],
  },
  {
    title: 'Curation & Global',
    items: [
      { keys: ['1', '…', '5'], desc: 'Set star rating on active or all selected photos (1–5)' },
      { keys: ['0'], desc: 'Clear star rating on active or selected photos' },
      { keys: ['p', 'x', 'u'], desc: 'Pick / Reject / Clear flag on active or selected photos' },
      { keys: ['Ctrl+Z'], desc: 'Undo last People/Face action' },
      { keys: [','], desc: 'Open Settings (also Ctrl+,)' },
      { keys: ['?'], desc: 'Toggle this Keyboard Shortcuts guide' },
      { keys: ['Esc'], desc: 'Close overlay, modal, or leave text box' },
    ],
  },
];

export function ShortcutOverlay({ open, onClose, onOpenHelpGuide }: ShortcutOverlayProps) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      ariaLabel="Keyboard Shortcuts"
      className="w-full max-w-2xl border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden"
    >
      <div className="flex items-center justify-between px-4 py-3 border-b border-[var(--mm-border)]">
        <div className="flex items-center gap-2 mm-text-base font-medium text-[var(--mm-fg)]">
          <Keyboard className="w-4 h-4 text-[var(--mm-accent)]" />
          <span>Keyboard Shortcuts</span>
          <span className="mm-text-xs text-[var(--mm-fg-muted)] font-normal ml-1">
            Shortcuts pause while typing or inside modals
          </span>
        </div>
        <div className="flex items-center gap-2">
          {onOpenHelpGuide && (
            <button
              type="button"
              onClick={onOpenHelpGuide}
              data-testid="shortcuts-open-help-guide"
              className="px-2.5 py-1 mm-text-xs font-medium mm-radius border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)] hover:text-[var(--mm-accent-fg)] transition-colors"
            >
              Open Full Help Guide →
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            aria-label="Close shortcuts"
            className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] transition-colors"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 p-4 max-h-[78vh] overflow-y-auto">
        {GROUPS.map((group) => (
          <div
            key={group.title}
            className="border border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/60 p-3 mm-radius"
          >
            <h3 className="mm-text-xs font-semibold uppercase tracking-wider text-[var(--mm-accent)] mb-2.5">
              {group.title}
            </h3>
            <ul className="space-y-1.5">
              {group.items.map((item) => (
                <li
                  key={item.desc}
                  className="flex items-center justify-between gap-2 mm-text-xs"
                >
                  <span className="text-[var(--mm-fg)]/90">{item.desc}</span>
                  <span className="flex items-center gap-1 shrink-0">
                    {item.keys.map((k) => (
                      <kbd
                        key={k}
                        className="font-mono-tabular mm-text-xs px-1.5 py-0.5 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] rounded"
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
    </Dialog>
  );
}
