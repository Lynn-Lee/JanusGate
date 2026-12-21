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

export function UserSelect(props: UserSelectProps) {
  const { api } = useAuth();
  const users = useApiData(() => fetchAllDirectoryUsers(api), []);
  return <DirectoryUserSelect {...props} users={users.data?.items ?? []} loading={users.loading} />;
}

export function DirectoryUserSelect({
  users,
  loading,
  id,
  value,
  onChange,
  disabled,
  placeholder,
  mode,
  maxCount
}: UserSelectProps & { users: DirectoryUser[]; loading: boolean }) {
  const { t } = useI18n();
  const options = users.map((item) => ({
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
      loading={loading}
      options={options}
      maxCount={maxCount}
      showSearch
      optionFilterProp="label"
      filterOption={(input, option) =>
        String(option?.label ?? option?.username ?? '').toLowerCase().includes(input.trim().toLowerCase())
      }
      className="jg-w2-wide"
    />
  );
}
