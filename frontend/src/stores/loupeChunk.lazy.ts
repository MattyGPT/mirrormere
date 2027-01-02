import { lazy } from 'react';

/**
 * Production / dev code-split LoupeView chunk loaded on demand via `React.lazy`.
 */
export const LazyLoupeView = lazy(() =>
  import('../views/LoupeView').then((m) => ({ default: m.LoupeView })),
);
