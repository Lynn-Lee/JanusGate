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
  expect(Object.keys(left).sort()).toEqual(Object.keys(right).sort());
  const tokens = (text: string) => (text.match(/{{\w+}}/g) ?? []).sort();
  for (const key of Object.keys(left)) {
    expect(tokens(left[key]), key).toEqual(tokens(right[key]));
    expect(right[key], key).not.toMatch(/[\u4e00-\u9fff]/);
  }
});
