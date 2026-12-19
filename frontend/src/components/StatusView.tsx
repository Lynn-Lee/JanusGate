import { Alert, Button, Empty, Skeleton } from 'antd';

// E-3b：加载/空态用 role="status" 播报；错误态沿用 antd Alert 的 role="alert"。
export function LoadingState({ title = '正在加载数据' }: { title?: string }) {
  return (
    <div role="status" aria-live="polite">
      <span className="jg-visually-hidden">{title}</span>
      <Skeleton active paragraph={{ rows: 4 }} title={{ width: title }} />
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <Alert
      type="error"
      showIcon
      message="请求失败"
      description={message}
      action={onRetry ? <Button onClick={onRetry}>重试</Button> : undefined}
    />
  );
}

export function EmptyState({ title, description }: { title: string; description: string }) {
  return (
    <div role="status">
      <Empty description={<span>{title}</span>} image={Empty.PRESENTED_IMAGE_SIMPLE}>{description}</Empty>
    </div>
  );
}
