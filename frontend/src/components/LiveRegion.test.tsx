import { App as AntApp, Button } from 'antd';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { useApiMessage } from '../pages/pageUtils';
import { announceStatus, LiveRegion } from './LiveRegion';

// E-3b：全局 polite 播报区与 useApiMessage 反馈接线。

function MessageProbe() {
  const messages = useApiMessage();
  return (
    <>
      <Button onClick={() => messages.success('保存成功')}>触发成功</Button>
      <Button onClick={() => messages.error('保存失败')}>触发失败</Button>
    </>
  );
}

describe('LiveRegion（E-3b）', () => {
  it('是 polite 原子播报区，announceStatus 更新播报文本', () => {
    const { container } = render(<LiveRegion />);
    const region = container.firstElementChild as HTMLElement;
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(region).toHaveAttribute('aria-atomic', 'true');
    expect(region).toHaveClass('jg-visually-hidden');

    act(() => announceStatus('License 已保存'));
    expect(region).toHaveTextContent('License 已保存');
  });

  it('卸载后不再接收播报', () => {
    const { container, unmount } = render(<LiveRegion />);
    const region = container.firstElementChild as HTMLElement;
    unmount();
    act(() => announceStatus('不应出现'));
    expect(region).not.toHaveTextContent('不应出现');
  });

  it('useApiMessage 的成功/失败反馈同步播报', async () => {
    const { container } = render(
      <AntApp>
        <LiveRegion />
        <MessageProbe />
      </AntApp>
    );
    const region = container.querySelector('[aria-live="polite"]') as HTMLElement;

    await userEvent.click(screen.getByRole('button', { name: '触发成功' }));
    expect(region).toHaveTextContent('保存成功');

    await userEvent.click(screen.getByRole('button', { name: '触发失败' }));
    expect(region).toHaveTextContent('保存失败');
  });
});