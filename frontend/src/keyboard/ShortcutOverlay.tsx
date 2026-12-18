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
      { keys: ['h', 'j', 'k', 'l'], desc: 'Move selection (or Arrow keys)' },
      { keys: ['g g'], desc: 'Jump to newest (top)' },
      { keys: ['G'], desc: 'Jump to oldest loaded (bottom)' },
      { keys: ['Enter'], desc: 'Open selected asset in Loupe' },
      { keys: ['/'], desc: 'Focus search & filter bar' },
    ],
  },
  {
    title: 'Loupe Viewer',
    items: [
      { keys: ['h', 'l'], desc: 'Previous / Next photo (or ← / →)' },
      { keys: ['i'], desc: 'Toggle right EXIF / Geo / VLM Inspector' },
      { keys: ['Space'], desc: 'Play / Pause video or Live Photo motion' },
      { keys: ['Esc'], desc: 'Return to Timeline grid' },
    ],
  },
  {
    title: 'Curation & Review',
    items: [
      { keys: ['1', '…', '5'], desc: 'Set star rating (1–5)' },
      { keys: ['0'], desc: 'Clear star rating' },
      { keys: ['p'], desc: 'Flag as Pick' },
      { keys: ['x'], desc: 'Flag as Reject' },
      { keys: ['u'], desc: 'Clear Pick / Reject flag' },
    ],
  },
  {
    title: 'Panels & Global',
    items: [
      { keys: ['g p'], desc: 'Toggle Background Pipeline drawer' },
      { keys: [','], desc: 'Open Settings (also Ctrl+,)' },
      { keys: ['?'], desc: 'Toggle this Keyboard Shortcuts guide' },
      { keys: ['Esc'], desc: 'Close active overlay, modal, or blur input' },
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
              Bare keys disabled inside text inputs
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
