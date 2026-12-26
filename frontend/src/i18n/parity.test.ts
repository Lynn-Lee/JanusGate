import { expect, it } from 'vitest';
import zh from './locales/zh-CN';
import en from './locales/en-US';

function flatten(input: object, prefix = ''): Record<string, string> {
  return Object.fromEntries(Object.entries(input).flatMap(([name, value]) => {
    const key = prefix + name;
    if (value && typeof value === 'object') return Object.entries(flatten(value, key + '.'));
    expect(typeof value, key).toBe('string');
    expect(value.trim(), key).not.toBe('');
    return [[key, value]];
  }));
}

it('keeps both catalogs complete, with matching interpolation tokens', () => {
  const left = flatten(zh);
  const right = flatten(en);
  for (const name of ['network', 'dns', 'port', 'auth', 'permission', 'ok', 'warn', 'fail', 'skipped']) {
    expect(left['console.diagnostics.' + name]).toBeTruthy();
  }
  for (const name of ['low', 'medium', 'high']) expect(left['replay.markers.' + name]).toBeTruthy();
  for (const name of ['active', 'disabled', 'suspended', 'archived']) expect(left['status.tenancy.' + name]).toBeTruthy();
  expect(Object.keys(left).sort()).toEqual(Object.keys(right).sort());
  const tokens = (text: string) => (text.match(/{{\w+}}/g) ?? []).sort();
  for (const key of Object.keys(left)) {
    expect(tokens(left[key]), key).toEqual(tokens(right[key]));
    expect(right[key], key).not.toMatch(/[\u4e00-\u9fff]/);
  }
});
