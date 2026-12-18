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
  fg_muted: '#5c6482',
  accent: '#2e7de9',
  border: '#d6dae8',
  danger: '#d20f39',
  warning: '#df8e1d',
  success: '#40a02b',
  radius_px: 6,
};

export type ThemeMode = 'omarchy' | 'dark' | 'light' | 'system';

export const DEFAULT_THEME_RESPONSE: ThemeResponse = {
  source: 'fallback_tokyo_night',
  tokens: TOKYO_NIGHT_FALLBACK,
};

export function applyThemeTokens(tokens: ThemeTokens): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  root.style.setProperty('--mm-bg', tokens.bg || TOKYO_NIGHT_FALLBACK.bg);
  root.style.setProperty('--mm-bg-elevated', tokens.bg_elevated || TOKYO_NIGHT_FALLBACK.bg_elevated);
  root.style.setProperty('--mm-fg', tokens.fg || TOKYO_NIGHT_FALLBACK.fg);
  root.style.setProperty('--mm-fg-muted', tokens.fg_muted || TOKYO_NIGHT_FALLBACK.fg_muted);
  root.style.setProperty('--mm-accent', tokens.accent || TOKYO_NIGHT_FALLBACK.accent);
  root.style.setProperty('--mm-border', tokens.border || TOKYO_NIGHT_FALLBACK.border);
  root.style.setProperty('--mm-danger', tokens.danger || TOKYO_NIGHT_FALLBACK.danger);
  root.style.setProperty('--mm-warning', tokens.warning || TOKYO_NIGHT_FALLBACK.warning);
  root.style.setProperty('--mm-success', tokens.success || TOKYO_NIGHT_FALLBACK.success);
  const radius = Number.isFinite(tokens.radius_px) ? `${tokens.radius_px}px` : '6px';
  root.style.setProperty('--mm-radius', radius);
}

interface ThemeContextValue {
  theme: ThemeResponse;
  mode: ThemeMode;
  activeTokens: ThemeTokens;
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
      setServerTheme,
      setThemeMode: setMode,
    }),
    [serverTheme, mode, activeTokens, setServerTheme],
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
