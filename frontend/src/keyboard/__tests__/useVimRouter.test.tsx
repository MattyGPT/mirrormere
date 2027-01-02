import { useState } from 'react';
import { render, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Dialog } from '../../components/Dialog';
import { resetAppStore, useAppStore } from '../../stores/appStore';
import { type RouterMode, useVimRouter, type VimRouterCallbacks } from '../useVimRouter';

function RouterHarness({
  mode,
  callbacks,
}: {
  mode: RouterMode;
  callbacks: Omit<VimRouterCallbacks, 'mode' | 'pipelineOpen'>;
}) {
  useVimRouter({
    mode,
    pipelineOpen: false,
    ...callbacks,
  });

  return (
    <div>
      <input data-testid="text-input" type="text" />
      <textarea data-testid="text-area" />
      <select data-testid="select-box">
        <option value="a">A</option>
      </select>
      <div data-testid="editable-div" contentEditable suppressContentEditableWarning>
        hello
      </div>
    </div>
  );
}

describe('useVimRouter', () => {
  it('handles grid navigation, chords (gg, g p), curation, search, settings, and help', () => {
    const cbs = {
      onMoveLeft: vi.fn(),
      onMoveRight: vi.fn(),
      onMoveUp: vi.fn(),
      onMoveDown: vi.fn(),
      onJumpTop: vi.fn(),
      onJumpBottom: vi.fn(),
      onOpenLoupe: vi.fn(),
      onRate: vi.fn(),
      onFlag: vi.fn(),
      onFocusSearch: vi.fn(),
      onTogglePipeline: vi.fn(),
      onToggleSettings: vi.fn(),
      onToggleHelp: vi.fn(),
      onEscape: vi.fn(),
    };

    render(<RouterHarness mode="grid" callbacks={cbs} />);

    fireEvent.keyDown(window, { key: 'h' });
    fireEvent.keyDown(window, { key: 'j' });
    fireEvent.keyDown(window, { key: 'k' });
    fireEvent.keyDown(window, { key: 'l' });
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    fireEvent.keyDown(window, { key: 'G' });
    fireEvent.keyDown(window, { key: 'Enter' });
    fireEvent.keyDown(window, { key: '4' });
    fireEvent.keyDown(window, { key: '0' });
    fireEvent.keyDown(window, { key: 'p' });
    fireEvent.keyDown(window, { key: 'x' });
    fireEvent.keyDown(window, { key: 'u' });
    fireEvent.keyDown(window, { key: '/' });
    fireEvent.keyDown(window, { key: ',' });
    fireEvent.keyDown(window, { key: ',', ctrlKey: true });
    fireEvent.keyDown(window, { key: '?' });
    fireEvent.keyDown(window, { key: 'Escape' });

    // Two-key chords: gg and g p
    fireEvent.keyDown(window, { key: 'g' });
    fireEvent.keyDown(window, { key: 'g' });

    fireEvent.keyDown(window, { key: 'g' });
    fireEvent.keyDown(window, { key: 'p' });

    expect(cbs.onMoveLeft).toHaveBeenCalledTimes(1);
    expect(cbs.onMoveDown).toHaveBeenCalledTimes(1);
    expect(cbs.onMoveUp).toHaveBeenCalledTimes(1);
    expect(cbs.onMoveRight).toHaveBeenCalledTimes(2);
    expect(cbs.onJumpTop).toHaveBeenCalledTimes(1);
    expect(cbs.onJumpBottom).toHaveBeenCalledTimes(1);
    expect(cbs.onOpenLoupe).toHaveBeenCalledTimes(1);
    expect(cbs.onRate).toHaveBeenNthCalledWith(1, 4);
    expect(cbs.onRate).toHaveBeenNthCalledWith(2, 0);
    expect(cbs.onFlag).toHaveBeenNthCalledWith(1, 'pick');
    expect(cbs.onFlag).toHaveBeenNthCalledWith(2, 'reject');
    expect(cbs.onFlag).toHaveBeenNthCalledWith(3, 'none');
    expect(cbs.onFocusSearch).toHaveBeenCalledTimes(1);
    expect(cbs.onToggleSettings).toHaveBeenCalledTimes(2);
    expect(cbs.onToggleHelp).toHaveBeenCalledTimes(1);
    expect(cbs.onEscape).toHaveBeenCalledTimes(1);
    expect(cbs.onTogglePipeline).toHaveBeenCalledTimes(1);
  });

  it('handles loupe bindings (h/l, i, Space, rate/flag, Esc)', () => {
    const cbs = {
      onMoveLeft: vi.fn(),
      onMoveRight: vi.fn(),
      onToggleInspector: vi.fn(),
      onTogglePlay: vi.fn(),
      onRate: vi.fn(),
      onFlag: vi.fn(),
      onEscape: vi.fn(),
    };

    render(<RouterHarness mode="loupe" callbacks={cbs} />);

    fireEvent.keyDown(window, { key: 'h' });
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    fireEvent.keyDown(window, { key: 'i' });
    fireEvent.keyDown(window, { key: ' ' });
    fireEvent.keyDown(window, { key: '5' });
    fireEvent.keyDown(window, { key: 'p' });
    fireEvent.keyDown(window, { key: 'Escape' });

    expect(cbs.onMoveLeft).toHaveBeenCalledTimes(1);
    expect(cbs.onMoveRight).toHaveBeenCalledTimes(1);
    expect(cbs.onToggleInspector).toHaveBeenCalledTimes(1);
    expect(cbs.onTogglePlay).toHaveBeenCalledTimes(1);
    expect(cbs.onRate).toHaveBeenCalledWith(5);
    expect(cbs.onFlag).toHaveBeenCalledWith('pick');
    expect(cbs.onEscape).toHaveBeenCalledTimes(1);
  });

  it('strictly disables bare-key shortcuts when focus is in input, textarea, select, or contenteditable', () => {
    const cbs = {
      onMoveLeft: vi.fn(),
      onMoveDown: vi.fn(),
      onRate: vi.fn(),
      onFlag: vi.fn(),
      onFocusSearch: vi.fn(),
      onToggleSettings: vi.fn(),
      onToggleHelp: vi.fn(),
      onTogglePipeline: vi.fn(),
      onEscape: vi.fn(),
    };

    const { getByTestId } = render(<RouterHarness mode="grid" callbacks={cbs} />);

    const editableIds = ['text-input', 'text-area', 'select-box', 'editable-div'] as const;
    for (const id of editableIds) {
      const el = getByTestId(id);
      el.focus();

      for (const key of ['h', 'j', '1', 'p', 'x', '/', ',', '?', 'g']) {
        fireEvent.keyDown(el, { key });
      }
    }

    expect(cbs.onMoveLeft).not.toHaveBeenCalled();
    expect(cbs.onMoveDown).not.toHaveBeenCalled();
    expect(cbs.onRate).not.toHaveBeenCalled();
    expect(cbs.onFlag).not.toHaveBeenCalled();
    expect(cbs.onFocusSearch).not.toHaveBeenCalled();
    expect(cbs.onToggleSettings).not.toHaveBeenCalled();
    expect(cbs.onToggleHelp).not.toHaveBeenCalled();
    expect(cbs.onTogglePipeline).not.toHaveBeenCalled();

    // Pressing Escape inside an input blurs it without invoking onEscape
    const input = getByTestId('text-input');
    input.focus();
    expect(document.activeElement).toBe(input);
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(document.activeElement).not.toBe(input);
    expect(cbs.onEscape).not.toHaveBeenCalled();

    // Ctrl+, still works globally from an input
    input.focus();
    fireEvent.keyDown(input, { key: ',', ctrlKey: true });
    expect(cbs.onToggleSettings).toHaveBeenCalledTimes(1);
  });

  it('handles M2 view chords (g t, g c, g r, g o, g d), Ctrl+K command bar, and Loupe burst keys ([ ] b)', () => {
    const cbs = {
      onNavigateView: vi.fn(),
      onToggleCommandSearch: vi.fn(),
      onToggleFaces: vi.fn(),
      onToggleEdit: vi.fn(),
      onToggleCrop: vi.fn(),
      onToggleCompare: vi.fn(),
      onUndo: vi.fn(),
      onBurstPrev: vi.fn(),
      onBurstNext: vi.fn(),
      onBurstPickWinner: vi.fn(),
    };

    const { rerender, getByTestId } = render(<RouterHarness mode="grid" callbacks={cbs} />);

    for (const [second, expectedView] of [
      ['t', 'timeline'],
      ['l', 'folders'],
      ['i', 'inbox'],
      ['f', 'people'],
      ['c', 'collections'],
      ['r', 'trips'],
      ['b', 'books'],
      ['o', 'on_this_day'],
      ['d', 'duplicates'],
      ['s', 'shared_links'],
    ] as const) {
      fireEvent.keyDown(window, { key: 'g' });
      fireEvent.keyDown(window, { key: second });
      expect(cbs.onNavigateView).toHaveBeenLastCalledWith(expectedView);
    }

    // Ctrl+Z triggers onUndo outside inputs, NOT inside inputs
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
    expect(cbs.onUndo).toHaveBeenCalledTimes(1);

    const input = getByTestId('text-input');
    input.focus();
    fireEvent.keyDown(input, { key: 'z', ctrlKey: true });
    expect(cbs.onUndo).toHaveBeenCalledTimes(1);

    // Ctrl+K works even when focused inside an input
    fireEvent.keyDown(input, { key: 'k', ctrlKey: true });
    expect(cbs.onToggleCommandSearch).toHaveBeenCalledTimes(1);
    input.blur();

    // Loupe face toggle (f), edit (e), crop (r), compare (\), and burst navigation & pick winner
    rerender(<RouterHarness mode="loupe" callbacks={cbs} />);
    fireEvent.keyDown(window, { key: 'f' });
    fireEvent.keyDown(window, { key: 'e' });
    fireEvent.keyDown(window, { key: 'r' });
    fireEvent.keyDown(window, { key: '\\' });
    fireEvent.keyDown(window, { key: '[' });
    fireEvent.keyDown(window, { key: ']' });
    fireEvent.keyDown(window, { key: 'b' });

    expect(cbs.onToggleFaces).toHaveBeenCalledTimes(1);
    expect(cbs.onToggleEdit).toHaveBeenCalledTimes(1);
    expect(cbs.onToggleCrop).toHaveBeenCalledTimes(1);
    expect(cbs.onToggleCompare).toHaveBeenCalledTimes(1);
    expect(cbs.onBurstPrev).toHaveBeenCalledTimes(1);
    expect(cbs.onBurstNext).toHaveBeenCalledTimes(1);
    expect(cbs.onBurstPickWinner).toHaveBeenCalledTimes(1);
  });

  it('does not swallow rating, flagging, or grid navigation keys when callbacks are omitted', () => {
    render(<RouterHarness mode="grid" callbacks={{}} />);

    for (const key of ['0', '5', 'p', 'x', 'u', 'Enter', 'h', 'j', 'k', 'l']) {
      const ev = new KeyboardEvent('keydown', { key, cancelable: true });
      window.dispatchEvent(ev);
      expect(ev.defaultPrevented).toBe(false);
    }
  });

  afterEach(() => {
    resetAppStore();
  });

  it('handles V (layout toggle), Shift+J (badge overlay cycle without colliding with j down), and Ctrl+A / Cmd+A (select all)', () => {
    const cbs = {
      onMoveDown: vi.fn(),
      onToggleGridLayout: vi.fn(),
      onCycleBadgeOverlay: vi.fn(),
      onSelectAll: vi.fn(),
    };

    render(<RouterHarness mode="grid" callbacks={cbs} />);

    fireEvent.keyDown(window, { key: 'v' });
    fireEvent.keyDown(window, { key: 'V', shiftKey: true });
    fireEvent.keyDown(window, { key: 'j' });
    fireEvent.keyDown(window, { key: 'J', shiftKey: true });
    fireEvent.keyDown(window, { key: 'a', ctrlKey: true });
    fireEvent.keyDown(window, { key: 'a', metaKey: true });

    expect(cbs.onToggleGridLayout).toHaveBeenCalledTimes(2);
    expect(cbs.onMoveDown).toHaveBeenCalledTimes(1);
    expect(cbs.onCycleBadgeOverlay).toHaveBeenCalledTimes(1);
    expect(cbs.onSelectAll).toHaveBeenCalledTimes(2);
  });

  it('guarantees zero hotkey leaks while Dialog is open, traps Tab focus, and closes Dialog on Escape', () => {
    const cbs = {
      onMoveLeft: vi.fn(),
      onMoveRight: vi.fn(),
      onRate: vi.fn(),
      onFlag: vi.fn(),
      onToggleGridLayout: vi.fn(),
      onCycleBadgeOverlay: vi.fn(),
      onSelectAll: vi.fn(),
      onNavigateView: vi.fn(),
    };

    function DialogRouterHarness() {
      const [open, setOpen] = useState(true);
      useVimRouter({ mode: 'grid', pipelineOpen: false, ...cbs });
      return (
        <div>
          <button type="button" data-testid="outside-btn" onClick={() => setOpen(true)}>
            Open
          </button>
          <Dialog open={open} onClose={() => setOpen(false)} ariaLabel="Test Dialog">
            <button type="button" data-testid="dlg-first">
              First
            </button>
            <button type="button" data-testid="dlg-last">
              Last
            </button>
          </Dialog>
        </div>
      );
    }

    render(<DialogRouterHarness />);

    expect(useAppStore.getState().openDialogCount).toBe(1);
    expect(screen.getByRole('dialog', { name: 'Test Dialog' })).toHaveAttribute('aria-modal', 'true');

    // Every bare/chord/grid shortcut MUST NOT fire while Dialog is open
    for (const key of ['h', 'l', '5', 'p', 'x', 'u', 'v', 'J']) {
      fireEvent.keyDown(window, { key });
    }
    fireEvent.keyDown(window, { key: 'a', ctrlKey: true });
    fireEvent.keyDown(window, { key: 'g' });
    fireEvent.keyDown(window, { key: 'c' });

    expect(cbs.onMoveLeft).not.toHaveBeenCalled();
    expect(cbs.onMoveRight).not.toHaveBeenCalled();
    expect(cbs.onRate).not.toHaveBeenCalled();
    expect(cbs.onFlag).not.toHaveBeenCalled();
    expect(cbs.onToggleGridLayout).not.toHaveBeenCalled();
    expect(cbs.onCycleBadgeOverlay).not.toHaveBeenCalled();
    expect(cbs.onSelectAll).not.toHaveBeenCalled();
    expect(cbs.onNavigateView).not.toHaveBeenCalled();

    // Tab wraps from last focusable back to first inside Dialog
    const first = screen.getByTestId('dlg-first');
    const last = screen.getByTestId('dlg-last');
    last.focus();
    fireEvent.keyDown(last, { key: 'Tab' });
    expect(document.activeElement).toBe(first);

    // Shift+Tab wraps from first back to last
    fireEvent.keyDown(first, { key: 'Tab', shiftKey: true });
    expect(document.activeElement).toBe(last);

    // Escape closes Dialog and decrements openDialogCount back to 0
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog', { name: 'Test Dialog' })).not.toBeInTheDocument();
    expect(useAppStore.getState().openDialogCount).toBe(0);

    // Shortcuts resume cleanly once Dialog closes
    fireEvent.keyDown(window, { key: '4' });
    expect(cbs.onRate).toHaveBeenCalledWith(4);
  });
});
