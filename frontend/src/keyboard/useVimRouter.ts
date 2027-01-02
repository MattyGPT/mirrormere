import { useEffect, useRef } from 'react';
import type { AssetFlag } from '../api/types';
import { useAppStore } from '../stores/appStore';

export type RouterMode = 'grid' | 'loupe' | 'settings' | 'help' | 'search' | 'ask';
export type NavView =
  | 'timeline'
  | 'folders'
  | 'inbox'
  | 'people'
  | 'collections'
  | 'trips'
  | 'map'
  | 'books'
  | 'on_this_day'
  | 'duplicates'
  | 'shared_links'
  | 'analytics'
  | 'help';

export interface VimRouterCallbacks {
  mode: RouterMode;
  pipelineOpen: boolean;
  hasOpenModal?: boolean;
  onMoveLeft?: () => void;
  onMoveRight?: () => void;
  onMoveUp?: () => void;
  onMoveDown?: () => void;
  onJumpTop?: () => void;
  onJumpBottom?: () => void;
  onOpenLoupe?: () => void;
  onRate?: (rating: number) => void;
  onFlag?: (flag: AssetFlag) => void;
  onFocusSearch?: () => void;
  onToggleCommandSearch?: () => void;
  onToggleAsk?: () => void;
  onToggleBriefing?: () => void;
  onNavigateView?: (view: NavView) => void;
  onTogglePipeline?: () => void;
  onToggleSettings?: () => void;
  onToggleHelp?: () => void;
  onToggleInspector?: () => void;
  onTogglePlay?: () => void;
  onToggleFaces?: () => void;
  onToggleFacesZoom?: () => void;
  onToggleEdit?: () => void;
  onToggleCrop?: () => void;
  onToggleCompare?: () => void;
  onToggleGridLayout?: () => void;
  onCycleBadgeOverlay?: () => void;
  onSelectAll?: () => void;
  onUndo?: () => void;
  onBurstPrev?: () => void;
  onBurstNext?: () => void;
  onBurstPickWinner?: () => void;
  onEscape?: () => void;
}

const NON_TEXT_INPUT_TYPES = new Set([
  'range',
  'checkbox',
  'radio',
  'button',
  'submit',
  'reset',
  'color',
  'file',
]);

export function isTextInputElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'TEXTAREA' || tag === 'SELECT') {
    return true;
  }
  if (tag === 'INPUT') {
    const inputType = ((target as HTMLInputElement).type || 'text').toLowerCase();
    return !NON_TEXT_INPUT_TYPES.has(inputType);
  }
  if (target.isContentEditable) {
    return true;
  }
  if (target.closest('[contenteditable="true"], [contenteditable=""]')) {
    return true;
  }
  return false;
}

export function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
    return true;
  }
  if (target.isContentEditable) {
    return true;
  }
  if (target.closest('[contenteditable="true"], [contenteditable=""]')) {
    return true;
  }
  return false;
}

/**
 * Returns true if any accessible dialog, modal, or drawer is currently open in
 * either Zustand store state or the live DOM, guaranteeing zero hotkey leaks.
 */
export function hasBlockingDialogOpen(): boolean {
  const state = useAppStore.getState();
  if (state.openDialogCount > 0 || state.cardImportOpen) {
    return true;
  }
  if (typeof document !== 'undefined') {
    if (document.querySelector('[role="dialog"], [aria-modal="true"]') !== null) {
      return true;
    }
  }
  return false;
}

const CHORD_TIMEOUT_MS = 650;

