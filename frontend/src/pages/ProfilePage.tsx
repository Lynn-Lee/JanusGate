import { PageHeader } from '../ui';
import { useI18n } from '../i18n';
import { GovernancePreferenceCard } from './settings/GovernancePanels';
import { SecurityKeyCard } from './settings/SecurityKeyCard';

export default function ProfilePage() {
  const { t } = useI18n();
  return (
    <section className="jg-page jg-form-page">
      <PageHeader title={t('nav.menu.profile')} />
      <GovernancePreferenceCard />
      <SecurityKeyCard />
    </section>
  );
}
