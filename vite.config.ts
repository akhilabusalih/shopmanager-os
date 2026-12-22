import { defineConfig, type Plugin, type ViteDevServer } from 'vite'
import path from 'path'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'

const monitorTarget = process.env.SHOP_MONITOR_DEV_TARGET || 'http://127.0.0.1:8765'

function monitorShortcut(): Plugin {
  const install = ({ middlewares }: Pick<ViteDevServer, 'middlewares'>) => {
    middlewares.use((request, response, next) => {
      const pathname = request.url?.split('?', 1)[0]
      if ((request.method !== 'GET' && request.method !== 'HEAD') ||
          (pathname !== '/monitor' && pathname !== '/monitor/')) return next()

      response.writeHead(302, {
        Location: new URL('/monitor/', monitorTarget).href,
        'Cache-Control': 'no-store',
      })
      response.end()
    })
  }

  return { name: 'shop-monitor-shortcut', configureServer: install, configurePreviewServer: install }
}

function figmaAssetResolver() {
  return {
    name: 'figma-asset-resolver',
    resolveId(id: string) {
      if (id.startsWith('figma:asset/')) {
        const filename = id.replace('figma:asset/', '')
        return path.resolve(__dirname, 'src/assets', filename)
      }
    },
  }
}

export default defineConfig({
  plugins: [
    monitorShortcut(),
    figmaAssetResolver(),
    // The React and Tailwind plugins are both required for Make, even if
    // Tailwind is not being actively used – do not remove them
    react(),
    tailwindcss(),
  ],
  resolve: {
    alias: {
      // Alias @ to the src directory
      '@': path.resolve(__dirname, './src'),
    },
  },

  // File types to support raw imports. Never add .css, .tsx, or .ts files to this.
  assetsInclude: ['**/*.svg', '**/*.csv'],
  
  server: {
    proxy: {
      '/__shop_telemetry': {
        target: monitorTarget,
        changeOrigin: true,
      },
      '/api': {
        target: process.env.SHOP_BACKEND_DEV_TARGET || 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})
