import { ArrowRightOutlined, CheckCircleFilled, DownOutlined, ReloadOutlined, UpOutlined } from '@ant-design/icons';
import { Button, Checkbox, Progress, Tooltip } from 'antd';
import { useNavigate } from 'react-router-dom';
import { useAuth, type UserMe } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { DataState } from '../../ui';
import { useAccess } from '../queries';
import { canUseOnboarding, guideKeys, useOnboardingStatus } from './useOnboardingStatus';

export function OnboardingChecklistCard({ revision }: { revision?: number }) {
  const { user } = useAuth();
  const { can } = useAccess();
  if (!user || !canUseOnboarding(can)) return null;
  return <Checklist key={guideKeys(user).dismissed} user={user} revision={revision} />;
}

function Checklist({ user, revision }: { user: UserMe; revision?: number }) {
  const { t } = useI18n();
  const { menu, can } = useAccess();
  const navigate = useNavigate();
  const { confirm } = useConfirm();
  const guide = useOnboardingStatus(user, revision);
  const status = guide.data;
  if (guide.dismissed) return null;
  if (guide.error) return <DataState variant="error" message={guide.error} requestId={guide.requestId} onRetry={guide.reload} />;
  if (!status) return <DataState variant="loading" rows={2} />;
  const assets = menu('assets') && can('assets:write');
  const steps = [
    ['asset', status.has_asset ?? guide.result('asset')?.value, '/console/assets?action=create', assets],
    ['account', status.has_account ?? guide.result('account')?.value, '/console/accounts?action=create', menu('accounts') && can('accounts:write')],
    ['grant', status.has_permission_or_acl ?? guide.grant, '/console/grants', assets],
    ['connect', status.has_session ?? guide.result('connect')?.value, '/console/assets?action=diagnose', assets && can('assets:test')]
  ] as const;
  const done = steps.filter(([, value]) => value).length;
  const complete = done === steps.length;
  const next = steps.findIndex(([, value,, allowed]) => !value && allowed);
  const toggle = t(guide.collapsed ? 'console.onboarding.expand' : 'console.onboarding.collapse');
  return <section id="onboarding" data-testid="onboarding-checklist-card" className="jg-guide" data-complete={complete}>
    <div className="jg-guide-head">
      <strong>{t(complete ? 'console.onboarding.allDone' : 'console.onboarding.title')}</strong>
      {!complete && <>
        <span className="jg-guide-progress jg-tabular">{t('console.onboarding.progress', { done, total: steps.length })}</span>
        <Progress size="small" showInfo={false} percent={done * 25} />
        <Button type="text" aria-label={toggle} title={toggle} aria-expanded={!guide.collapsed}
          data-testid="onboarding-toggle-collapse" icon={guide.collapsed ? <DownOutlined /> : <UpOutlined />} onClick={guide.toggle} />
      </>}
      <Button type="text" data-testid="onboarding-dismiss-btn" onClick={() => void confirm({
        title: t('console.onboarding.dismiss'), description: t('console.onboarding.dismissConfirm'), onConfirm: guide.dismiss
      })}>{t('console.onboarding.dismiss')}</Button>
    </div>
    {!complete && !guide.collapsed && <div className="jg-guide-grid">
      {steps.map(([key, value, path, allowed], index) => <div key={key} className="jg-guide-item">
        <Tooltip title={!allowed && t('console.onboarding.denied')}>
          <button className="jg-guide-step" data-testid={'onboarding-step-' + key} data-done={!!value}
            data-next={next === index} disabled={!allowed} onClick={() => navigate(path)}>
            {value ? <CheckCircleFilled /> : <span className="jg-guide-number">{index + 1}</span>}
            <span><strong>{t(`console.onboarding.steps.${key}.title`)}</strong>
              <small>{t(`console.onboarding.steps.${key}.desc`)}</small></span>
            <span className="jg-guide-cta"><span>{t(`console.onboarding.steps.${key}.cta`)}</span> <ArrowRightOutlined /></span>
          </button>
        </Tooltip>
        {key !== 'grant' && value === undefined && <Button size="small" type="link" loading={!!guide.result(key)}
          onClick={() => void guide.retry(key)}
          icon={<ReloadOutlined />}>{t('console.onboarding.unknown')}</Button>}
        {key === 'grant' && status.has_permission_or_acl === undefined && <Checkbox checked={guide.grant} disabled={!allowed}
          onChange={event => guide.manual(event.target.checked)}>{t('console.onboarding.manual')}</Checkbox>}
      </div>)}
    </div>}
  </section>;
}
