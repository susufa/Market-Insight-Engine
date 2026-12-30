import { readFileSync } from 'node:fs'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const pkg = JSON.parse(
  readFileSync(new URL('./package.json', import.meta.url), 'utf-8'),
) as { version: string }

// https://vitejs.dev/config/
export default defineConfig({
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
  },
  // Relative base keeps the same build working both on the Vite dev server and
  // behind FastAPI's StaticFiles mount at /ui.
  base: './',
  cacheDir: '../.cache/vite',
  plugins: [
    react(),
    tailwindcss(),
    {
      name: 'mie-external-custom-theme',
      transformIndexHtml: {
        order: 'post',
        handler(html) {
          if (html.includes('./custom-theme.css')) return html;
          return html.replace(
            '</head>',
            '    <link rel="stylesheet" href="./custom-theme.css" />\n  </head>',
          );
        },
      },
    },
    {
      name: 'mie-relative-fonts-css',
      enforce: 'post',
      generateBundle(_options, bundle) {
        for (const chunk of Object.values(bundle)) {
          if (chunk.type === 'asset' && chunk.fileName.endsWith('.css') && typeof chunk.source === 'string') {
            chunk.source = chunk.source
              .replaceAll('url("/fonts/', 'url("../fonts/')
              .replaceAll("url('/fonts/", "url('../fonts/")
              .replaceAll('url(/fonts/', 'url(../fonts/');
          }
        }
      },
    },
  ],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          if (id.includes('node_modules/react') || id.includes('node_modules/react-dom')) {
            return 'vendor-react';
          }
          if (id.includes('node_modules/lucide-react')) {
            return 'vendor-icons';
          }
          if (id.endsWith('/src/i18n/zhCN.ts')) {
            return 'i18n-zh-cn';
          }
          if (id.endsWith('/src/i18n/zhTW.ts')) {
            return 'i18n-zh-tw';
          }
          if (id.endsWith('/src/i18n/enUS.ts')) {
            return 'i18n-en-us';
          }
          return undefined;
        },
      },
    },
  },
  server: {
    port: 3000,
    host: '127.0.0.1',
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/custom-theme.css': {
        target: 'http://127.0.0.1:8000/ui',
        changeOrigin: true,
      },
    },
  },
})
