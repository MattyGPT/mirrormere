import { LoupeView } from '../views/LoupeView';

/**
 * Synchronous LoupeView entry used by Vitest so fake-timer integration tests
 * (e.g. NanoBananaAutoOpen) never race on-demand Vite SSR dynamic imports.
 * In `vite dev` and `vite build`, `vite.config.ts` aliases this module to
 * `loupeChunk.lazy.ts`, which code-splits `LoupeView` via `React.lazy`.
 */
export const LazyLoupeView = LoupeView;
