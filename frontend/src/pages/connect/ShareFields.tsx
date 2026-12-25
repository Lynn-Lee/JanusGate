import { Button, Form, Input, Segmented, Tooltip } from 'antd';
import { CopyOutlined } from '@ant-design/icons';
import { useState } from 'react';
import { useI18n } from '../../i18n';
import { durations, shareLink } from './share';
import type { SessionShare } from '../types';

export function ShareOptions({ duration, onDuration, permission, onPermission, interactive }: {
  duration: number; onDuration: (value: number) => void;
  permission: 'readonly' | 'interactive'; onPermission: (value: 'readonly' | 'interactive') => void;
  interactive: boolean;
}) {
  const { t } = useI18n();
  return (
    <>
      <Form.Item label={t('connect.share.duration')}>
        <Segmented value={duration} onChange={(value) => onDuration(Number(value))}
          options={durations.map((value) => ({ value, label: t('connect.share.minutes', { count: value / 60 }) }))} />
      </Form.Item>
      <Form.Item label={t('connect.share.permission')}>
        <Segmented value={permission} onChange={(value) => onPermission(value as 'readonly' | 'interactive')}
          options={[
            { value: 'readonly', label: t('connect.share.permReadonly') },
            {
              value: 'interactive',
              disabled: !interactive,
              label: interactive ? t('connect.share.permInteractive') : (
                <Tooltip title={t('connect.share.interactiveUnavailable')}>{t('connect.share.permInteractive')}</Tooltip>
              )
            }
          ]} />
      </Form.Item>
    </>
  );
}

export function ShareLink({ share }: { share: SessionShare }) {
  const { t } = useI18n();
  const [copied, setCopied] = useState<boolean>();
  const link = shareLink(share);
  return (
    <div className="jg-stack-md">
      <Input readOnly value={link} className="jg-share-link" data-testid="share-link" aria-label={t('connect.share.link')} />
      <Button icon={<CopyOutlined />} data-testid="copy-share-link"
        onClick={() => void Promise.resolve(navigator.clipboard?.writeText(link)).then(
          () => setCopied(!!navigator.clipboard), () => setCopied(false))}>
        {t('connect.share.copyLink')}
      </Button>
      <span role="status">{copied === undefined ? '' : t(copied ? 'connect.share.copied' : 'connect.share.copyFailed')}</span>
    </div>
  );
}
