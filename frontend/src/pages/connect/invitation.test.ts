import { beforeEach, expect, test } from 'vitest';
import { stashShareToken, takeShareToken } from './invitation';

const key = 'jg.share.pendingToken';
beforeEach(() => {
  sessionStorage.clear();
  history.replaceState(null, '', '/');
});

test('stashes only share links that carry a token', () => {
  expect(stashShareToken('?mode=observe&shareId=a', '#token=t')).toBe(false);
  expect(stashShareToken('?mode=share&shareId=a', '')).toBe(false);
  expect(sessionStorage.getItem(key)).toBeNull();
  expect(stashShareToken('?mode=share&shareId=a', '#token=t')).toBe(true);
  expect(sessionStorage.getItem(key)).toContain('"t"');
});

test('consumes the stashed token once, only for its own share', () => {
  stashShareToken('?mode=share&shareId=sso', '#token=secret');
  expect(takeShareToken('other')).toBeUndefined();
  expect(sessionStorage.getItem(key)).not.toBeNull();
  expect(takeShareToken('sso')).toBe('secret');
  expect(sessionStorage.getItem(key)).toBeNull();
  // 重复渲染仍能从内存拿到。
  expect(takeShareToken('sso')).toBe('secret');
});
