import { useEffect, useRef, useState } from 'react';
import { LockOutlined } from '@ant-design/icons';
import { Alert, Form, Input, Segmented, Select, type FormInstance } from 'antd';
import { useI18n } from '../../i18n';
import { LocalFileButton } from '../../ui/LocalFileButton';
import type { Account } from '../types';

export type AccountValues = Partial<Account> & { password?: string; private_key?: string; passphrase?: string };
const keyFormat = /^-----BEGIN ((?:[A-Z0-9 ]+ )?PRIVATE KEY)-----\n[\s\S]+\n-----END \1-----$/;
const normalize = (text: string) => text.replace(/\r\n?/g, '\n');

export function CredentialFields({ form, account, replace, onReplace, source, onSource, supportsInline, external }: {
  form: FormInstance<AccountValues>;
  account: Account | null;
  replace: boolean;
  onReplace: (value: boolean) => void;
  source: string;
  onSource: (value: string) => void;
  supportsInline: boolean;
  external: boolean;
}) {
  const { t } = useI18n();
  const protocol = Form.useWatch('protocol', form);
  const type = Form.useWatch('credential_type', form);
  const key = Form.useWatch('private_key', form) ?? '';
  const phrase = Form.useWatch('passphrase', form);
  const changed = !!account && type && type !== (account.credential_type ?? 'password');
  const [loaded, setLoaded] = useState(false);
  const hint = 'jg-secret-writeonly-hint';
  const sensitive = { autoComplete: 'new-password', spellCheck: false, 'aria-describedby': hint };
  const upload = t('console.accounts.privateKeyUpload');
  const reader = useRef<FileReader | undefined>(undefined);
  useEffect(() => () => reader.current?.abort(), [type, replace, source]);
  const load = (file: File) => {
    reader.current?.abort();
    setLoaded(false);
    const fail = (message: string) => form.setFields([{ name: 'private_key', value: '', errors: [message] }]);
    if (file.size > 65536) return fail(t('console.accounts.privateKeyTooLarge'));
    const next = new FileReader();
    reader.current = next;
    next.onerror = () => fail(t('console.accounts.privateKeyInvalid'));
    next.onload = () => {
      const value = normalize(String(next.result));
      if (value.length > 16384 || !keyFormat.test(value.trim())) return fail(t('console.accounts.privateKeyInvalid'));
      form.setFieldValue('private_key', value);
      setLoaded(true);
    };
    next.onloadend = () => { if (reader.current === next) reader.current = undefined; };
    next.readAsText(file);
  };
  return <>
    <Form.Item label={t('common.table.method')} name="credential_type">
      <Select onChange={() => { onReplace(true); setLoaded(false); }} options={[
        { value: 'password', label: t('console.audit.passwordMethod') },
        { value: 'private_key', label: t('console.accounts.key'), disabled: protocol !== 'ssh' }
      ]} />
    </Form.Item>
    {account && <>
      <div className="jg-managed-secret">
        <LockOutlined /> {t('console.accounts.secretManaged')}{' '}
        <code className="jg-mono">secret_••••{account.secret_id.length > 4 && account.secret_id.slice(-4)}</code>
      </div>
      <Form.Item label={t('console.accounts.secretAction')}>
        <Segmented block value={replace ? 'replace' : 'keep'} onChange={v => {
          if (v === 'keep') form.setFieldValue('credential_type', account.credential_type ?? 'password');
          onReplace(v === 'replace');
          setLoaded(false);
        }} options={[
          { value: 'keep', label: t('console.accounts.secretKeep') },
          { value: 'replace', label: t('console.accounts.secretReplace') }
        ]} />
      </Form.Item>
      {changed && <Alert showIcon type="info" message={t('console.accounts.typeChangedHint')} />}
    </>}
    {replace && <>
      <Alert id={hint} type="info" showIcon message={t('console.accounts.writeOnlyNotice')} />
      <Form.Item className="jg-credential-source" label={t('console.accounts.secretSource')}>
        <Segmented block value={source} onChange={v => { onSource(v); setLoaded(false); }} options={[
          { value: 'inline', label: t(external ? 'console.accounts.sourceExternal' : 'console.accounts.sourceInline'),
            disabled: !supportsInline },
          { value: 'vault_ref', label: t('console.accounts.sourceVaultRef') }
        ]} />
      </Form.Item>
      {source === 'vault_ref' ? (
        <Form.Item key="reference" label={t('console.accounts.secret')} name="secret_id" preserve={false}
          rules={[{ required: true, whitespace: true, pattern: /^[a-zA-Z0-9._:/-]+$/, message: t('console.accounts.secretRefInvalid') }]}>
          <Input.Password autoComplete="off" maxLength={120} placeholder={t('console.accounts.secretRefPlaceholder')} />
        </Form.Item>
      ) : type === 'private_key' ? <>
        <Form.Item label={t('console.accounts.privateKeyLabel')} name="private_key" preserve={false} normalize={normalize}
          rules={[{ required: true, message: t('console.accounts.privateKeyRequired') },
            { max: 16384, transform: (v: string) => v?.trim(), pattern: keyFormat, message: t('console.accounts.privateKeyInvalid') }]}>
          <Input.TextArea rows={6} className="jg-mono" autoComplete="off" maxLength={16384} spellCheck={false}
            autoCorrect="off" autoCapitalize="off" placeholder={t('console.accounts.privateKeyPlaceholder')}
            onChange={() => { reader.current?.abort(); setLoaded(false); }} aria-describedby={hint} />
        </Form.Item>
        <LocalFileButton label={upload} onFile={load} />
        <div role="status" aria-live="polite">
          {loaded && t('console.accounts.keyLoaded')}{' '}
          {keyFormat.test(key.trim()) && t('console.accounts.privateKeyDetected', { lines: key.trim().split('\n').length })}
        </div>
        <Form.Item label={t('console.accounts.passphraseLabel')} name="passphrase" preserve={false}>
          <Input.Password {...sensitive} maxLength={512} placeholder={t('console.accounts.passphrasePlaceholder')} />
        </Form.Item>
        {/ENCRYPTED/.test(key) && !phrase && <Alert type="warning" message={t('console.accounts.passphraseHint')} />}
      </> : (
        <Form.Item key="password" label={t('console.accounts.passwordLabel')} name="password" preserve={false}
          rules={[{ required: true, whitespace: true, message: t('console.accounts.passwordRequired') }]}>
          <Input.Password {...sensitive} maxLength={1024} placeholder={t('console.accounts.passwordPlaceholder')} />
        </Form.Item>
      )}
    </>}
  </>;
}
