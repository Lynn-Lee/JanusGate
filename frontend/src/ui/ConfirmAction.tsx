import { useConfirm, type ConfirmOptions } from '../hooks/useConfirm';

export interface ConfirmActionProps extends ConfirmOptions {
  children: (trigger: () => void) => React.ReactNode;
}

export function ConfirmAction({ children, ...options }: ConfirmActionProps) {
  const { confirm } = useConfirm();
  return children(() => { void confirm(options); });
}
