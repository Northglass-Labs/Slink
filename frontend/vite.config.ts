import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
// Every image build runs `tsc -b && vite build`, which loads this file and
// what it imports: only packages CI's merge job leaves to the daily run, never
// merges itself (a test holds these imports to that list). Vitest's settings
// live in vitest.config.ts, so no test-framework code runs inside the build.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': {
        target: process.env.VITE_API_URL || 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
