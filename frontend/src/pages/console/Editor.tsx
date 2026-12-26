import { DetailDrawer } from '../../ui/Overlay';
import { Button, Form } from 'antd';
import { useState, type ReactNode } from 'react';
import type { ApiError } from '../../api/client';
import { useI18n } from '../../i18n';
import { errorText } from '../../i18n/errors';
import { useMedia } from '../../theme/Preferences';
import { LAYOUT_WIDTHS } from '../../theme/tokens';
import { DataState } from '../../ui';
import { useApiMessage } from '../pageUtils';

export function Editor<T extends object>({ title, width = LAYOUT_WIDTHS.drawer, initial, onClose, onSave, children, onValuesChange }: {
  onValuesChange?: (changed: Partial<T>, form: import('antd').FormInstance<T>) => void;
  title: string; width?: number; initial?: Partial<T>; onClose: () => void;
  onSave?: (values: T) => Promise<void | boolean>; children: ReactNode
}) {
  const { t, locale } = useI18n();
  const mobile = useMedia('(max-width: 767px)');
  const [error, setError] = useState<ApiError>();
  const [busy, setBusy] = useState(false);
  const [form] = Form.useForm<T>();
  const message = useApiMessage();
  return <DetailDrawer title={title} destroyOnHidden width={mobile ? '100%' : width}
    onClose={onClose} closable={!busy} keyboard={!busy} maskClosable={!busy}
    footer={<div className="jg-w2-footer">
      <Button disabled={busy} onClick={onClose}>{t(onSave ? 'common.actions.cancel' : 'common.actions.dismiss')}</Button>
      {onSave && <Button type="primary" loading={busy} onClick={form.submit}>{t('common.actions.save')}</Button>}
    </div>}>
    <Form form={form} layout="vertical" scrollToFirstError onValuesChange={changed => onValuesChange?.(changed, form)} initialValues={initial} disabled={busy || !onSave}
      onFinish={async values => {
        if (!onSave || busy) return;
        setBusy(true);
        setError(undefined);
        try {
          if (await onSave(values) === false) return;
          message.success(t('console.assets.saved'));
          onClose();
        } catch (e) { setError(e as ApiError); }
        finally { setBusy(false); }
      }}>
      {error && <DataState variant="error" message={errorText(error, locale)} requestId={error.requestId} />}
      {children}
    </Form>
  </DetailDrawer>;
}
