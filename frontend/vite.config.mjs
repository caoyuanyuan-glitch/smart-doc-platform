import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'
import fs from 'node:fs'
import path from 'node:path'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'

const projectRoot = path.dirname(fileURLToPath(import.meta.url))
const sourceDir = path.join(projectRoot, 'src')
const elementPlusComponentsDir = path.join(
  projectRoot,
  'node_modules/element-plus/es/components'
)

function listSourceFiles(dir) {
  if (!fs.existsSync(dir)) return []
  const entries = fs.readdirSync(dir, { withFileTypes: true })
  return entries.flatMap((entry) => {
    const fullPath = path.join(dir, entry.name)
    if (entry.isDirectory()) return listSourceFiles(fullPath)
    return /\.(vue|js|ts)$/.test(entry.name) ? [fullPath] : []
  })
}

function toKebabCase(name) {
  return name
    .replace(/([a-z0-9])([A-Z])/g, '$1-$2')
    .replace(/([A-Z])([A-Z][a-z])/g, '$1-$2')
    .toLowerCase()
}

// 路由页为懒加载，unplugin-vue-components 在转换阶段才注入 Element Plus 样式，
// 运行时首次访问会触发二次预构建并整页刷新。这里在启动前扫描模板标签，
// 把对应组件样式一次性纳入预构建，避免运行中重载。
function collectElementPlusStyleDeps() {
  if (!fs.existsSync(elementPlusComponentsDir)) return []
  const names = new Set()
  for (const file of listSourceFiles(sourceDir)) {
    const code = fs.readFileSync(file, 'utf8')
    for (const match of code.matchAll(/<el-([a-z0-9-]+)/g)) {
      names.add(match[1])
    }
    for (const match of code.matchAll(/<(El[A-Z][A-Za-z0-9]*)/g)) {
      names.add(toKebabCase(match[1].slice(2)))
    }
  }
  return [...names]
    .filter((name) =>
      fs.existsSync(path.join(elementPlusComponentsDir, name, 'style/css.mjs'))
    )
    .sort()
    .map((name) => `element-plus/es/components/${name}/style/css`)
}

export default defineConfig({
  plugins: [
    vue(),
    // Element Plus 按需引入：模板中出现的 el-* 组件自动导入组件与样式，
    // 替代原先 main.js 中的全量 app.use(ElementPlus)
    Components({
      resolvers: [ElementPlusResolver()],
      dts: false
    }),
    {
      // element-plus 的 es/index.mjs 入口顶层仅有 import/export（无副作用调用），
      // 但 Rollup 将其视为有副作用，导致 `import { ElMessage } from 'element-plus'`
      // 无法被 tree-shake，整个库被全量打包。此处显式声明入口无副作用以恢复摇树。
      name: 'force-tree-shake-element-plus',
      transform(code, id) {
        if (id.includes('/element-plus/es/index.mjs')) {
          return { code, moduleSideEffects: false }
        }
      }
    }
  ],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  optimizeDeps: {
    holdUntilCrawlEnd: true,
    // 路由页面为懒加载，默认只扫描 index.html 会在运行时才发现新的
    // Element Plus 组件依赖，触发二次预构建并强制整页刷新。预先扫描
    // 全部源码，把依赖一次性收集完整。
    entries: ['./index.html', './src/**/*.{vue,js,ts}'],
    include: [
      'vue',
      'vue-router',
      'pinia',
      'axios',
      'element-plus',
      'element-plus/es',
      ...collectElementPlusStyleDeps()
    ]
  },
  build: {
    chunkSizeWarningLimit: 800,
    rollupOptions: {
      output: {
        // 只对明确的公共依赖做稳定分包（利于长缓存），其余交给 Rollup 默认机制：
        // 动态 import 的库（pdfjs-dist / jszip）保持独立 chunk 按需加载，
        // element-plus 按需组件随使用页面自然聚合。
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('/echarts/') || id.includes('/zrender/')) return 'echarts'
          if (id.includes('/vue/') || id.includes('/vue-router/') || id.includes('/pinia/')) return 'vue-vendor'
          if (id.includes('/axios/')) return 'axios'
        }
      }
    }
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: true,
    // 预览网关下关闭 HMR，避免 WebSocket 断连和按需依赖发现导致整页刷新
    hmr: false,
    warmup: {
      clientFiles: [
        './src/views/Review.vue',
        './src/views/Polish.vue'
      ]
    },
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        secure: false,
        ws: true,
        proxyTimeout: 600000,
        timeout: 600000,
        rewrite: (path) => path.replace(/^\/api/, '/api'),
        configure: (proxy, options) => {
          proxy.on('proxyReq', (proxyReq, req, res) => {
            proxyReq.setTimeout(600000)
          })
          proxy.on('error', (err, req, res) => {
            console.error('Proxy error:', err.message)
          })
        }
      }
    }
  },
  preview: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: true,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        secure: false,
        ws: true,
        proxyTimeout: 600000,
        timeout: 600000
      }
    }
  }
})
