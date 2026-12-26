import { readFileSync } from 'node:fs';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ConfigProvider } from 'antd';
import { beforeEach, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { AssetSelect } from './AssetSelect';

const get = vi.hoisted(() => vi.fn());
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ api: { get } }) }));

beforeEach(() => {
  get.mockReset();
  localStorage.setItem('jg.locale', 'zh-CN');
});

it('distinguishes pending searches from empty results', async () => {
  let finish!: (value: unknown) => void;
  get.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  render(<I18nProvider><AssetSelect open /></I18nProvider>);
  expect(await screen.findByText('加载中…')).toBeVisible();
  expect(document.querySelector('.ant-spin-sm')).toBeInTheDocument();
  expect(screen.queryByText('暂无数据')).toBeNull();
  finish({ items: [], total: 0 });
  expect(await screen.findByText('暂无数据')).toBeVisible();
  expect(screen.queryByText('加载中…')).toBeNull();
});

it.each([
  ['zh-CN', '资产加载失败', '重试'],
  ['en-US', 'Could not load assets', 'Retry']
])('shows a friendly %s error and retries the same search', async (locale, message, retry) => {
  localStorage.setItem('jg.locale', locale);
  get.mockRejectedValueOnce(new Error('boom')).mockResolvedValueOnce({ items: [{ id: 1, name: 'Edge' }], total: 1 });
  render(<ConfigProvider button={{ autoInsertSpace: false }}><I18nProvider><AssetSelect open /></I18nProvider></ConfigProvider>);
  expect(await screen.findByText(message)).toBeVisible();
  expect(document.body).not.toHaveTextContent('boom');
  await userEvent.click(screen.getByRole('button', { name: retry }));
  expect(await screen.findByText('Edge')).toBeVisible();
  expect(get.mock.calls[1]).toEqual(get.mock.calls[0]);
});

it('puts pagination on an opaque elevated panel above form controls', async () => {
  get.mockResolvedValueOnce({ items: [{ id: 1, name: 'Edge' }], total: 26 });
  render(<I18nProvider><AssetSelect open /></I18nProvider>);
  await screen.findByText('Edge');
  expect(document.querySelector('.jg-asset-select-popup .jg-asset-select-footer .ant-pagination')).toBeInTheDocument();
  const styles = readFileSync('src/styles/assets.css', 'utf8');
  expect(styles).toMatch(/\.jg-asset-select-footer\s*\{[^}]*background-color:\s*var\(--jg-bg-elevated\)/);
});
