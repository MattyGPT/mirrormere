import { useEffect, useRef } from 'react';
import type { AssetFlag } from '../api/types';

export type RouterMode = 'grid' | 'loupe' | 'settings' | 'help';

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
  onTogglePipeline?: () => void;
  onToggleSettings?: () => void;
  onToggleHelp?: () => void;
  onToggleInspector?: () => void;
  onTogglePlay?: () => void;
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

      // Escape inside editable blurs the input cleanly without triggering other bindings
      if (inEditable) {
        if (event.key === 'Escape') {
          clearPrefix();
          if (document.activeElement instanceof HTMLElement) {
            document.activeElement.blur();
          }
        }
        return;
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

      // Settings modal active: disable bare keys so modal interactions remain clean
      if (cb.mode === 'settings') {
        return;
      }

      // Two-key chords starting with 'g' (`gg`, `g p`)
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

      // Rating 0..5
      if (key >= '0' && key <= '5') {
        event.preventDefault();
        cb.onRate?.(Number(key));
        return;
      }

      // Flagging p / x / u
      if (key === 'p') {
        event.preventDefault();
        cb.onFlag?.('pick');
        return;
      }
      if (key === 'x') {
        event.preventDefault();
        cb.onFlag?.('reject');
        return;
      }
      if (key === 'u') {
        event.preventDefault();
        cb.onFlag?.('none');
        return;
      }

      if (cb.mode === 'grid') {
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
          case 'j':
          case 'ArrowDown':
            event.preventDefault();
            cb.onMoveDown?.();
            return;
          case 'k':
          case 'ArrowUp':
            event.preventDefault();
            cb.onMoveUp?.();
            return;
          case 'G':
            event.preventDefault();
            cb.onJumpBottom?.();
            return;
          case 'Enter':
            event.preventDefault();
            cb.onOpenLoupe?.();
            return;
          case '/':
            event.preventDefault();
            cb.onFocusSearch?.();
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
          case ' ':
            event.preventDefault();
            cb.onTogglePlay?.();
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
