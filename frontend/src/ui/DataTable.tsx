import { ColumnHeightOutlined, MoreOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Dropdown, Input, Table, Tooltip } from 'antd';
import { useI18n } from '../i18n';
import { usePreferences } from '../theme/Preferences';
import { DataState } from './DataState';
import type { TableProps } from 'antd';
import type { ReactNode } from 'react';

export interface DataTableProps<T extends object>
  extends Omit<TableProps<T>, 'title' | 'loading'> {
  loading?: boolean;
  error?: string | null;
  errorRequestId?: string;
  onRetry?: () => void;
  onRefresh?: () => void;
  /** 搜索框配置（传入即渲染） */
  search?: {
    value: string;
    onChange: (value: string) => void;
    placeholder?: string;
  };
  /** 额外筛选控件 */
  filters?: ReactNode;
  /** 工具栏右侧自定义操作 */
  toolbarExtra?: ReactNode;
  /** 空态配置 */
  empty?: {
    title: string;
    description?: string;
    action?: ReactNode;
  };
  /** 是否展示密度切换器，默认 true */
  showDensityToggle?: boolean;
}

export function DensityToggle() {
  const { t } = useI18n();
  const { density, setDensity } = usePreferences();
  const next = density === 'compact' ? 'default' : 'compact';
  const label = t('nav.preferences.density') + ' · ' + t(`nav.preferences.${next}`);
  return <Tooltip title={label}><Button icon={<ColumnHeightOutlined />} aria-label={label}
    aria-pressed={density === 'compact'} onClick={() => setDensity(next)} /></Tooltip>;
}

export function RowActions({ actions, visible = 2 }: { actions: {
  label: string; onClick: () => void; danger?: boolean; disabled?: boolean; loading?: boolean; disabledReason?: string
}[]; visible?: 1 | 2 }) {
  const { t } = useI18n();
  return (
    <div className="jg-row">
      {actions.slice(0, visible).map(({ label, disabledReason, ...props }) => {
        const button = <Button key={label} size="small" type="link" {...props}>{label}</Button>;
        return props.disabled && disabledReason
          ? <Tooltip key={label} title={disabledReason}><span tabIndex={0}>{button}</span></Tooltip> : button;
      })}
      {actions.length > visible && <Dropdown trigger={['click']} menu={{
        items: actions.slice(visible).map(({ label, onClick, danger, disabled, loading }) =>
          ({ key: label, label, onClick, danger, disabled: disabled || loading }))
      }}><Button size="small" type="text" aria-label={t('common.actions.more')} icon={<MoreOutlined />} /></Dropdown>}
    </div>
  );
}

export function DataTable<T extends object>({
  loading, error, errorRequestId, onRefresh, onRetry, search, filters, toolbarExtra, empty,
  showDensityToggle = true, pagination, scroll, locale, ...props
}: DataTableProps<T>) {
  const { t } = useI18n();
  const refresh = onRefresh ?? onRetry;
  const noRows = !props.dataSource?.length;
  return (
    <div className="jg-table">
      {(search || filters || refresh || showDensityToggle || toolbarExtra) && (
        <div className="jg-table-tools jg-row">
          {search && <Input.Search allowClear aria-label={search.placeholder ?? t('common.actions.search')}
            placeholder={search.placeholder ?? t('common.actions.search')} value={search.value}
            onChange={e => search.onChange(e.target.value)} onSearch={search.onChange} />}
          {filters}
          <div className="jg-row">
            {refresh && <Button icon={<ReloadOutlined />} aria-label={t('common.actions.refresh')} onClick={refresh} disabled={loading} />}
            {showDensityToggle && <DensityToggle />}
            {toolbarExtra}
          </div>
        </div>
      )}
      {error ? <DataState variant="error" message={error} requestId={errorRequestId} onRetry={onRetry ?? onRefresh} />
        : loading && noRows ? <DataState variant="loading" layout="table" />
        : <Table<T> sticky={{ offsetHeader: 56 }} {...props} loading={loading} scroll={{ x: 'max-content', ...scroll }}
            locale={{ emptyText: <DataState variant="empty" title={t('common.state.empty')} {...empty} />, ...locale }}
            pagination={pagination === false ? false : {
              defaultPageSize: 20, pageSizeOptions: [20, 50, 100], showSizeChanger: true,
              showTotal: total => t('common.pagination.total', { total }), ...pagination
            }} />}
    </div>
  );
}
