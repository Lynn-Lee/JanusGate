import { CheckOutlined, CopyOutlined } from '@ant-design/icons';
import { App, Button } from 'antd';
import { useEffect, useState } from 'react';
import { useI18n } from '../i18n';

export function CopyId({ id }: { id: string | number }) {
  const { t } = useI18n();
  const { message } = App.useApp();
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(String(id));
      setCopied(true);
      void message.success(t('common.actions.copySuccess'));
    } catch {
      void message.error(t('common.actions.copyFailed'));
    }
  };
  return <Button className="jg-copy" size="small" type="text" aria-label={t('common.actions.copyId', { id })}
    icon={copied ? <CheckOutlined /> : <CopyOutlined />} onClick={copy} />;
}
