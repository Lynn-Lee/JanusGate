// tokens.ts → variables.css / terminal.css。用法：node scripts/sync-theme-tokens.mjs [--check]
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import ts from 'typescript';

const theme = fileURLToPath(new URL('../src/theme/', import.meta.url));
const START = '/* theme:generated:start */\n';
const END = '/* theme:generated:end */';
const kebab = name => name.replace(/[A-Z]/g, c => '-' + c.toLowerCase());

async function loadTokens() {
  const { outputText } = ts.transpileModule(readFileSync(theme + 'tokens.ts', 'utf8'),
    { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } });
  return import('data:text/javascript,' + encodeURIComponent(outputText));
}

function themeBlock(tokens, t) {
  const lines = [`color-scheme: ${t.mode};`, `--jg-bg-brand-panel: ${tokens.BRAND_PANEL_BG[t.mode]};`];
  const group = (prefix, values) => {
    for (const [key, value] of Object.entries(values)) lines.push(`--jg-${prefix}-${kebab(key)}: ${value};`);
  };
  for (const name of ['bg', 'border', 'text', 'brand', 'focus']) group(name, t[name]);
  for (const [name, tone] of Object.entries(t.semantic)) group(name, tone);
  group('shadow', t.shadow);
  if (t.mode === 'light') {
    group('font', { sans: tokens.FONT_FAMILY_SANS, mono: tokens.FONT_FAMILY_MONO });
    for (const [key, value] of Object.entries(tokens.RADIUS)) lines.push(`--jg-radius-${key}: ${value}px;`);
    for (const [key, { size, leading }] of Object.entries(tokens.FONT_SCALE)) {
      lines.push(`--jg-text-${key}: ${size}px;`, `--jg-leading-${key}: ${leading}px;`);
    }
    for (const [key, value] of Object.entries(tokens.SPACING_SCALE)) lines.push(`--jg-space-${key}: ${value}px;`);
    for (const key of ['wide', 'form']) lines.push(`--jg-content-max-width-${key}: ${tokens.LAYOUT_WIDTHS[key]}px;`);
  }
  return lines.map(line => '  ' + line).join('\n');
}

export async function expectedBlocks() {
  const tokens = await loadTokens();
  const terminal = Object.entries(tokens.TERMINAL_TOKENS.css)
    .map(([key, value]) => `  --jg-term-${key}: ${value};`).join('\n');
  return {
    'variables.css': `:root,\n:root[data-theme='light'] {\n${themeBlock(tokens, tokens.LIGHT_TOKENS)}\n}\n\n` +
      `:root[data-theme='dark'],\n[data-theme='dark'] {\n${themeBlock(tokens, tokens.DARK_TOKENS)}\n}\n`,
    'terminal.css': `.jg-stage,\n.jg-timeline {\n${terminal}\n}\n`
  };
}

/** 返回漂移/违规说明；check=false 时直接写回生成块。 */
export async function syncThemeTokens({ check = false } = {}) {
  const problems = [];
  for (const [file, block] of Object.entries(await expectedBlocks())) {
    const source = readFileSync(theme + file, 'utf8');
    const from = source.indexOf(START) + START.length;
    const to = source.indexOf(END);
    if (from < START.length || to < from) {
      problems.push(`${file}: 缺少 theme:generated 标记`);
      continue;
    }
    const current = source.slice(from, to);
    if (check && current !== block) {
      const have = current.split('\n');
      const want = block.split('\n');
      for (let i = 0; i < Math.max(have.length, want.length); i++) {
        if (have[i] !== want[i]) {
          problems.push(`${file}:${source.slice(0, from).split('\n').length + i}\n  - ${have[i] ?? ''}\n  + ${want[i] ?? ''}`);
        }
      }
    }
    for (const hit of (source.slice(0, from) + source.slice(to)).matchAll(/#[a-f\d]{3,8}\b|\brgba?\s*\([^)]*\)/ig)) {
      // 阴影等静态色值一律应来自 tokens.ts
      problems.push(`${file}: 生成块之外的字面色值 ${hit[0]}`);
    }
    if (!check) writeFileSync(theme + file, source.slice(0, from) + block + source.slice(to));
  }
  return problems;
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const problems = await syncThemeTokens({ check: process.argv.includes('--check') });
  if (problems.length) {
    console.error(problems.join('\n'));
    console.error('主题漂移：请修改 src/theme/tokens.ts 后运行 npm run theme:sync');
    process.exitCode = 1;
  }
}
