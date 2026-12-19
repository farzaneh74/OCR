/// <reference types="vitest/config" />
import { fileURLToPath, URL } from 'node:url'
import { defineConfig, type UserConfig } from 'vite'

// Where /api goes when this server is hit directly — `npm run dev` on a laptop,
// against the api published on the host. In the compose stacks nginx sends /api
// to the API itself and it never reaches this proxy.
const apiTarget = process.env.API_PROXY_TARGET ?? 'http://localhost:8080'

export default defineConfig(async ({ isPreview }): Promise<UserConfig> => ({
  // Imported only when they are used. The frontend image ships dist/ and vite
  // alone — the build and test toolchain stays in the build stage — and
  // preview, which serves the finished bundle, needs neither plugin.
  plugins: isPreview ? [] : [
    (await import('@vitejs/plugin-react')).default(),
    (await import('@tailwindcss/vite')).default(),
  ],
  // The version the login page prints under the form.
  define: {
    __APP_VERSION__: JSON.stringify(process.env.npm_package_version ?? ''),
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  // `npm test`. jsdom, no CSS: the tests assert what is rendered and what is
  // sent, not how it looks.
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    include: ['src/**/*.test.{ts,tsx}'],
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        'src/**/*.test.{ts,tsx}', 'src/test/**', 'src/main.tsx', 'src/types.ts',
        // Generated shadcn primitives: vendored, exercised through the pages.
        'src/components/ui/**',
        // Needs a real worker and OffscreenCanvas. What it runs, tiff-decode.ts,
        // is tested; this file only hands the pixels to a canvas.
        'src/lib/tiff.worker.ts',
      ],
      reporter: ['text-summary', 'html'],
      // A floor a little under where the suite stands (94% / 93% / 83% / 94%),
      // so new code arriving without tests fails `npm run test:coverage`
      // instead of quietly lowering the number.
      thresholds: { statements: 90, branches: 88, functions: 78, lines: 90 },
    },
  },
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
      }
    }
  },
  // `npm run preview` is what the frontend container runs, behind nginx. It
  // serves dist/ with the SPA fallback and gzip, and sends every file no-cache
  // with an ETag, so index.html is never stale after a deploy.
  preview: {
    host: true,
    port: 3000,
    strictPort: true,
    // Any Host header. Preview otherwise answers 403 to every name but
    // localhost and bare IPs — which includes the name users type (nginx
    // passes it on) and the API's status check at FRONTEND_URL.
    allowedHosts: true,
  },
}))
