import { MenuOutlined } from '@ant-design/icons';
import { Breadcrumb, Button } from 'antd';
import type { UserMe } from '../../auth/AuthContext';
import { useI18n, type TranslationKey } from '../../i18n';
import { BrandLogo } from '../../ui/BrandLogo';
import { DensityToggle } from '../../ui/DataTable';
import { OrganizationSwitcher } from '../OrganizationSwitcher';
import { PreferenceControls } from './PreferenceControls';
import { UserMenu } from './UserMenu';
import type { SpaceName } from './navConfig';

export function Topbar({ user, space, current, onOpen }: {
  user: UserMe; space: SpaceName; current?: TranslationKey; onOpen?: () => void;
}) {
  const { t } = useI18n();
  return (
    <header className="jg-topbar">
      {onOpen ? <div className="jg-row">
        <Button type="text" aria-label={t('nav.shell.open')} icon={<MenuOutlined />} onClick={onOpen} />
        <BrandLogo variant="mark" size={24} />
      </div> : <Breadcrumb aria-label={t('nav.shell.breadcrumb')} items={[
        { title: t(`nav.space.${space}`) }, { title: current && t(current) }
      ]} />}
      <div className="jg-top-controls">
        {!onOpen && <OrganizationSwitcher />}
        <PreferenceControls />
        <DensityToggle />
        <UserMenu user={user} />
      </div>
    </header>
  );
}
