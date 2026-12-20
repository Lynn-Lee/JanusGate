import { act, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// E-3a：用受控 Promise 替换页面模块，确定性验证 React.lazy + Suspense 的
// 可访问 fallback、按路由独立加载（未访问路由不触发模块加载）与解析后渲染。
const mocks = vi.hoisted(() => {
  const make = () => {
    let resolve!: (module: Record<string, unknown>) => void;
    const promise = new Promise<Record<string, unknown>>((r) => {
      resolve = r;
    });
    return { promise, resolve: (module: Record<string, unknown>) => resolve(module), calls: 0 };
  };
  return { assets: make(), settings: make(), make };
});

vi.mock('./pages/AssetsPage', () => {
  mocks.assets.calls += 1;
  return mocks.assets.promise;
});
vi.mock('./pages/SettingsPage', () => {
  mocks.settings.calls += 1;
  return mocks.settings.promise;
});

const ALL_MENUS = ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings'];

function installFetch(authenticated = true) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        if (!authenticated) {
          return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
        }
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json({
          id: 1,
          username: 'admin',
          display_name: '管理员',
          is_superuser: true,
          totp_enabled: false,
          menu_permissions: ALL_MENUS
        });
      }
      if (url.endsWith('/api/v1/auth/oidc/login-options') || url.endsWith('/api/v1/auth/oauth2/login-options')) {
        return Response.json({ enabled: false, display_name: '' });
      }
      return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
    })
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  // 每用例重置模块注册表并换新鲜受控 Promise：mock 工厂只在该注册表内首次
  // 导入时执行，calls 才真实反映「本用例触发了该模块加载」。否则共享注册表下
  // 工厂早已执行过，calls===0 断言在 shuffle 顺序（/assets 先跑）下变空真。
  vi.resetModules();
  mocks.assets = mocks.make();
  mocks.settings = mocks.make();
});

describe('路由级懒加载（E-3a）', () => {
  it('/settings 懒加载：可访问 fallback，解析后渲染设置页，且不加载未访问的资产模块', async () => {
    installFetch();
    history.pushState(null, '', '/settings');
    const { default: App } = await import('./App');
    render(<App />);

    const fallback = await screen.findByRole('status');
    expect(fallback).toHaveTextContent('页面加载中…');
    expect(screen.queryByRole('heading', { name: '系统设置' })).not.toBeInTheDocument();
    expect(mocks.assets.calls).toBe(0);

    await act(async () => {
      mocks.settings.resolve({ SettingsPage: () => <h2>系统设置</h2> });
    });
    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    // 导航壳保持渲染，懒加载不整页替换。
    expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument();
  });

  it('/assets 懒加载：fallback 解析后渲染资产页', async () => {
    installFetch();
    history.pushState(null, '', '/assets');
    const { default: App } = await import('./App');
    render(<App />);

    expect(await screen.findByRole('status')).toHaveTextContent('页面加载中…');
    await act(async () => {
      mocks.assets.resolve({ AssetsPage: () => <h2>资产列表</h2> });
    });
    expect(await screen.findByRole('heading', { name: '资产列表' })).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });

  it('登录页保留入口同步加载，不出现路由懒加载 fallback', async () => {
    installFetch(false);
    history.pushState(null, '', '/login');
    const { default: App } = await import('./App');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '登录 JanusGate' })).toBeInTheDocument();
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
