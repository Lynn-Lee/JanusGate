import { App as AntApp, ConfigProvider } from 'antd';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import dayjs from 'dayjs';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import { useConfirm } from '../hooks/useConfirm';
import { I18nProvider } from '../i18n';
import en from '../i18n/locales/en-US';
import zh from '../i18n/locales/zh-CN';
import { getErrorMessage } from '../pages/pageUtils';
import { PreferencesProvider } from '../theme/Preferences';
import { PreferenceControls } from '../components/shell/PreferenceControls';
import { ConfirmAction, DataState, DataTable, EntityRef, PageHeader, StatusBadge, TimeText } from './index';

beforeEach(() => localStorage.clear());

it('keeps translated arguments and notification placeholders aligned', () => {
  const placeholders = (text: string) => (text.match(/{{\s*\w+\s*}}/g) ?? []).sort();
  for (const key of Object.keys(zh) as (keyof typeof zh)[]) {
    expect(placeholders(en[key]), key).toEqual(placeholders(zh[key]));
  }
});

it('maps server errors by code and status and falls back without losing the request ID', () => {
  const error = Object.assign(new Error('服务暂时不可用'), { requestId: 'req-1', status: 502, code: 'UNKNOWN' });
  expect(getErrorMessage(error, 'zh-CN')).toBe('服务暂时不可用（请求 req-1）');
  expect(getErrorMessage(error, 'en-US')).toBe('Service temporarily unavailable. Please try again later. (Request ID: req-1)');
  error.status = 400;
  expect(getErrorMessage(error, 'en-US')).toBe('Request failed (Request ID: req-1)');
  error.code = 'FORBIDDEN';
  expect(getErrorMessage(error, 'en-US')).toMatch(/permission/);
});

it('keeps seconds in English datetimes and honors explicit minute precision', () => {
  localStorage.setItem('jg.locale', 'en-US');
  const date = new Date(2026, 11, 19, 18, 10, 42);
  render(<I18nProvider><TimeText value={date} /><TimeText value={date} showSeconds={false} /></I18nProvider>);
  expect(screen.getByText('2026-12-19 18:10:42')).toHaveAttribute('datetime', date.toISOString());
  expect(screen.getByText('2026-12-19 18:10')).toBeVisible();
});

it('switches language, theme and density, then restores the saved preferences', async () => {
  const tree = <I18nProvider><PreferencesProvider><AntApp>
    <PreferenceControls />
    <StatusBadge domain="session" status="ACTIVE" />
    <StatusBadge domain="grant" status="active" />
    <StatusBadge domain="verify" status={null} />
    <StatusBadge domain="job" status="succeeded" />
    <DataTable rowKey="id" dataSource={[{ id: 1 }]} columns={[{ dataIndex: 'id' }]} />
  </AntApp></PreferencesProvider></I18nProvider>;
  const { unmount } = render(tree);
  expect(screen.getByText('进行中')).toHaveAttribute('data-tone', 'success');
  expect(screen.getByText('生效中')).toBeVisible();
  expect(screen.getByText('未校验')).toBeVisible();
  expect(screen.getByText('执行成功')).toHaveAttribute('data-tone', 'success');
  expect(dayjs.locale()).toBe('zh-cn');
  await userEvent.click(screen.getByRole('button', { name: '主题' }));
  await userEvent.click(await screen.findByText('深色'));
  await userEvent.click(screen.getByRole('button', { name: /界面密度/ }));
  await userEvent.click(screen.getByRole('button', { name: '语言' }));
  expect(localStorage.getItem('jg.theme')).toBe('dark');
  expect(localStorage.getItem('jg.density')).toBe('compact');
  expect(localStorage.getItem('jg.locale')).toBe('en-US');
  unmount();
  render(tree);
  expect(screen.getAllByText('Active')).toHaveLength(2);
  expect(screen.getByText('Unverified')).toBeVisible();
  expect(screen.getByText('Succeeded')).toHaveAttribute('data-tone', 'success');
  expect(document.documentElement.lang).toBe('en-US');
  expect(dayjs.locale()).toBe('en');
  expect(document.documentElement.dataset).toMatchObject({ theme: 'dark', density: 'compact' });
  await userEvent.click(screen.getByRole('button', { name: /Density/ }));
  await userEvent.click(screen.getByRole('button', { name: 'Language' }));
  expect(document.documentElement.dataset.density).toBe('default');
  expect(dayjs.locale()).toBe('zh-cn');
});

