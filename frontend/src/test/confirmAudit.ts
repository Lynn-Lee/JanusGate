import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

export async function confirmAudit() {
  const input = await screen.findByLabelText('操作理由');
  const modal = within(input.closest<HTMLElement>('[role="dialog"]')!);
  fireEvent.change(input, { target: { value: '权限复核' } });
  await userEvent.click(modal.getByRole('button', { name: /确\s*认/ }));
}
