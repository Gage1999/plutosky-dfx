/*
 * Vite configuration for the PlutoSky UI
 * Bundles into build/ui, and in development proxies the API and the
 * WebSocket to the backend named by PLUTOSKY_BACKEND
 */
import { defineConfig } from 'vite';

const backend = process.env.PLUTOSKY_BACKEND ?? 'http://127.0.0.1:8080';
const allowedHosts = (process.env.PLUTOSKY_ALLOWED_HOSTS ?? '').split(',').filter(Boolean);

export default defineConfig({
  // relative asset paths: the bundle works from any directory the service serves
  base: './',
  build: {
    outDir: '../../build/ui',
    emptyOutDir: true,
    target: 'es2022',
  },
  server: {
    host: '127.0.0.1',
    port: Number(process.env.PLUTOSKY_UI_PORT ?? 5173),
    strictPort: true,
    allowedHosts,
    proxy: {
      '/api': backend,
      '/ws': { target: backend, ws: true },
    },
  },
});
