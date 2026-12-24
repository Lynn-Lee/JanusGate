import { Pagination, Select, type SelectProps } from 'antd';
import { useEffect, useState } from 'react';
import { useResource } from '../queries';
import type { Asset, ListResponse } from '../types';
import { assetPage, assetPath, useAssetsById } from './assetQueries';

const size = 25;
type Props<T> = SelectProps<T> & {
  directory?: boolean;
  excludeNode?: string;
  stringIds?: boolean;
  activeOnly?: boolean;
  caId?: number;
};

export function AssetSelect<T extends number | string | number[] | string[] = number>({
  directory = false, excludeNode, stringIds, activeOnly, caId, ...props
}: Props<T>) {
  const [search, setSearch] = useState('');
  const [q, setQuery] = useState('');
  const [page, setPage] = useState(1);
  useEffect(() => {
    const timer = setTimeout(() => { setQuery(search.trim()); setPage(1); }, 250);
    return () => clearTimeout(timer);
  }, [search]);
  const params = new URLSearchParams({ q, offset: String((page - 1) * size), limit: String(size) });
  if (activeOnly) params.set('active', 'true');
  if (excludeNode) params.set('exclude_node', excludeNode);
  if (caId) params.set('trusted_ssh_ca_id', String(caId));
  const result = useResource<ListResponse<Asset> | Asset[]>(!props.disabled && assetPath(directory) + params);
  const data = assetPage(result.data ?? []);
  const ids: (string | number)[] = Array.isArray(props.value) ? props.value : props.value ? [props.value] : [];
  const selected = useAssetsById(ids.filter(id => !data.items.some(a => a.id === Number(id))), directory);
  const label = (a: Asset) => a.address ? a.name + ' · ' + a.address + (a.port ? ':' + a.port : '') : a.name;
  const loading = result.loading || search.trim() !== q;
  return <Select<T> {...props} showSearch filterOption={false} onSearch={setSearch}
    onOpenChange={open => { if (!open) setSearch(''); }}
    loading={loading} notFoundContent={result.error || undefined}
    options={loading || result.error ? [] : data.items.map(a => ({ value: stringIds ? String(a.id) : a.id, label: label(a) }))}
    labelRender={item => {
      const a = selected.data?.find(row => row.id === Number(item.value));
      return a ? label(a) : item.label ?? item.value;
    }}
    popupRender={menu => <>{menu}{data.total > size &&
      <div onMouseDown={e => e.preventDefault()}>
        <Pagination simple size="small" current={page} pageSize={size} total={data.total} onChange={setPage} />
      </div>}</>} />;
}
