import { useI18n } from '../i18n';
import { Select } from 'antd';
import { fetchAllDirectoryUsers, type DirectoryUser } from '../api/directory';
import { useAuth } from '../auth/AuthContext';
import { useApiData } from '../pages/pageUtils';

type UserSelectProps = {
  id?: string;
  value?: string | string[];
  onChange?: (value: string | string[]) => void;
  disabled?: boolean;
  placeholder?: string;
  mode?: 'multiple';
  maxCount?: number;
};

function userLabel(user: DirectoryUser): string {
  const username = user.username;
  return user.display_name ? `${username}（${user.display_name}）` : username;
}

export function UserSelect({
  id,
  value,
  onChange,
  disabled,
  placeholder,
  mode,
  maxCount
}: UserSelectProps) {
  const { t } = useI18n();
  const { api } = useAuth();
  const users = useApiData(() => fetchAllDirectoryUsers(api), []);
  const options = (users.data?.items ?? []).map((item) => ({
    value: String(item.id),
    label: userLabel(item),
    username: item.username
  }));

  return (
    <Select
      id={id}
      mode={mode}
      value={value}
      onChange={onChange}
      disabled={disabled}
      placeholder={placeholder ?? t('common.form.user')}
      loading={users.loading}
      options={options}
      maxCount={maxCount}
      showSearch
      optionFilterProp="label"
      filterOption={(input, option) =>
        String(option?.username ?? option?.label ?? '').toLowerCase().includes(input.trim().toLowerCase())
      }
      style={{ width: '100%' }}
    />
  );
}
