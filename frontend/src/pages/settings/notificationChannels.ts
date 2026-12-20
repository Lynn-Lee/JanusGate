import type { Translate } from '../../i18n';

export function notificationChannels(t: Translate) {
  const options = [
    { value: 'webhook', label: t('console.channels.webhook') },
    { value: 'dingtalk', label: t('console.channels.dingtalk') },
    { value: 'feishu', label: t('console.channels.feishu') },
    { value: 'lark', label: 'Lark' },
    { value: 'wecom', label: t('console.channels.wecom') },
    { value: 'slack', label: 'Slack' },
    { value: 'sms', label: t('console.channels.sms') },
    { value: 'email', label: t('console.channels.email') },
    { value: 'inbox', label: t('console.channels.inbox') }
  ];
  const channelLabel = (type: string) => options.find(item => item.value === type)?.label ?? type;
  return { options, channelLabel };
}
