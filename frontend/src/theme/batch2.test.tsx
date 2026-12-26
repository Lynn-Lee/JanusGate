import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { TimelineMarkerPopover } from '../pages/replay/TimelineMarkerPopover';
import { AuditFilterChips } from '../pages/audits/AuditFilterChips';
import { buildAntdTheme } from './antdTheme';
import { FONT_SCALE } from './tokens';
import { readFileSync } from 'node:fs';
import overview from '../pages/console/ConsoleOverviewPage.tsx?raw';

const terminal = readFileSync('src/theme/terminal.css', 'utf8');
const styles = readFileSync('src/styles.css', 'utf8');
const audits = readFileSync('src/styles/audits.css', 'utf8');

it.each(['focus', 'mouseEnter', 'click'] as const)('previews replay events on %s', async event => {
  render(<TimelineMarkerPopover marker={{ kind: 'command', ms: 5000, label: 'ls' }} onJump={vi.fn()}><button>5s</button></TimelineMarkerPopover>);
  fireEvent[event](screen.getByText('5s'));
  expect(await screen.findByTestId('replay-marker-popover')).toHaveTextContent('ls');
});

it('keeps a 24px marker target and tokenized header offsets', () => {
  expect(terminal).toMatch(/button\.jg-mark\s*\{[^}]*min-width: 24px;[^}]*height: 24px/);
  expect(styles.match(/(?:scroll-margin-top|top): calc\(var\(--jg-topbar-height\) \+ var\(--jg-space-4\)\)/g)).toHaveLength(2);
});

it('uses the type scale for overview metadata, headers and filter controls', () => {
  for (const mode of ['light', 'dark'] as const) {
    expect(buildAntdTheme(mode).components?.Card?.headerFontSize).toBe(FONT_SCALE.lg.size);
  }
  expect(overview).toContain('className="jg-overview-updated"');
  const remove = vi.fn();
  render(<AuditFilterChips chips={[{ key: 'q', label: 'db', onRemove: remove }]} onClearAll={vi.fn()} />);
  const icon = screen.getByText('×');
  expect(icon).toHaveClass('jg-chip-close');
  expect(audits).toMatch(/\.jg-chip-close\s*\{[^}]*var\(--jg-text-xs\)[^}]*var\(--jg-text-secondary\)/);
  fireEvent.click(icon);
  expect(remove).toHaveBeenCalledOnce();
});
