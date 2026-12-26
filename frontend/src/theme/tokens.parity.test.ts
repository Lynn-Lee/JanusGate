import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { JANUS_TERMINAL_THEME } from '../pages/connect/terminalTheme';
import {
  BRAND_PANEL_BG, DARK_TOKENS, FONT_FAMILY_MONO, FONT_SCALE, LAYOUT_WIDTHS, SPACING_SCALE, FONT_FAMILY_SANS, LIGHT_TOKENS, RADIUS, TERMINAL_TOKENS,
  type JanusThemeTokens
} from './tokens';

const css = (file: string) => readFileSync(resolve(__dirname, file), 'utf8');

function declarations(source: string, selector: string) {
  const from = source.indexOf(selector);
  const body = source.slice(source.indexOf('{', from) + 1, source.indexOf('}', from));
  return Object.fromEntries([...body.matchAll(/(--jg-[\w-]+):\s*([^;]+);/g)].map(m => [m[1], m[2]]));
}

const kebab = (name: string) => name.replace(/[A-Z]/g, c => '-' + c.toLowerCase());

function expected(t: JanusThemeTokens) {
  const groups: Record<string, object> = {
    bg: t.bg, border: t.border, text: t.text, brand: t.brand, focus: t.focus, shadow: t.shadow, ...t.semantic
  };
  return Object.fromEntries([
    ['--jg-bg-brand-panel', BRAND_PANEL_BG[t.mode]],
    ...Object.entries(groups).flatMap(([prefix, values]) =>
      Object.entries(values).map(([key, value]) => [`--jg-${prefix}-${kebab(key)}`, value]))
  ]);
}

type Rgb = [number, number, number];
/** 解析 #RRGGBB(AA) / rgba()，半透明色合成到 base 上。 */
function rgb(color: string, base: Rgb = [255, 255, 255]): Rgb {
  const hex = color.startsWith('#');
  const parts = hex ? color.slice(1).match(/../g)!.map(v => parseInt(v, 16)) : color.match(/[\d.]+/g)!.map(Number);
  const alpha = parts.length > 3 ? (hex ? parts[3] / 255 : parts[3]) : 1;
  return base.map((v, i) => v * (1 - alpha) + parts[i] * alpha) as Rgb;
}
const luminance = (color: Rgb) => color.reduce((sum, value, i) => {
  const v = value / 255;
  return sum + [0.2126, 0.7152, 0.0722][i] * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
}, 0);
function contrast(fg: string, bg: string, under?: string) {
  const base = rgb(bg, under ? rgb(under) : undefined);
  const [a, b] = [luminance(rgb(fg, base)), luminance(base)];
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

describe.each([LIGHT_TOKENS, DARK_TOKENS])('$mode tokens', t => {
  it('match variables.css exactly', () => {
    const actual = declarations(css('variables.css'), `:root[data-theme='${t.mode}']`);
    const extras = t.mode === 'light' ? {
      '--jg-font-sans': FONT_FAMILY_SANS, '--jg-font-mono': FONT_FAMILY_MONO,
      ...Object.fromEntries(Object.entries(RADIUS).map(([k, v]) => [`--jg-radius-${k}`, v + 'px'])),
      ...Object.fromEntries(Object.entries(FONT_SCALE).flatMap(([k, v]) =>
        [[`--jg-text-${k}`, v.size + 'px'], [`--jg-leading-${k}`, v.leading + 'px']])),
      ...Object.fromEntries(Object.entries(SPACING_SCALE).map(([k, v]) => [`--jg-space-${k}`, v + 'px'])),
      '--jg-content-max-width-wide': LAYOUT_WIDTHS.wide + 'px',
      '--jg-content-max-width-form': LAYOUT_WIDTHS.form + 'px'
    } : {};
    expect(actual).toEqual({ ...expected(t), ...extras });
  });

  it('keeps WCAG AA contrast', () => {
    for (const bg of [t.bg.surface, t.bg.canvas, t.bg.elevated]) {
      for (const fg of [t.text.primary, t.text.secondary, t.brand.text]) {
        expect(contrast(fg, bg), fg + ' on ' + bg).toBeGreaterThanOrEqual(4.5);
      }
    }
    expect(contrast(t.text.tertiary, t.bg.surface)).toBeGreaterThanOrEqual(4.5);
    expect(contrast(t.border.control, t.bg.surface)).toBeGreaterThanOrEqual(3);
    expect(contrast(t.text.inverse, t.brand.primary)).toBeGreaterThanOrEqual(4.5);
    for (const [name, tone] of Object.entries(t.semantic)) {
      expect(contrast(tone.fg, tone.bg, t.bg.surface), name).toBeGreaterThanOrEqual(4.5);
    }
    const { solidBg, solidBgHover, solidBgActive } = t.semantic.danger;
    for (const bg of [solidBg, solidBgHover, solidBgActive]) {
      expect(contrast(t.text.inverse, bg), bg).toBeGreaterThanOrEqual(4.5);
    }
    expect(t.text.disabled).not.toBe(t.text.secondary);
    expect(t.text.disabled).not.toBe(t.text.tertiary);
  });
});

it('matches terminal.css and the xterm theme', () => {
  expect(declarations(css('terminal.css'), '.jg-stage,')).toEqual(
    Object.fromEntries(Object.entries(TERMINAL_TOKENS.css).map(([k, v]) => ['--jg-term-' + k, v])));
  expect(JANUS_TERMINAL_THEME).toBe(TERMINAL_TOKENS.xterm);
  expect(css('terminal.css').split('theme:generated:end')[1]).not.toMatch(/#[a-f\d]{3,8}\b|\brgba?\(/i);
});
