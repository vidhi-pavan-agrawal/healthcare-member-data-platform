import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// In local dev, proxy /v1 and /healthz to the backend container so the
// admin SPA can call the API without CORS configuration.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/v1': 'http://localhost:8000',
      '/healthz': 'http://localhost:8000',
    },
  },
});
