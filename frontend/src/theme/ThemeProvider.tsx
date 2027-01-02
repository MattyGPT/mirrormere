import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import type { ThemeResponse, ThemeTokens } from '../api/types';

export const TOKYO_NIGHT_FALLBACK: ThemeTokens = {
  bg: '#1a1b26',
  bg_elevated: '#24283b',
  fg: '#c0caf5',
  fg_muted: '#7882b0',
  accent: '#7aa2f7',
  border: '#2f3549',
  danger: '#f7768e',
  warning: '#e0af68',
  success: '#9ece6a',
  radius_px: 6,
};

export const LIGHT_FALLBACK: ThemeTokens = {
  bg: '#f5f6fa',
  bg_elevated: '#ffffff',
  fg: '#1e2030',
  fg_muted: '#525a75',
  accent: '#1e66d0',
  border: '#d6dae8',
  danger: '#c61a3b',
  warning: '#9a5b00',
  success: '#257926',
  radius_px: 6,
};

export type ThemeMode = 'omarchy' | 'dark' | 'light' | 'system';

export const DEFAULT_THEME_RESPONSE: ThemeResponse = {
  source: 'fallback_tokyo_night',
  tokens: TOKYO_NIGHT_FALLBACK,
};

/** Parse `#rgb`, `#rrggbb`, or `#rrggbbaa` into normalized `[r, g, b]` 0..255 values. */
export function parseHexColor(color: string): [number, number, number] | null {
  const cleaned = color.trim().replace(/^#/, '');
  if (cleaned.length === 3 || cleaned.length === 4) {
    const r = parseInt(cleaned[0]! + cleaned[0]!, 16);
    const g = parseInt(cleaned[1]! + cleaned[1]!, 16);
    const b = parseInt(cleaned[2]! + cleaned[2]!, 16);
    if (Number.isNaN(r) || Number.isNaN(g) || Number.isNaN(b)) return null;
    return [r, g, b];
  }
  if (cleaned.length === 6 || cleaned.length === 8) {
    const r = parseInt(cleaned.slice(0, 2), 16);
    const g = parseInt(cleaned.slice(2, 4), 16);
    const b = parseInt(cleaned.slice(4, 6), 16);
    if (Number.isNaN(r) || Number.isNaN(g) || Number.isNaN(b)) return null;
    return [r, g, b];
  }
  return null;
}

function linearizeSrgbChannel(channel255: number): number {
  const c = channel255 / 255;
  return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
}

/** WCAG 2.1 relative luminance in `[0, 1]`. */
export function relativeLuminance(hex: string): number {
  const rgb = parseHexColor(hex);
  if (!rgb) return 0;
  const r = linearizeSrgbChannel(rgb[0]);
  const g = linearizeSrgbChannel(rgb[1]);
  const b = linearizeSrgbChannel(rgb[2]);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG 2.1 contrast ratio in `[1, 21]`. */
export function contrastRatio(hexA: string, hexB: string): number {
  const lumA = relativeLuminance(hexA);
  const lumB = relativeLuminance(hexB);
  const lighter = Math.max(lumA, lumB);
  const darker = Math.min(lumA, lumB);
  return (lighter + 0.05) / (darker + 0.05);
}

/** Select the highest-contrast WCAG AA foreground color (`darkFg` or `lightFg`) for `bgHex`. */
export function computeContrastingForeground(
  bgHex: string,
  darkFg = '#11121a',
  lightFg = '#ffffff',
): string {
  const darkContrast = contrastRatio(bgHex, darkFg);
  const lightContrast = contrastRatio(bgHex, lightFg);
  return lightContrast >= darkContrast ? lightFg : darkFg;
}

export function isLightColor(hex: string): boolean {
  return relativeLuminance(hex) > 0.35;
}

export function applyThemeTokens(tokens: ThemeTokens): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  const bg = tokens.bg || TOKYO_NIGHT_FALLBACK.bg;
  const bgElevated = tokens.bg_elevated || TOKYO_NIGHT_FALLBACK.bg_elevated;
  const fg = tokens.fg || TOKYO_NIGHT_FALLBACK.fg;
  const fgMuted = tokens.fg_muted || TOKYO_NIGHT_FALLBACK.fg_muted;
  const accent = tokens.accent || TOKYO_NIGHT_FALLBACK.accent;
  const border = tokens.border || TOKYO_NIGHT_FALLBACK.border;
  const danger = tokens.danger || TOKYO_NIGHT_FALLBACK.danger;
  const warning = tokens.warning || TOKYO_NIGHT_FALLBACK.warning;
  const success = tokens.success || TOKYO_NIGHT_FALLBACK.success;

  const isLight = isLightColor(bg);
  const accentFg = computeContrastingForeground(accent);
  const dangerFg = computeContrastingForeground(danger);
  const warningFg = computeContrastingForeground(warning);
  const successFg = computeContrastingForeground(success);

  root.style.setProperty('--mm-bg', bg);
  root.style.setProperty('--mm-bg-elevated', bgElevated);
  root.style.setProperty('--mm-fg', fg);
  root.style.setProperty('--mm-fg-muted', fgMuted);
  root.style.setProperty('--mm-accent', accent);
  root.style.setProperty('--mm-accent-fg', accentFg);
  root.style.setProperty('--mm-border', border);
  root.style.setProperty('--mm-danger', danger);
  root.style.setProperty('--mm-danger-fg', dangerFg);
  root.style.setProperty('--mm-warning', warning);
  root.style.setProperty('--mm-warning-fg', warningFg);
  root.style.setProperty('--mm-success', success);
  root.style.setProperty('--mm-success-fg', successFg);
  root.style.setProperty(
    '--mm-scrim',
    isLight ? 'rgba(15, 23, 42, 0.52)' : 'rgba(0, 0, 0, 0.72)',
  );
  const radius = Number.isFinite(tokens.radius_px) ? `${tokens.radius_px}px` : '6px';
  root.style.setProperty('--mm-radius', radius);

  // Dynamically toggle html.dark & color-scheme so browser inputs, scrollbars, and Tailwind adapt
  root.classList.toggle('dark', !isLight);
  root.classList.toggle('light', isLight);
  root.style.colorScheme = isLight ? 'light' : 'dark';
  root.dataset.themeScheme = isLight ? 'light' : 'dark';

  const themeColorMeta = document.querySelector('meta[name="theme-color"]');
  if (themeColorMeta) {
    themeColorMeta.setAttribute('content', bg);
  }
}

interface ThemeContextValue {
  theme: ThemeResponse;
  mode: ThemeMode;
  activeTokens: ThemeTokens;
  isLightTheme: boolean;
  accentFg: string;
  setServerTheme: (next: ThemeResponse) => void;
  setThemeMode: (mode: ThemeMode) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

interface ThemeProviderProps {
  initialTheme?: ThemeResponse;
  initialMode?: ThemeMode;
  children: React.ReactNode;
}

export function ThemeProvider({
  initialTheme = DEFAULT_THEME_RESPONSE,
  initialMode = 'omarchy',
  children,
}: ThemeProviderProps) {
  const [serverTheme, setServerThemeState] = useState<ThemeResponse>(initialTheme);
  const [mode, setMode] = useState<ThemeMode>(initialMode);
  const [prefersLight, setPrefersLight] = useState<boolean>(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return false;
    return window.matchMedia('(prefers-color-scheme: light)').matches;
  });

  useEffect(() => {
    if (typeof window === 'undefined' || !window.matchMedia) return;
    const mq = window.matchMedia('(prefers-color-scheme: light)');
    const handler = (e: MediaQueryListEvent) => setPrefersLight(e.matches);
    mq.addEventListener('change', handler);
    return () => mq.removeEventListener('change', handler);
  }, []);

  const activeTokens = useMemo<ThemeTokens>(() => {
    if (mode === 'dark') return TOKYO_NIGHT_FALLBACK;
    if (mode === 'light') return LIGHT_FALLBACK;
    if (mode === 'system') return prefersLight ? LIGHT_FALLBACK : TOKYO_NIGHT_FALLBACK;
    return {
      ...TOKYO_NIGHT_FALLBACK,
      ...serverTheme.tokens,
    };
  }, [mode, prefersLight, serverTheme]);

  const isLightTheme = useMemo(
    () => isLightColor(activeTokens.bg || TOKYO_NIGHT_FALLBACK.bg),
    [activeTokens.bg],
  );

  const accentFg = useMemo(
    () => computeContrastingForeground(activeTokens.accent || TOKYO_NIGHT_FALLBACK.accent),
    [activeTokens.accent],
  );

  useEffect(() => {
    applyThemeTokens(activeTokens);
  }, [activeTokens]);

  const setServerTheme = useCallback((next: ThemeResponse) => {
    if (!next || !next.tokens) return;
    setServerThemeState({
      source: next.source || 'omarchy',
      tokens: {
        ...TOKYO_NIGHT_FALLBACK,
        ...next.tokens,
      },
    });
  }, []);

  const value = useMemo<ThemeContextValue>(
    () => ({
      theme: serverTheme,
      mode,
      activeTokens,
      isLightTheme,
      accentFg,
      setServerTheme,
      setThemeMode: setMode,
    }),
    [serverTheme, mode, activeTokens, isLightTheme, accentFg, setServerTheme],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) {
    throw new Error('useTheme must be used within a ThemeProvider');
  }
  return ctx;
}
