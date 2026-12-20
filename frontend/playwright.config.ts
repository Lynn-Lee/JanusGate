import { defineConfig, devices } from '@playwright/test';

// E-1（基线 Q-03）：确定性 E2E。webServer 先构建再以 `vite preview` 承载生产产物，
// preview 响应头镜像生产 nginx 安全头/CSP（见 vite.config.ts）。API 全部由
// e2e/fixtures.ts 的 page.route 契约夹具拦截，不依赖真实后端/PG/Redis/外网。
// 固定临时端口 8417（AGENTS.md 8000-9000 规则）；单 worker + 禁重试保证确定性。
export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  reporter: [['list']],
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL: 'http://127.0.0.1:8417',
    headless: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure'
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'], locale: 'zh-CN' } }],
  webServer: {
    command: 'npm run build && npm run preview -- --host 127.0.0.1',
    url: 'http://127.0.0.1:8417',
    timeout: 180_000,
    reuseExistingServer: !process.env.CI,
    stdout: 'ignore',
    stderr: 'pipe'
  }
});
