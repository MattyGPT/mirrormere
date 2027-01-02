import { create } from 'zustand';
import type { ParametricRecipe } from '../api/types';

export type GridLayoutMode = 'justified' | 'square';
export type BadgeOverlayMode = 'all' | 'minimal' | 'none';
export type SseConnectionStatus =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'shared';

export const GRID_LAYOUT_STORAGE_KEY = 'mm_grid_layout_mode';
export const BADGE_OVERLAY_STORAGE_KEY = 'mm_badge_overlay_mode';
export const COPIED_RECIPE_STORAGE_KEY = 'mm_copied_recipe';

const BADGE_CYCLE_ORDER: BadgeOverlayMode[] = ['all', 'minimal', 'none'];

function safeReadLocalStorage(key: string): string | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null;
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function safeWriteLocalStorage(key: string, value: string): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    window.localStorage.setItem(key, value);
  } catch {
    // ignore storage errors in restricted environments
  }
}

export function readCopiedRecipeFromStorage(): ParametricRecipe | null {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null;
    const raw = window.sessionStorage.getItem(COPIED_RECIPE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return parsed as ParametricRecipe;
    }
    return null;
  } catch {
    return null;
  }
}

function writeCopiedRecipeToStorage(recipe: ParametricRecipe | null): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return;
    if (recipe === null) {
      window.sessionStorage.removeItem(COPIED_RECIPE_STORAGE_KEY);
    } else {
      window.sessionStorage.setItem(COPIED_RECIPE_STORAGE_KEY, JSON.stringify(recipe));
    }
  } catch {
    // ignore storage errors
  }
}

function readInitialGridLayout(): GridLayoutMode {
  const raw = safeReadLocalStorage(GRID_LAYOUT_STORAGE_KEY);
  return raw === 'square' ? 'square' : 'justified';
}

function readInitialBadgeMode(): BadgeOverlayMode {
  const raw = safeReadLocalStorage(BADGE_OVERLAY_STORAGE_KEY);
  if (raw === 'minimal' || raw === 'none') return raw;
  return 'all';
}

export interface AppStoreState {
  gridLayoutMode: GridLayoutMode;
  badgeOverlayMode: BadgeOverlayMode;
  copiedRecipe: ParametricRecipe | null;
  openDialogCount: number;
  cardImportOpen: boolean;
  sseStatus: SseConnectionStatus;

  setGridLayoutMode: (mode: GridLayoutMode) => void;
  toggleGridLayoutMode: () => void;
  setBadgeOverlayMode: (mode: BadgeOverlayMode) => void;
  cycleBadgeOverlayMode: () => void;
  setCopiedRecipe: (recipe: ParametricRecipe | null) => void;
  syncCopiedRecipeFromStorage: () => ParametricRecipe | null;
  incrementDialogCount: () => void;
  decrementDialogCount: () => void;
  setCardImportOpen: (open: boolean) => void;
  setSseStatus: (status: SseConnectionStatus) => void;
}

export const useAppStore = create<AppStoreState>((set) => ({
  gridLayoutMode: readInitialGridLayout(),
  badgeOverlayMode: readInitialBadgeMode(),
  copiedRecipe: readCopiedRecipeFromStorage(),
  openDialogCount: 0,
  cardImportOpen: false,
  sseStatus: 'disconnected',

  setGridLayoutMode: (mode) => {
    safeWriteLocalStorage(GRID_LAYOUT_STORAGE_KEY, mode);
    set({ gridLayoutMode: mode });
  },

  toggleGridLayoutMode: () => {
    set((state) => {
      const next: GridLayoutMode = state.gridLayoutMode === 'justified' ? 'square' : 'justified';
      safeWriteLocalStorage(GRID_LAYOUT_STORAGE_KEY, next);
      return { gridLayoutMode: next };
    });
  },

  setBadgeOverlayMode: (mode) => {
    safeWriteLocalStorage(BADGE_OVERLAY_STORAGE_KEY, mode);
    set({ badgeOverlayMode: mode });
  },

  cycleBadgeOverlayMode: () => {
    set((state) => {
      const idx = BADGE_CYCLE_ORDER.indexOf(state.badgeOverlayMode);
      const next = BADGE_CYCLE_ORDER[(idx + 1) % BADGE_CYCLE_ORDER.length] ?? 'all';
      safeWriteLocalStorage(BADGE_OVERLAY_STORAGE_KEY, next);
      return { badgeOverlayMode: next };
    });
  },

  setCopiedRecipe: (recipe) => {
    writeCopiedRecipeToStorage(recipe);
    set({ copiedRecipe: recipe });
  },

  syncCopiedRecipeFromStorage: () => {
    const stored = readCopiedRecipeFromStorage();
    set({ copiedRecipe: stored });
    return stored;
  },

  incrementDialogCount: () => {
    set((state) => ({ openDialogCount: state.openDialogCount + 1 }));
  },

  decrementDialogCount: () => {
    set((state) => ({ openDialogCount: Math.max(0, state.openDialogCount - 1) }));
  },

  setCardImportOpen: (open) => {
    set({ cardImportOpen: open });
  },

  setSseStatus: (status) => {
    set({ sseStatus: status });
  },
}));

export function resetAppStore(): void {
  useAppStore.setState({
    gridLayoutMode: 'justified',
    badgeOverlayMode: 'all',
    copiedRecipe: null,
    openDialogCount: 0,
    cardImportOpen: false,
    sseStatus: 'disconnected',
  });
}
