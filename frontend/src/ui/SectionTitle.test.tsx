import { render, screen } from '@testing-library/react';
import { expect, test } from 'vitest';
import { SectionTitle } from './SectionTitle';

test('renders a semantic heading in two sizes', () => {
  render(<><SectionTitle>网络</SectionTitle><SectionTitle as="h2" size="sm">时间轴</SectionTitle></>);
  expect(screen.getByRole('heading', { level: 3, name: '网络' })).toHaveClass('jg-section-title');
  expect(screen.getByRole('heading', { level: 3, name: '网络' })).not.toHaveClass('jg-section-title-sm');
  expect(screen.getByRole('heading', { level: 2, name: '时间轴' })).toHaveClass('jg-section-title', 'jg-section-title-sm');
});
