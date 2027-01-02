import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { HelpView } from '../HelpView';

const ALL_SECTION_IDS = [
  'getting-started',
  'shortcuts',
  'sd-import-batch',
  'inbox-folders',
  'darkroom-denoise',
  'search-organization',
  'print-studio',
  'cli-mcp',
  'remote-privacy',
] as const;

describe('HelpView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders all 9 guide sections, desktop/mobile TOCs, and keycap shortcuts', () => {
    render(<HelpView />);

    expect(screen.getByTestId('help-view')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: /Help & Reference/i })).toBeInTheDocument();
    expect(screen.getByTestId('help-desktop-toc')).toBeInTheDocument();
    expect(screen.getByTestId('help-mobile-toc')).toBeInTheDocument();

    for (const id of ALL_SECTION_IDS) {
      expect(screen.getByTestId(`help-section-${id}`)).toBeInTheDocument();
      expect(screen.getByTestId(`help-toc-item-${id}`)).toBeInTheDocument();
    }

    // Verify core section titles are present
    expect(screen.getByText(/Getting Started & Core Philosophy/i)).toBeInTheDocument();
    expect(screen.getByText(/Keyboard Shortcuts & Vim Navigation/i)).toBeInTheDocument();
    expect(screen.getByText(/SD Card Shoot Importer & Batch Develop/i)).toBeInTheDocument();
    expect(screen.getByText(/Inbox & Folder Organization Workflows/i)).toBeInTheDocument();
    expect(
      screen.getByText(/WebGL2 Linear Darkroom & DeepPRIME-Class RAW AI Denoise/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Search Operators & Smart Organization/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Print Studio: Photo Books, Printable Calendars & Share Proofing/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/CLI, Local AI Models & MCP Server/i)).toBeInTheDocument();
    expect(screen.getByText(/Remote Access, Android App & Privacy/i)).toBeInTheDocument();

    // Verify keycaps in the shortcuts section
    const shortcutsSection = screen.getByTestId('help-section-shortcuts');
    const kbds = Array.from(shortcutsSection.querySelectorAll('kbd')).map(
      (el) => el.textContent?.trim() ?? '',
    );
    for (const key of [
      'h',
      'j',
      'k',
      'l',
      'V',
      'J',
      'Ctrl+A',
      'P',
      'X',
      'U',
      'E',
      'I',
      'Z',
      'F',
      '\\',
      'Ctrl+Z',
      'Ctrl+Shift+Z',
      'Alt+Drag',
      '/',
      'Ctrl+K',
      'A',
      '?',
      'Esc',
    ]) {
      expect(kbds).toContain(key);
    }
  });

  it('filters sections and highlights matches live for denoise, trash, calendar, gpx, z, and mcp', () => {
    const { container } = render(<HelpView />);
    const input = screen.getByTestId('help-search-input');

    // 1. "denoise" -> matches SD import, Darkroom/Denoise, CLI (not Getting Started or Print Studio)
    fireEvent.change(input, { target: { value: 'denoise' } });
    expect(screen.getByTestId('help-section-darkroom-denoise')).toBeInTheDocument();
    expect(screen.getByTestId('help-section-cli-mcp')).toBeInTheDocument();
    expect(screen.queryByTestId('help-section-print-studio')).not.toBeInTheDocument();
    expect(container.querySelectorAll('mark').length).toBeGreaterThan(0);
    expect(screen.getByTestId('help-match-summary')).toHaveTextContent(/matches? across/i);

    // 2. "trash" -> surfaces Inbox Immediate Trash workflow & Del shortcut
    fireEvent.change(input, { target: { value: 'trash' } });
    expect(screen.getByTestId('help-section-inbox-folders')).toBeInTheDocument();
    expect(screen.getByTestId('help-card-inbox-immediate-trash')).toBeInTheDocument();
    expect(screen.queryByTestId('help-section-print-studio')).not.toBeInTheDocument();

    // 3. "calendar" -> surfaces Print Studio printable calendars & Guest Proofing loop
    fireEvent.change(input, { target: { value: 'calendar' } });
    expect(screen.getByTestId('help-section-print-studio')).toBeInTheDocument();
    expect(screen.getByTestId('help-card-printable-calendars')).toBeInTheDocument();
    expect(screen.queryByTestId('help-section-sd-import-batch')).not.toBeInTheDocument();

    // 4. "gpx" -> surfaces Camera-to-Phone GPX Bridge & Multi-Stop Story Trips
    fireEvent.change(input, { target: { value: 'gpx' } });
    expect(screen.getByTestId('help-section-search-organization')).toBeInTheDocument();
    expect(screen.getByTestId('help-card-gpx-story-trips')).toBeInTheDocument();
    expect(screen.queryByTestId('help-section-inbox-folders')).not.toBeInTheDocument();

    // 5. "z" -> surfaces 1:1 Native Zoom / Eye-Locked Burst Zoom & Ctrl+Z Undo shortcuts cleanly
    fireEvent.change(input, { target: { value: 'z' } });
    const shortcuts = screen.getByTestId('help-section-shortcuts');
    expect(shortcuts).toHaveTextContent(/Eye-Locked Burst Zoom/i);
    expect(shortcuts).toHaveTextContent(/Ctrl\+Z/);
    expect(within(shortcuts).getByText(/History Undo/i)).toBeInTheDocument();
    expect(shortcuts.querySelectorAll('kbd mark').length).toBeGreaterThan(0);

    // 6. "mcp" -> surfaces CLI & MCP Server section and JSON config snippet
    fireEvent.change(input, { target: { value: 'mcp' } });
    expect(screen.getByTestId('help-section-cli-mcp')).toBeInTheDocument();
    expect(screen.getByTestId('help-cli-cli-mcp')).toBeInTheDocument();
    expect(screen.getByTestId('help-copy-mcp-config')).toBeInTheDocument();
    expect(screen.queryByTestId('help-section-inbox-folders')).not.toBeInTheDocument();

    // Clear restores all 9 sections
    fireEvent.click(screen.getByTestId('help-search-clear'));
    for (const id of ALL_SECTION_IDS) {
      expect(screen.getByTestId(`help-section-${id}`)).toBeInTheDocument();
    }
  });

  it('shows friendly empty state for unmatched queries and allows resetting', () => {
    render(<HelpView />);
    const input = screen.getByTestId('help-search-input');

    fireEvent.change(input, { target: { value: 'zzzz-nonexistent-topic-999' } });
    expect(screen.getByTestId('help-empty-state')).toBeInTheDocument();
    expect(screen.queryByTestId('help-section-getting-started')).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId('help-empty-clear-btn'));
    expect(screen.queryByTestId('help-empty-state')).not.toBeInTheDocument();
    expect(screen.getByTestId('help-section-getting-started')).toBeInTheDocument();
  });

  it('invokes navigation, settings, card import, shortcuts, and close callbacks', () => {
    const onClose = vi.fn();
    const onNavigateView = vi.fn();
    const onOpenSettings = vi.fn();
    const onOpenCardImport = vi.fn();
    const onOpenShortcuts = vi.fn();

    render(
      <HelpView
        onClose={onClose}
        onNavigateView={onNavigateView}
        onOpenSettings={onOpenSettings}
        onOpenCardImport={onOpenCardImport}
        onOpenShortcuts={onOpenShortcuts}
      />,
    );

    fireEvent.click(screen.getByTestId('help-close-btn'));
    expect(onClose).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId('help-open-shortcuts-btn'));
    expect(onOpenShortcuts).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId('help-open-card-import-btn'));
    expect(onOpenCardImport).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId('help-open-about-btn'));
    expect(onOpenSettings).toHaveBeenCalledWith('about');

    // In-section action buttons
    fireEvent.click(screen.getByTestId('help-action-inbox-immediate-trash'));
    expect(onNavigateView).toHaveBeenCalledWith('inbox');

    fireEvent.click(screen.getByTestId('help-action-semantic-folder-search'));
    expect(onNavigateView).toHaveBeenCalledWith('folders');

    fireEvent.click(screen.getByTestId('help-action-ai-print-curator'));
    expect(onNavigateView).toHaveBeenCalledWith('books');

    fireEvent.click(screen.getByTestId('help-action-raw-ai-denoise'));
    expect(onOpenSettings).toHaveBeenCalledWith('local-ai');

    fireEvent.click(screen.getByTestId('help-action-offline-mode-about'));
    expect(onOpenSettings).toHaveBeenCalledWith('about');
  });

  it('copies CLI commands to clipboard and scrolls when jumping via TOC', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });

    const scrollSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollSpy;

    render(<HelpView />);

    fireEvent.click(screen.getByTestId('help-toc-item-cli-mcp'));
    expect(scrollSpy).toHaveBeenCalled();

    const copyBtn = screen.getByTestId('help-copy-cli-mcp');
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('mirrormere mcp');
      expect(copyBtn).toHaveTextContent('Copied');
    });
  });
});
