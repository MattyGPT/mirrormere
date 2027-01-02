import { resolve } from 'node:path';
import { defineConfig } from 'vite';

export default defineConfig({
  publicDir: false,
  build: {
    outDir: resolve(__dirname, '../backend/mirrormere/static/share'),
    emptyOutDir: true,
    sourcemap: false,
    cssCodeSplit: true,
    minify: 'esbuild',
    target: 'es2022',
    assetsInlineLimit: 0,
    rollupOptions: {
      input: {
        'share-gallery': resolve(__dirname, 'share-templates/share-gallery.ts'),
        'public-home': resolve(__dirname, 'share-templates/public-home.ts'),
        'offline-gallery': resolve(__dirname, 'share-templates/offline-gallery.ts'),
      },
      output: {
        format: 'es',
        entryFileNames: '[name].js',
        chunkFileNames: 'chunks/[name].js',
        assetFileNames: '[name][extname]',
        intro: '"use strict";(() => {',
        outro: '})();',
      },
    },
  },
});
