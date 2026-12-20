import { useI18n } from '../../i18n';

export type Protocol = {
  id: string; name: string; credential_types: string[]; channel_wired: boolean; default_port: number;
};

const types = ['host', 'database', 'device', 'web', 'cloud', 'directory_service', 'gpt', 'custom'] as const;

export function useAssetTypes() {
  const { t } = useI18n();
  return types.map(value => ({ value, label: t(`console.assets.${value}`) }));
}
