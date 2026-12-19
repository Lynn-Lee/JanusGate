import {
  ApartmentOutlined,
  AuditOutlined,
  CodeOutlined,
  ClusterOutlined,
  DesktopOutlined,
  KeyOutlined,
  LockOutlined,
  SafetyCertificateOutlined,
  SettingOutlined
} from '@ant-design/icons';
import { Layout, Menu, Space, Spin, Typography, Button } from 'antd';
import type { MenuProps } from 'antd';
import { cloneElement, isValidElement, type ReactElement, type ReactNode } from 'react';
import { Link, Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { OrganizationSwitcher } from './OrganizationSwitcher';

const { Header, Sider, Content } = Layout;

// E-3b：菜单图标为装饰性（链接已有可读文字），对读屏隐藏避免重复播报。
const navItems: Required<MenuProps>['items'] = [
  { key: '/assets', icon: <ClusterOutlined aria-hidden />, label: <Link to="/assets">资产</Link> },
  { key: '/accounts', icon: <KeyOutlined aria-hidden />, label: <Link to="/accounts">账号托管</Link> },
  { key: '/sessions', icon: <DesktopOutlined aria-hidden />, label: <Link to="/sessions">会话</Link> },
  { key: '/workflow', icon: <SafetyCertificateOutlined aria-hidden />, label: <Link to="/workflow">Workflow/JIT</Link> },
  { key: '/tenancy', icon: <ApartmentOutlined aria-hidden />, label: <Link to="/tenancy">多租户</Link> },
  { key: '/ssh-ca', icon: <LockOutlined aria-hidden />, label: <Link to="/ssh-ca">SSH CA</Link> },
  { key: '/audits', icon: <AuditOutlined aria-hidden />, label: <Link to="/audits">审计日志</Link> },
  { key: '/jobs', icon: <CodeOutlined aria-hidden />, label: <Link to="/jobs">作业中心</Link> },
  { key: '/settings', icon: <SettingOutlined aria-hidden />, label: <Link to="/settings">系统设置</Link> }
];

// C-7（基线 Q-05）：菜单键 → 路由映射，与后端 RBAC menu_permissions 对齐。
// dashboard 无独立路由，只作默认重定向参考；导航隐藏不是 API 安全边界，
// 后端接口仍按权限强制校验。
const MENU_ROUTES: Record<string, string[]> = {
  assets: ['/assets'],
  accounts: ['/accounts'],
  sessions: ['/sessions'],
  workflows: ['/workflow', '/jobs'],
  tenancy: ['/tenancy'],
  audits: ['/audits'],
  settings: ['/settings', '/ssh-ca'],
  rbac: ['/settings']
};

export function AppShell() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const menus = user?.menu_permissions ?? [];
  const allowedItems = navItems.filter((item) =>
    menus.some((menu) => (MENU_ROUTES[menu] ?? []).includes(String(item?.key)))
  );
  const selected = allowedItems.find((item) => pathname.startsWith(String(item?.key)))?.key ?? allowedItems[0]?.key;
  // E-3b：当前路由对应的菜单链接标记 aria-current="page"。
  const menuItems: MenuProps['items'] = allowedItems.map((item) => {
    if (!item || item.key !== selected) {
      return item;
    }
    const label = (item as { label?: ReactNode }).label;
    return isValidElement(label)
      ? { ...item, label: cloneElement(label as ReactElement<{ 'aria-current'?: 'page' }>, { 'aria-current': 'page' }) }
      : item;
  });

  let content: ReactNode;
  if (!user) {
    content = (
      <div aria-live="polite" style={{ display: 'flex', justifyContent: 'center', padding: 96 }}>
        <Spin size="large" />
        <span className="jg-visually-hidden">正在恢复登录状态…</span>
      </div>
    );
  } else if (allowedItems.length === 0) {
    content = (
      <div style={{ padding: 48, textAlign: 'center' }}>
        <Typography.Title level={4}>没有可访问的功能</Typography.Title>
        <Typography.Paragraph type="secondary">
          当前账号没有被授予任何菜单权限，请联系管理员分配角色。
        </Typography.Paragraph>
        <Button
          onClick={() => {
            void logout().finally(() => navigate('/login'));
          }}
        >
          退出登录
        </Button>
      </div>
    );
  } else if (!allowedItems.some((item) => pathname.startsWith(String(item?.key)))) {
    content = <Navigate to={String(allowedItems[0]?.key)} replace />;
  } else {
    // E-5d：以激活组织为 key 重挂载内容，切换组织后触发页面数据刷新。
    content = <Outlet key={user?.active_organization_id ?? 'no-org'} />;
  }

  return (
    <Layout className="jg-shell">
      <a
        className="jg-skip-link"
        href="#jg-main-content"
        onClick={(event) => {
          event.preventDefault();
          const main = document.getElementById('jg-main-content');
          main?.focus();
          if (main && typeof main.scrollIntoView === 'function') {
            main.scrollIntoView();
          }
        }}
      >
        跳到主要内容
      </a>
      <Sider width={236} theme="dark">
        <div className="jg-logo">JanusGate</div>
        <nav aria-label="主导航">
          <Menu theme="dark" mode="inline" selectedKeys={[String(selected)]} items={menuItems} />
        </nav>
      </Sider>
      <Layout>
        <Header className="jg-header">
          <Space direction="vertical" size={0}>
            <Typography.Text strong>JanusGate 控制台</Typography.Text>
            <Typography.Text type="secondary">策略驱动的 PAM / 零信任访问网关</Typography.Text>
          </Space>
          <Space>
            <OrganizationSwitcher />
            <Typography.Text>{user?.display_name || user?.username || '已登录用户'}</Typography.Text>
            <Button
              onClick={() => {
                void logout().finally(() => navigate('/login'));
              }}
            >
              退出
            </Button>
          </Space>
        </Header>
        <Content id="jg-main-content" className="jg-content" tabIndex={-1}>{content}</Content>
      </Layout>
    </Layout>
  );
}