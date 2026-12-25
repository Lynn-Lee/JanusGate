import { CheckOutlined, DesktopOutlined, MoonOutlined, SunOutlined } from '@ant-design/icons';
import { Button, Dropdown, Tooltip } from 'antd';
import { useI18n } from '../../i18n';
import { usePreferences } from '../../theme/Preferences';

const themeIcons = { light: SunOutlined, dark: MoonOutlined, system: DesktopOutlined };
const themeLabels = {
  light: 'nav.preferences.themeLight', dark: 'nav.preferences.themeDark', system: 'nav.preferences.themeSystem'
} as const;

export function PreferenceControls() {
  const { t, locale, setLocale } = useI18n();
  const { theme, setTheme } = usePreferences();
  const Icon = themeIcons[theme];
  return (
    <>
      <Dropdown trigger={['click']} menu={{ items: (['light', 'dark', 'system'] as const).map(key => {
        const ThemeIcon = themeIcons[key];
        return { key, icon: <ThemeIcon />, label: t(themeLabels[key]),
          extra: theme === key ? <CheckOutlined /> : null, onClick: () => setTheme(key) };
      }) }}>
        <Button type="text" icon={<Icon />} aria-label={t('nav.preferences.theme')} />
      </Dropdown>
      <Tooltip title={t('nav.preferences.language')}>
        <Button type="text" aria-label={t('nav.preferences.language')}
          onClick={() => setLocale(locale === 'zh-CN' ? 'en-US' : 'zh-CN')}>
          {locale === 'zh-CN' ? 'EN' : '中文'}
        </Button>
      </Tooltip>
    </>
  );
}
