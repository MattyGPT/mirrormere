import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8742',
        changeOrigin: false,
      },
      '/media': {
        target: 'http://127.0.0.1:8742',
        changeOrigin: false,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules/lucide-react')) return 'icons';
          if (
            id.includes('node_modules/react') ||
            id.includes('node_modules/@tanstack/react-virtual')
          ) {
            return 'vendor';
          }
          if (id.includes('/src/views/SettingsView') || id.includes('/src/views/PhotoBookView')) {
            return 'studio-views';
          }
          return undefined;
        },
      },
    },
  },
});
