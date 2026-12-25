import { MenuFoldOutlined, MenuUnfoldOutlined, SwapOutlined } from '@ant-design/icons';
import { Button, Menu, Segmented, Tooltip, type MenuProps } from 'antd';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { BrandLogo } from '../../ui/BrandLogo';
import { OrganizationSwitcher } from '../OrganizationSwitcher';
import { switchRoute } from './spaceMemory';
import type { Navigation, SpaceName } from './navConfig';

type Props = {
  nav: Navigation;
  space: SpaceName;
  collapsed: boolean;
  onToggle?: () => void;
  onSelect?: () => void;
};

function SpaceSwitcher({ nav, space, collapsed, onSelect }: Props) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  if (!nav.consoleHome) return null;
  const change = (target: SpaceName) => {
    navigate(switchRoute(nav, target, pathname));
    onSelect?.();
  };
  const label = t(space === 'console' ? 'nav.space.toWorkspace' : 'nav.space.toConsole');
  return (
    <div className="jg-space" data-testid="space-switcher">
      {collapsed ? <Tooltip title={label} placement="right">
        <Button aria-label={label} icon={<SwapOutlined />} onClick={() => change(space === 'console' ? 'workspace' : 'console')} />
      </Tooltip> : <Segmented<SpaceName> aria-label={t('nav.space.switch')} name="jg-space" block value={space} onChange={change}
        options={[{ value: 'workspace', label: t('nav.space.workspace') }, { value: 'console', label: t('nav.space.console') }]} />}
    </div>
  );
}

export function Sidebar(props: Props) {
  const { nav, space, collapsed, onToggle, onSelect } = props;
  const { t } = useI18n();
  const { pathname } = useLocation();
  const items: MenuProps['items'] = [];
  const links = nav[space];
  for (const group of new Set(links.map(item => item[0]))) {
    const children = links.filter(item => item[0] === group).map(([, key, path, Icon]) => ({
      key: path, icon: <Icon aria-hidden />, title: t(`nav.menu.${key}`),
      label: <Link to={path} aria-current={path === pathname ? 'page' : undefined}>{t(`nav.menu.${key}`)}</Link>
    }));
    if (collapsed || group === 'overview') items.push(...children);
    else items.push({ type: 'group', key: group, label: t(`nav.group.${group}`), children });
  }
  const toggle = t(collapsed ? 'nav.shell.expand' : 'nav.shell.collapse');
  return (
    <aside className="jg-sidebar" data-collapsed={collapsed}>
      <div className="jg-logo"><BrandLogo variant={collapsed ? 'mark' : 'lockup'} /></div>
      {!onToggle && <OrganizationSwitcher />}
      <SpaceSwitcher {...props} />
      <nav aria-label={t('nav.shell.primary')}>
        <Menu mode="inline" inlineIndent={16} inlineCollapsed={collapsed} selectedKeys={[pathname]} items={items} onClick={onSelect} />
      </nav>
      {onToggle && <Button type="text" aria-label={toggle} icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
        onClick={onToggle}>{!collapsed && toggle}</Button>}
    </aside>
  );
}
