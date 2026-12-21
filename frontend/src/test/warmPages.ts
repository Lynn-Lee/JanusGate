import { afterAll, beforeAll } from 'vitest';
import { configure } from '@testing-library/react';

// 整页 App 测试的路由页是 React.lazy 动态导入。vitest 的模块 runner 首次
// 导入一个页面模块时要做转换/求值（共享转换服务在多 worker + coverage 插桩下
// 排队可达数秒），若发生在用例渲染期间，findBy 的异步窗口会先于页面到达而超时
// （CI 偶发「Shell 已渲染、页面停在加载 fallback」的根因）。在 beforeAll 显式
// 预热用例实际访问的页面模块，把首载延迟移出用例断言窗口；App.lazy.test.tsx
// 用受控 mock 验证懒加载机制本身，不得预热。
export async function warmPageModules(): Promise<void> {
  await Promise.all([
    import('../pages/AssetsPage'),
    import('../pages/workspace/WorkspaceHomePage'),
    import('../pages/console/ConsoleOverviewPage'),
    import('../pages/AccountsPage'),
    import('../pages/SessionsPage'),
    import('../pages/sessions/SessionDetailPage'),
    import('../pages/audits/AuditReportsPage'),
    import('../pages/replay/ReplayPage'),
    import('../pages/WorkflowPage'),
    import('../pages/TenancyPage'),
    import('../pages/SshCaPage'),
    import('../pages/AuditsPage'),
    import('../pages/JobsPage'),
    import('../pages/SettingsPage')
  ]);
}

// 整页 App 的首屏链路（cookie 刷新 → /auth/me → 路由懒加载 → 页面数据）在
// CI 共享核 + coverage 插桩下实测可超过 findBy/waitFor 默认 1s。仅对整页测试
// 文件放宽异步窗口到 4s（真实挂起仍会在窗口尽头失败，且受用例外层超时约束），
// afterAll 还原默认，避免影响同 worker 后续的非整页测试文件。
export function fullPageAsyncTimeout(): void {
  beforeAll(() => {
    configure({ asyncUtilTimeout: 4000 });
  });
  afterAll(() => {
    configure({ asyncUtilTimeout: 1000 });
  });
}
