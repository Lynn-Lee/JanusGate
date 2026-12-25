import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, test, vi } from 'vitest';
import { MoveAssetModal } from './MoveAssetModal';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ api }) }));

const nodes = [
  { id: 'root', name: '根', is_root: true, parent_id: null },
  { id: 'n1', name: '生产', is_root: false, parent_id: 'root' },
  { id: 'n2', name: '测试', is_root: false, parent_id: 'root' }
];

beforeEach(() => {
  api.get.mockReset().mockResolvedValue({ lost: [{ subject_id: '3', asset_id: '6', asset_name: '主机' }] });
  api.post.mockReset().mockResolvedValue({});
});

test('previews impact for the chosen folder and submits once with a reason', async () => {
  const onMoved = vi.fn(), onClose = vi.fn();
  render(<MoveAssetModal asset={{ id: 6, name: '主机', node_id: 'n1' }} nodes={nodes as never} onClose={onClose} onMoved={onMoved} />);
  const submit = screen.getByRole('button', { name: '确认移动' });
  expect(submit).toBeDisabled();
  await userEvent.click(screen.getByRole('combobox', { name: '目标节点' }));
  await userEvent.click(await screen.findByText('测试', { selector: '.ant-select-item-option-content' }));
  expect(await screen.findByText('3 将无法连接 主机')).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith('/api/v1/asset-nodes/n2/hang-impact?asset_id=6');
  expect(submit).toBeDisabled();
  await userEvent.type(screen.getByLabelText('操作理由'), ' 资源调整 ');
  await userEvent.click(submit);
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith('/api/v1/asset-nodes/n2/assets', { asset_id: 6 }, '资源调整');
  expect(onMoved).toHaveBeenCalled();
});

test('keeps submit disabled when the impact preview fails', async () => {
  api.get.mockRejectedValue(new Error('boom'));
  render(<MoveAssetModal asset={{ id: 6, name: '主机', node_id: 'n1' }} nodes={nodes as never} onClose={vi.fn()} onMoved={vi.fn()} />);
  await userEvent.click(screen.getByRole('combobox', { name: '目标节点' }));
  await userEvent.click(await screen.findByText('未分组资产', { selector: '.ant-select-item-option-content' }));
  expect(await screen.findByRole('alert')).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText('操作理由'), '原因');
  expect(screen.getByRole('button', { name: '确认移动' })).toBeDisabled();
  expect(api.get).toHaveBeenCalledWith('/api/v1/asset-nodes/ungroup-impact?asset_id=6');
});
