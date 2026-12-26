import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, expect, test, vi } from 'vitest';

const script = readFileSync(resolve(__dirname, '../../public/theme-init.js'), 'utf8');
const run = () => new Function(script)();
afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

test.each([
  [null, false, 'light'], ['dark', false, 'dark'], ['light', true, 'light'], ['bogus', true, 'light'],
  ['system', true, 'dark'], ['system', false, 'light']
])('applies stored preference %s with system dark=%s as %s before React mounts', (saved, dark, expected) => {
  if (saved) localStorage.setItem('jg.theme', saved);
  vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: dark } as MediaQueryList);
  run();
  expect(document.documentElement.dataset.theme).toBe(expected);
});

test('falls back to light when storage is blocked', () => {
  vi.spyOn(localStorage, 'getItem').mockImplementation(() => { throw new Error('blocked'); });
  run();
  expect(document.documentElement.dataset.theme).toBe('light');
});
