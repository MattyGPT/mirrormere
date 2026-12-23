import { useEffect, useRef } from 'react';
import type { AssetFlag } from '../api/types';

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
  | 'shared_links';

export interface VimRouterCallbacks {
  mode: RouterMode;
  pipelineOpen: boolean;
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
  onToggleCompare?: () => void;
  onUndo?: () => void;
  onBurstPrev?: () => void;
  onBurstNext?: () => void;
  onBurstPickWinner?: () => void;
  onEscape?: () => void;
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
      const cb = cbRef.current;
      const inEditable =
        isEditableElement(event.target) || isEditableElement(document.activeElement);

      // Ctrl+, / Cmd+, works globally to toggle Settings
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key === ',') {
        event.preventDefault();
        clearPrefix();
        cb.onToggleSettings?.();
        return;
      }

      // Ctrl+K / Cmd+K works globally to toggle Hybrid Search Command Bar
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        clearPrefix();
        cb.onToggleCommandSearch?.();
        return;
      }

      // Escape inside search or ask drawer closes it cleanly even when input is focused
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

      // Ctrl+Z / Cmd+Z (outside text inputs) triggers transactional Undo (e.g. PeopleView)
      if (
        (event.ctrlKey || event.metaKey) &&
        !event.altKey &&
        !event.shiftKey &&
        event.key.toLowerCase() === 'z'
      ) {
        if (cb.onUndo && cb.mode === 'grid') {
          event.preventDefault();
          clearPrefix();
          cb.onUndo();
          return;
        }
      }

      // Ignore modified combos (except Shift for ? and G)
      if (event.ctrlKey || event.metaKey || event.altKey) {
        clearPrefix();
        return;
      }

      const key = event.key;

      // Global Escape
      if (key === 'Escape') {
        event.preventDefault();
        clearPrefix();
        cb.onEscape?.();
        return;
      }

      // Help overlay active: only ? or Esc closes it
      if (cb.mode === 'help') {
        if (key === '?') {
          event.preventDefault();
          clearPrefix();
          cb.onToggleHelp?.();
        }
        return;
      }

      // Settings, Search, or Ask drawer active: disable bare keys so modal interactions remain clean
      if (cb.mode === 'settings' || cb.mode === 'search' || cb.mode === 'ask') {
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