export function useVimRouter(callbacks: VimRouterCallbacks): void {
  const cbRef = useRef(callbacks);
  cbRef.current = callbacks;

  const pendingPrefixRef = useRef<{ key: string; expiresAt: number } | null>(null);

  useEffect(() => {
    const clearPrefix = () => {
      pendingPrefixRef.current = null;
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) {
        return;
      }

      const cb = cbRef.current;
      const inEditable =
        isEditableElement(event.target) || isEditableElement(document.activeElement);
      const modalBlocked =
        Boolean(cb.hasOpenModal) || Boolean(cb.pipelineOpen) || hasBlockingDialogOpen();

      // Help overlay active: only ? or Esc closes it
      if (cb.mode === 'help') {
        if (event.key === '?' && !event.ctrlKey && !event.metaKey && !event.altKey) {
          event.preventDefault();
          clearPrefix();
          cb.onToggleHelp?.();
        } else if (event.key === 'Escape') {
          event.preventDefault();
          clearPrefix();
          cb.onEscape?.();
        }
        return;
      }

      // Ctrl+, / Cmd+, toggles Settings (allowed globally unless another modal is blocking)
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key === ',') {
        if (!modalBlocked || cb.mode === 'settings') {
          event.preventDefault();
          clearPrefix();
          cb.onToggleSettings?.();
        }
        return;
      }

      // Ctrl+K / Cmd+K toggles Hybrid Search Command Bar (allowed globally unless another modal is blocking)
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') {
        if (!modalBlocked || cb.mode === 'search') {
          event.preventDefault();
          clearPrefix();
          cb.onToggleCommandSearch?.();
        }
        return;
      }

      // Escape inside editable elements
      if (inEditable) {
        if (event.key === 'Escape') {
          clearPrefix();
          if (cb.mode === 'search' || cb.mode === 'ask') {
            event.preventDefault();
            cb.onEscape?.();
            return;
          }
          if (document.activeElement instanceof HTMLElement) {
            document.activeElement.blur();
          }
        }
        return;
      }

      const key = event.key;

      // Global Escape closes active drawers/modals/loupe when not already handled by Dialog
      if (key === 'Escape' && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault();
        clearPrefix();
        cb.onEscape?.();
        return;
      }

      // Settings, Search, Ask, Pipeline, or ANY open modal/dialog blocks all Vim/curation hotkeys
      if (
        modalBlocked ||
        cb.mode === 'settings' ||
        cb.mode === 'search' ||
        cb.mode === 'ask'
      ) {
        clearPrefix();
        return;
      }

      // Ctrl+A / Cmd+A selects all loaded items in grid mode
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        !event.shiftKey &&
        key.toLowerCase() === 'a'
      ) {
        if (cb.mode === 'grid' && cb.onSelectAll) {
          event.preventDefault();
          clearPrefix();
          cb.onSelectAll();
          return;
        }
      }

      // Ctrl+Z / Cmd+Z (outside text inputs) triggers transactional Undo (e.g. PeopleView)
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        !event.shiftKey &&
        key.toLowerCase() === 'z'
      ) {
        if (cb.onUndo && cb.mode === 'grid') {
          event.preventDefault();
          clearPrefix();
          cb.onUndo();
          return;
        }
      }

      // Ignore other modified combos (allow Shift for ?, G, J, V)
      if (event.ctrlKey || event.metaKey || event.altKey) {
        clearPrefix();
        return;
      }

      // Two-key chords starting with 'g' (`gg`, `g p`, `g t`, `g c`, `g r`, `g o`, `g d`)
      const now = Date.now();
      const pending = pendingPrefixRef.current;
      if (pending && now <= pending.expiresAt && pending.key === 'g') {
        clearPrefix();
        if (key === 'g' && cb.mode === 'grid') {
          event.preventDefault();
          cb.onJumpTop?.();
          return;
        }
        if (key === 'p') {
          event.preventDefault();
          cb.onTogglePipeline?.();
          return;
        }
        if (key === 'h') {
          event.preventDefault();
          cb.onToggleBriefing?.();
          return;
        }
        if (key === 't') {
          event.preventDefault();
          cb.onNavigateView?.('timeline');
          return;
        }
        if (key === 'l') {
          event.preventDefault();
          cb.onNavigateView?.('folders');
          return;
        }
        if (key === 'i') {
          event.preventDefault();
          cb.onNavigateView?.('inbox');
          return;
        }
        if (key === 's') {
          event.preventDefault();
          cb.onNavigateView?.('shared_links');
          return;
        }
        if (key === 'a') {
          event.preventDefault();
          cb.onNavigateView?.('analytics');
          return;
        }
        if (key === 'f') {
          event.preventDefault();
          cb.onNavigateView?.('people');
          return;
        }
        if (key === 'c') {
          event.preventDefault();
          cb.onNavigateView?.('collections');
          return;
        }
        if (key === 'r') {
          event.preventDefault();
          cb.onNavigateView?.('trips');
          return;
        }
        if (key === 'm') {
          event.preventDefault();
          cb.onNavigateView?.('map');
          return;
        }
        if (key === 'b') {
          event.preventDefault();
          cb.onNavigateView?.('books');
          return;
        }
        if (key === 'o') {
          event.preventDefault();
          cb.onNavigateView?.('on_this_day');
          return;
        }
        if (key === 'd') {
          event.preventDefault();
          cb.onNavigateView?.('duplicates');
          return;
        }
      } else {
        clearPrefix();
      }

      if (key === 'g') {
        event.preventDefault();
        pendingPrefixRef.current = { key: 'g', expiresAt: now + CHORD_TIMEOUT_MS };
        return;
      }

      // Global bare-key bindings (grid + loupe)
      if (key === '?') {
        event.preventDefault();
        cb.onToggleHelp?.();
        return;
      }

      if (key === ',') {
        event.preventDefault();
        cb.onToggleSettings?.();
        return;
      }

      if (key === 'a') {
        event.preventDefault();
        cb.onToggleAsk?.();
        return;
      }

      // Rating 0..5
      if (key >= '0' && key <= '5') {
        if (cb.onRate) {
          event.preventDefault();
          cb.onRate(Number(key));
        }
        return;
      }

      // Flagging p / x / u
      if (key === 'p') {
        if (cb.onFlag) {
          event.preventDefault();
          cb.onFlag('pick');
        }
        return;
      }
      if (key === 'x') {
        if (cb.onFlag) {
          event.preventDefault();
          cb.onFlag('reject');
        }
        return;
      }
      if (key === 'u') {
        if (cb.onFlag) {
          event.preventDefault();
          cb.onFlag('none');
        }
        return;
      }

      if (cb.mode === 'grid') {
        switch (key) {
          case 'h':
          case 'ArrowLeft':
            if (cb.onMoveLeft) {
              event.preventDefault();
              cb.onMoveLeft();
            }
            return;
          case 'l':
          case 'ArrowRight':
            if (cb.onMoveRight) {
              event.preventDefault();
              cb.onMoveRight();
            }
            return;
          case 'j':
          case 'ArrowDown':
            if (cb.onMoveDown) {
              event.preventDefault();
              cb.onMoveDown();
            }
            return;
          case 'k':
          case 'ArrowUp':
            if (cb.onMoveUp) {
              event.preventDefault();
              cb.onMoveUp();
            }
            return;
          case 'G':
            if (cb.onJumpBottom) {
              event.preventDefault();
              cb.onJumpBottom();
            }
            return;
          case 'v':
          case 'V':
            if (cb.onToggleGridLayout) {
              event.preventDefault();
              cb.onToggleGridLayout();
            }
            return;
          case 'J':
            if (cb.onCycleBadgeOverlay) {
              event.preventDefault();
              cb.onCycleBadgeOverlay();
            }
            return;
          case 'Enter':
            if (cb.onOpenLoupe) {
              event.preventDefault();
              cb.onOpenLoupe();
            }
            return;
          case '/':
            if (cb.onFocusSearch) {
              event.preventDefault();
              cb.onFocusSearch();
            }
            return;
          default:
            return;
        }
      }

      if (cb.mode === 'loupe') {
        switch (key) {
          case 'h':
          case 'ArrowLeft':
            event.preventDefault();
            cb.onMoveLeft?.();
            return;
          case 'l':
          case 'ArrowRight':
            event.preventDefault();
            cb.onMoveRight?.();
            return;
          case 'i':
            event.preventDefault();
            cb.onToggleInspector?.();
            return;
          case 'f':
            event.preventDefault();
            cb.onToggleFaces?.();
            return;
          case 'z':
            event.preventDefault();
            cb.onToggleFacesZoom?.();
            return;
          case 'e':
            event.preventDefault();
            cb.onToggleEdit?.();
            return;
          case 'r':
          case 'R':
            event.preventDefault();
            cb.onToggleCrop?.();
            return;
          case '\\':
            event.preventDefault();
            cb.onToggleCompare?.();
            return;
          case ' ':
            event.preventDefault();
            cb.onTogglePlay?.();
            return;
          case '[':
            event.preventDefault();
            cb.onBurstPrev?.();
            return;
          case ']':
            event.preventDefault();
            cb.onBurstNext?.();
            return;
          case 'b':
            event.preventDefault();
            cb.onBurstPickWinner?.();
            return;
          default:
            return;
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, []);
}
