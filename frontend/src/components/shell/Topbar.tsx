import { NotificationBell } from './NotificationBell';
import { MenuOutlined, SearchOutlined } from '@ant-design/icons';
import { Breadcrumb, Button } from 'antd';
import type { UserMe } from '../../auth/AuthContext';
import { useI18n, type TranslationKey } from '../../i18n';
import { BrandLogo } from '../../ui/BrandLogo';
import { OrganizationSwitcher } from '../OrganizationSwitcher';
import { PreferenceControls } from './PreferenceControls';
import { UserMenu } from './UserMenu';
import type { SpaceName } from './navConfig';

export function Topbar({ user, space, current, onOpen, onCommand }: {
  user: UserMe; space: SpaceName; current?: TranslationKey; onOpen?: () => void; onCommand: () => void;
}) {
  const { t } = useI18n();
  return (
    <header className="jg-topbar">
      {onOpen ? <div className="jg-row">
        <Button type="text" aria-label={t('nav.shell.open')} icon={<MenuOutlined />} onClick={onOpen} />
        <BrandLogo variant="mark" size={24} />
      </div> : <Breadcrumb aria-label={t('nav.shell.breadcrumb')} items={[
        { title: t(`nav.space.${space}`) }, ...(current ? [{ title: t(current) }] : [])
      ]} />}
      <div className="jg-top-controls">
        <Button className="jg-command-trigger" data-testid="topbar-command-trigger" icon={<SearchOutlined />}
          aria-label={t('nav.commandPalette.trigger')} onClick={onCommand}>
          {!onOpen && <kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K'}</kbd>}
        </Button>
        {!onOpen && <OrganizationSwitcher />}
        <NotificationBell key={user.tenant_id + ':' + user.id} />
        <PreferenceControls />
        <UserMenu user={user} />
      </div>
    </header>
  );
}
