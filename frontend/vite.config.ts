import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { configDefaults } from 'vitest/config';

// E2E（E-1）用 `vite preview` 承载生产构建，并镜像 frontend/security-headers.conf
// 的生产 nginx 安全头/CSP，验证构建产物在 CSP 下可正常加载（antd 内联样式需 unsafe-inline）。
const e2eSecurityHeaders = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'strict-origin-when-cross-origin',
  'X-Frame-Options': 'DENY',
  'Content-Security-Policy':
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
};

export default defineConfig({
  plugins: [react()],
  build: {
    // E-3a：路由级拆 chunk 后最大单 chunk 为 antd vendor（全量组件库按需 tree-shake 后仍约 1MB），
    // 阈值按实测最大 chunk 留少量余量设定，不用超大阈值掩盖单 chunk 过大。
    chunkSizeWarningLimit: 1200,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) {
            return undefined;
          }
          if (id.includes('@ant-design/icons-svg/')) return 'vendor-icons';
          if (id.includes('@xterm/')) return 'vendor-xterm';
          if (id.includes('guacamole-common-js')) {
            return 'vendor-guacamole';
          }
          if (/node_modules\/(react|react-dom|scheduler|react-router|react-router-dom)\//.test(id)) {
            return 'vendor-react';
          }
          return 'vendor-antd';
        }
      }
    }
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', ws: true },
      '/health': 'http://127.0.0.1:8000'
    }
  },
  preview: {
    port: 8417,
    strictPort: true,
    headers: e2eSecurityHeaders
  },
  test: {
    testTimeout: 20000,
    hookTimeout: 30000,
    teardownTimeout: 10000,
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
    globals: true,
    // e2e/ 由 Playwright 承载，vitest 不收（默认 include 会匹配 *.spec.ts）。
    exclude: [...configDefaults.exclude, 'e2e/**'],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json-summary', 'lcov'],
      reportsDirectory: './coverage',
      include: ['src/**/*.{ts,tsx}'],
      // 排除测试自身、测试基建、入口 bootstrap 与纯类型声明；
      // 其余默认排除（node_modules/dist/config 等）由 include 限定在 src 内天然规避。
      exclude: [
        'src/**/*.test.{ts,tsx}',
        'src/test/**',
        'src/main.tsx',
        'src/types/**',
        'src/pages/types.ts',
        'src/**/*.d.ts'
      ],
      // E-1（Q-03）：阈值按 2026-12-17 实测基线留小余量设定，防今后降级。
      // 实测（补管理端测试后）：整体 76.23/83.07/72.29/76.23，
      // settings 目录 91.97/83.8/85.81/91.97（stmts/branch/funcs/lines）。
      // 管理端范围 = src/pages/settings/** + AppShell/UserSelect/StatusView
      //（管理导航与面板共用组件；GraphicalReplayView 属会话回放，不在管理端口径）。
      thresholds: {
        statements: 75,
        branches: 81,
        functions: 70,
        lines: 75,
        'src/pages/settings/**': {
          statements: 90,
          branches: 81,
          functions: 83,
          lines: 90
        },
        'src/components/AppShell.tsx': {
          statements: 90,
          branches: 81,
          functions: 83,
          lines: 90
        },
        'src/components/UserSelect.tsx': {
          statements: 90,
          branches: 81,
          functions: 83,
          lines: 90
        },
        'src/components/StatusView.tsx': {
          statements: 90,
          branches: 81,
          functions: 83,
          lines: 90
        }
      }
    }
  }
});
