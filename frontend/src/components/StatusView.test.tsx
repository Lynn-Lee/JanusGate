import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { EmptyState, ErrorState, LoadingState } from './StatusView';

describe('StatusView', () => {
  it('renders the loading skeleton', () => {
    const { container } = render(<LoadingState />);
    expect(container.querySelector('.ant-skeleton')).not.toBeNull();
  });

  it('renders an error with the backend message and retries on demand', async () => {
    const onRetry = vi.fn();
    render(<ErrorState message="后端拒绝（请求 req-1）" onRetry={onRetry} />);
    expect(screen.getByText('请求失败')).toBeInTheDocument();
    expect(screen.getByText('后端拒绝（请求 req-1）')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('renders an error without a retry action when none is provided', () => {
    render(<ErrorState message="不可重试" />);
    expect(screen.getByText('不可重试')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /重\s*试/ })).not.toBeInTheDocument();
  });

  it('renders the empty state with title and description', () => {
    render(<EmptyState title="还没有数据" description="先创建一条记录" />);
    expect(screen.getByText('还没有数据')).toBeInTheDocument();
    expect(screen.getByText('先创建一条记录')).toBeInTheDocument();
  });

  // E-3b：加载/空态 role="status" 可读，错误态 role="alert"。
  it('loading state is a polite status with readable copy', () => {
    render(<LoadingState title="正在加载账号" />);
    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(status).toHaveTextContent('正在加载账号');
  });

  it('loading state has default readable copy', () => {
    render(<LoadingState />);
    expect(screen.getByRole('status')).toHaveTextContent('正在加载数据');
  });

  it('empty state is announced as status', () => {
    render(<EmptyState title="还没有数据" description="先创建一条记录" />);
    expect(screen.getByRole('status')).toHaveTextContent('还没有数据');
  });

  it('error state is announced as alert', () => {
    render(<ErrorState message="后端拒绝" />);
    expect(screen.getByRole('alert')).toHaveTextContent('后端拒绝');
  });
});