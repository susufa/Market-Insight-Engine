import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vitejs.dev/config/
export default defineConfig({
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
  ],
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
