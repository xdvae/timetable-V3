import path from 'node:path'
import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

const dirname = path.dirname(fileURLToPath(import.meta.url))

// Test-only config (Phase 6P.4). Kept separate from vite.config.js so the
// dev/prod pipeline is untouched: plain react transform (no tailwind scan,
// no compiler preset) plus a single forks worker, because parallel jsdom
// workers exceed the startup budget on small machines.
export default defineConfig({
  plugins: [react()],
  define: {
    "import.meta.env.VITE_API_URL": JSON.stringify(""),
    // Dummy project so the Supabase client exists in tests (auth flows spy
    // on supabase.auth.*); no network calls are made.
    "import.meta.env.VITE_SUPABASE_URL": JSON.stringify("https://test-project.supabase.co"),
    "import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY": JSON.stringify("sb_publishable_test"),
  },
  resolve: {
    alias: {
      '@': path.resolve(dirname, './src'),
    },
  },
  test: {
    pool: "forks",
    forks: { singleFork: true, isolate: true },
  },
})
