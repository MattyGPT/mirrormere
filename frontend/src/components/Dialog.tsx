import React, { useEffect, useRef } from 'react';
import { useAppStore } from '../stores/appStore';

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  ariaLabel?: string;
  ariaLabelledBy?: string;
  className?: string;
  overlayClassName?: string;
  testId?: string;
  closeOnBackdropClick?: boolean;
  closeOnEscape?: boolean;
  children: React.ReactNode;
}

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'area[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  'iframe',
  '[tabindex]:not([tabindex="-1"])',
  '[contenteditable="true"]',
].join(', ');

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.hasAttribute('disabled') || el.getAttribute('aria-hidden') === 'true') {
      return false;
    }
    return true;
  });
}

/**
 * Accessible modal dialog primitive with:
 * - `role="dialog"` and `aria-modal="true"`
 * - Automatic `openDialogCount` tracking in `useAppStore` so global Vim hotkeys never leak
 * - Escape key to close
 * - Tab / Shift+Tab focus trapping & focus restoration on close
 */
export function Dialog({
  open,
  onClose,
  ariaLabel,
  ariaLabelledBy,
  className = '',
  overlayClassName = '',
  testId,
  closeOnBackdropClick = true,
  closeOnEscape = true,
  children,
}: DialogProps) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // Register open dialog in store so global hotkeys pause cleanly
  useEffect(() => {
    if (!open) return;
    useAppStore.getState().incrementDialogCount();
    return () => {
      useAppStore.getState().decrementDialogCount();
    };
  }, [open]);

  // Focus management, Tab trap, and Escape handling
  useEffect(() => {
    if (!open) return;
    const prevActive =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const panel = panelRef.current;

    if (panel && !panel.contains(document.activeElement)) {
      const focusables = getFocusableElements(panel);
      if (focusables.length > 0) {
        focusables[0]!.focus();
      } else {
        panel.focus();
      }
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && closeOnEscape) {
        event.preventDefault();
        event.stopPropagation();
        onCloseRef.current();
        return;
      }

      if (event.key === 'Tab' && panel) {
        const focusables = getFocusableElements(panel);
        if (focusables.length === 0) {
          event.preventDefault();
          panel.focus();
          return;
        }
        const first = focusables[0]!;
        const last = focusables[focusables.length - 1]!;
        const active = document.activeElement as HTMLElement | null;

        if (event.shiftKey) {
          if (!active || active === first || !panel.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (!active || active === last || !panel.contains(active)) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown, true);
    return () => {
      window.removeEventListener('keydown', handleKeyDown, true);
      if (prevActive && prevActive.isConnected) {
        try {
          prevActive.focus();
        } catch {
          // ignore unfocusable element
        }
      }
    };
  }, [open, closeOnEscape]);

  if (!open) return null;

  return (
    <div
      className={`fixed inset-0 z-50 flex items-center justify-center bg-[var(--mm-scrim)] p-4 ${overlayClassName}`}
      role="dialog"
      aria-modal="true"
      aria-label={ariaLabel}
      aria-labelledby={ariaLabelledBy}
      data-testid={testId}
      onClick={() => {
        if (closeOnBackdropClick) onClose();
      }}
    >
      <div
        ref={panelRef}
        tabIndex={-1}
        className={`outline-none isolate [contain:layout_paint] ${className}`}
        onClick={(e) => e.stopPropagation()}
      >
        {children}
      </div>
    </div>
  );
}
