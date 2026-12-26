import { ColumnHeightOutlined, MoreOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Dropdown, Input, Table, Tooltip } from 'antd';
import { useI18n } from '../i18n';
import { useMedia, usePreferences } from '../theme/Preferences';
import { BREAKPOINTS } from '../theme/tokens';
import { DataState } from './DataState';
import type { TableColumnType, TableColumnsType, TableProps } from 'antd';
import type { ReactNode } from 'react';

export type JanusColumnType<T> = TableColumnType<T> & {
  /** <1280px 隐藏 optional，<1024px 再隐藏 secondary（默认）。整表无 essential 时不裁剪。 */
  priority?: 'essential' | 'secondary' | 'optional';
};

export interface DataTableProps<T extends object>
  extends Omit<TableProps<T>, 'title' | 'loading' | 'columns'> {
  columns?: JanusColumnType<T>[];
  /** <=767px 的卡片内容；缺省按列生成「标题: 值」卡片 */
  batchBar?: ReactNode;
  mobileCardRender?: (record: T, index: number) => ReactNode;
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

function fallbackCard<T extends object>(columns: JanusColumnType<T>[], record: T, index: number) {
  return columns.map((column, i) => {
    const path = column.dataIndex as string | number | (string | number)[] | undefined;
    const value = path === undefined ? undefined : ([] as (string | number)[]).concat(path)
      .reduce<unknown>((item, key) => (item as Record<string, unknown> | undefined)?.[key], record);
    const content = column.render ? column.render(value, record, index) : value;
    return <div className="jg-mobile-card-field" key={column.key ?? i}>
      {typeof column.title !== 'function' && <span>{column.title}</span>}
      <div>{content as ReactNode}</div>
    </div>;
  });
}

export function DataTable<T extends object>({
  columns, mobileCardRender, batchBar,
  loading, error, errorRequestId, onRefresh, onRetry, search, filters, toolbarExtra, empty,
  showDensityToggle = true, pagination, scroll, locale, ...props
}: DataTableProps<T>) {
  const { t } = useI18n();
  const refresh = onRefresh ?? onRetry;
  const noRows = !props.dataSource?.length;
  const mobile = useMedia(`(max-width: ${BREAKPOINTS.mobile}px)`);
  const tablet = useMedia(`(max-width: ${BREAKPOINTS.tablet}px)`);
  const narrow = useMedia(`(max-width: ${BREAKPOINTS.desktop}px)`);
  const shown = columns?.filter(column => !column.hidden);
  const prioritized = shown?.some(column => column.priority === 'essential');
  const visible = !prioritized || !narrow ? shown : shown?.filter(({ priority = 'secondary' }) =>
    priority === 'essential' || (priority === 'secondary' && !tablet));
  // 卡片模式仍复用 Table（单列、无表头），分页/选择/展开/空态行为与桌面一致
  const cards: TableColumnsType<T> | undefined = mobile && shown ? [{
    key: 'card',
    render: (_, record, index) => <div className="jg-mobile-card" data-testid="datatable-mobile-card">
      {mobileCardRender ? mobileCardRender(record, index) : fallbackCard(shown, record, index)}
    </div>
  }] : undefined;
  return (
    <div className="jg-table" data-selected={!!props.rowSelection?.selectedRowKeys?.length}>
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
        : <Table<T> {...props} loading={loading}
            columns={cards ?? visible}
            {...(cards ? {
              className: [props.className, 'jg-card-list'].filter(Boolean).join(' '), showHeader: false,
              tableLayout: 'fixed' as const, sticky: false, scroll: undefined, 'data-testid': 'mobile-card-list'
            } : { sticky: props.sticky ?? { offsetHeader: 56 }, scroll: { x: 'max-content', ...scroll } })}
            locale={{ emptyText: <DataState variant="empty" title={t('common.state.empty')} {...empty} />, ...locale }}
            pagination={pagination === false ? false : {
              defaultPageSize: 20, pageSizeOptions: [20, 50, 100], showSizeChanger: true, simple: mobile,
              showTotal: total => t('common.pagination.total', { total }), ...pagination
            }} />}
      {!error && !!props.rowSelection?.selectedRowKeys?.length && batchBar}
    </div>
  );
}
