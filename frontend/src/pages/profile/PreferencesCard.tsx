import { useAccess } from '../queries';
import { saveDismissed } from '../console/useOnboardingStatus';
import { Button, Card, Form, Select } from 'antd';
import { useEffect, useRef } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { usePreferences } from '../../theme/Preferences';
import { DataState } from '../../ui';
import { useApiData, useApiMessage } from '../pageUtils';

type SettingList = { items: { key: string; value: string | number | boolean }[] };

export function PreferencesCard() {
  const { t, locale, setLocale } = useI18n();
  const { theme, setTheme, density, setDensity, timezone, setTimezone } = usePreferences();
  const { api, user } = useAuth();
  const messages = useApiMessage();
  const { can } = useAccess();
  const path = '/api/v1/governance/preferences';
  const preferences = useApiData(() => api.get<SettingList>(path), []);
  const changed = useRef(new Set<string>());
  const pending = useRef(Promise.resolve());
  useEffect(() => {
    for (const { key, value } of preferences.data?.items ?? []) {
      if (changed.current.has(key)) continue;
      if (key === 'theme' && (value === 'light' || value === 'dark' || value === 'system')) setTheme(value);
      if (key === 'density' && (value === 'default' || value === 'compact')) setDensity(value);
      if (key === 'locale' && (value === 'zh-CN' || value === 'en-US')) setLocale(value);
      if (key === 'timezone' && typeof value === 'string') setTimezone(value);
    }
  }, [preferences.data, setTheme, setDensity, setLocale, setTimezone]);
  const save = (key: string, value: string) => {
    changed.current.add(key);
    pending.current = pending.current.then(async () => {
      try { await api.put(path, { items: [{ key, value }] }); }
      catch (error) { messages.error(error); }
    });
  };
  const zones = ['UTC', 'Asia/Shanghai', 'Asia/Singapore', 'Asia/Tokyo', 'Asia/Hong_Kong', 'Europe/London',
    'Europe/Paris', 'America/New_York', 'America/Los_Angeles', 'Australia/Sydney'];
  const zone = timezone ?? user?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  return (
    <Card title={t('nav.preferences.title')}>
      {preferences.error && <DataState variant="error" message={preferences.error} requestId={preferences.requestId} onRetry={preferences.reload} />}
      <Form layout="vertical">
        <Form.Item label={t('nav.preferences.language')}>
          <Select aria-label={t('nav.preferences.language')} value={locale} onChange={value => { setLocale(value); save('locale', value); }}
            options={[{ value: 'zh-CN', label: '中文' }, { value: 'en-US', label: 'English' }]} />
        </Form.Item>
        <Form.Item label={t('nav.preferences.theme')}>
          <Select aria-label={t('nav.preferences.theme')} value={theme} onChange={value => { setTheme(value); save('theme', value); }}
            options={(['light', 'dark', 'system'] as const).map(value => ({ value, label: t(`nav.preferences.theme${({ light: 'Light', dark: 'Dark', system: 'System' } as const)[value]}`) }))} />
        </Form.Item>
        <Form.Item label={t('nav.preferences.density')}>
          <Select aria-label={t('nav.preferences.density')} value={density} onChange={value => { setDensity(value); save('density', value); }}
            options={(['default', 'compact'] as const).map(value => ({ value, label: t(`nav.preferences.${value}`) }))} />
        </Form.Item>
        <Form.Item label={t('workspace.profile.timezone')}>
          <Select showSearch aria-label={t('workspace.profile.timezone')} value={zone}
            options={[...new Set([zone, ...zones])].map(value => ({ value, label: value }))}
            onChange={value => { setTimezone(value); save('timezone', value); }} />
        </Form.Item>
        {user && (can('assets:write') || can('accounts:write')) && <Button onClick={() =>
          void saveDismissed(api, user, false).then(() => messages.success(t('console.onboarding.resetDone')), messages.error)}>
          {t('console.onboarding.resetInProfile')}
        </Button>}
      </Form>
    </Card>
  );
}