it('announces loading, provides an empty-state action and copies only the request ID', async () => {
  const user = userEvent.setup();
  const retry = vi.fn();
  const view = render(<DataState variant="loading" layout="table" srLabel="加载记录" />, { wrapper: AntApp });
  expect(screen.getByRole('status')).toHaveTextContent('加载记录');
  expect(view.container.querySelector('.jg-skeleton-table')?.children).toHaveLength(6);
  view.rerender(<DataState variant="loading" layout="card" />);
  expect(view.container.querySelectorAll('.ant-skeleton')).toHaveLength(3);
  view.rerender(<DataState variant="loading" layout="detail" />);
  expect(view.container.querySelector('[class^="jg-skeleton-"]')).toBeNull();
  expect(view.container.querySelector<HTMLElement>('.ant-skeleton-title')?.style.width).toBe('36%');
  view.rerender(<DataState variant="empty" title="没有记录" description="添加新记录" action={<button onClick={retry}>添加</button>} />);
  await user.click(screen.getByRole('button', { name: '添加' }));
  view.rerender(<DataState variant="error" message="无法连接" requestId="rid-42" onRetry={retry} />);
  const alert = screen.getByRole('alert');
  expect(alert).toHaveTextContent('无法连接');
  expect(alert).toHaveTextContent('请求 ID: rid-42');
  await user.click(within(alert).getByRole('button', { name: /重\s*试/ }));
  expect(retry).toHaveBeenCalledTimes(2);
  await act(async () => {
    fireEvent.click(within(alert).getByRole('button', { name: '复制 ID rid-42' }));
  });
  expect(await navigator.clipboard.readText()).toBe('rid-42');
});

it('keeps existing rows during refresh and provides a localized empty state', async () => {
  const table = (rows: { id: string }[], loading: boolean) =>
    <DataTable loading={loading} dataSource={rows} rowKey="id" columns={[{ dataIndex: 'id' }]} />;
  const { rerender } = render(table([], true));
  expect(screen.getByRole('status')).toBeVisible();
  rerender(table([{ id: 'existing' }], true));
  expect(screen.getByText('existing')).toBeVisible();
  rerender(table([], false));
  expect(await screen.findByText('暂无数据')).toBeVisible();
});

it('formats times, abbreviates identifiers and supports breadcrumb links', async () => {
  userEvent.setup();
  const iso = '2026-12-20T05:21:01.123456Z';
  render(<MemoryRouter><AntApp>
    <PageHeader title="记录" breadcrumbs={[{ label: '首页', to: '/' }]} />
    <TimeText value={iso} /><TimeText value={null} />
    <EntityRef kind="request" id="abcdefgh-abcdefgh" />
  </AntApp></MemoryRouter>);
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('记录');
  expect(screen.getByRole('link', { name: '首页' })).toHaveAttribute('href', '/');
  expect(screen.getByText(dayjs(iso).format('YYYY-MM-DD HH:mm:ss'))).toHaveAttribute('datetime', iso);
  expect(screen.getByText('—')).toBeVisible();
  expect(screen.getByText('abcdefgh')).toBeVisible();
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '复制 ID abcdefgh-abcdefgh' }));
  });
  expect(await navigator.clipboard.readText()).toBe('abcdefgh-abcdefgh');
});

it('validates and trims a required reason, blocks duplicate submissions and retains errors for retry', async () => {
  const onConfirm = vi.fn().mockRejectedValueOnce(Object.assign(new Error('提交失败'), { requestId: 'r-1' }))
    .mockResolvedValueOnce(undefined);
  render(<ConfigProvider button={{ autoInsertSpace: false }}><AntApp>
    <ConfirmAction title="删除节点" description="不可撤销" severity="critical" requireMatchText="prod"
      reasonMode="required" onConfirm={onConfirm}>
      {trigger => <button onClick={trigger}>打开</button>}
    </ConfirmAction>
  </AntApp></ConfigProvider>);
  await userEvent.click(screen.getByText('打开'));
  const submit = await screen.findByRole('button', { name: '确认' });
  const reason = screen.getByLabelText('操作理由');
  fireEvent.change(reason, { target: { value: '   ' } });
  await userEvent.type(screen.getByLabelText('请输入 prod 以确认'), 'prod');
  expect(submit).toBeDisabled();
  fireEvent.change(reason, { target: { value: '  退役  ' } });
  await userEvent.click(submit);
  expect(await screen.findByRole('alert')).toHaveTextContent('提交失败');
  expect(screen.getByText(/r-1/)).toBeVisible();
  expect(onConfirm).toHaveBeenCalledWith({ reason: '退役' });
  expect(reason).toHaveValue('  退役  ');
  await userEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(onConfirm).toHaveBeenCalledTimes(2);
});

it('returns false when cancelled and true only after a single successful request', async () => {
  const settled = vi.fn();
  let done!: () => void;
  const save = vi.fn(() => new Promise<void>(resolve => { done = resolve; }));
  function Trigger() {
    const { confirm } = useConfirm();
    return <button onClick={() => void confirm({ title: '保存', description: '保存设置', onConfirm: save }).then(settled)}>打开</button>;
  }
  render(<AntApp><Trigger /></AntApp>);
  await userEvent.click(screen.getByText('打开'));
  await userEvent.click(await screen.findByRole('button', { name: /取\s*消/ }));
  expect(settled).toHaveBeenLastCalledWith(false);
  expect(save).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  await userEvent.click(screen.getByText('打开'));
  const submit = await screen.findByRole('button', { name: /确\s*认/ });
  fireEvent.click(submit);
  fireEvent.click(submit);
  expect(save).toHaveBeenCalledTimes(1);
  expect(settled).toHaveBeenCalledTimes(1);
  done();
  await waitFor(() => expect(settled).toHaveBeenLastCalledWith(true));
});
