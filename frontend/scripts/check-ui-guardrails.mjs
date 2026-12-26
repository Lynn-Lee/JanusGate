import { readFileSync, readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { syncThemeTokens } from './sync-theme-tokens.mjs';
import { checkArchitecture, checkConfirm, checkFouc, checkScale } from './w6-guardrails.mjs';

const root = fileURLToPath(new URL('../src/', import.meta.url));
const palette = new Set([
  'theme/tokens.ts', 'theme/variables.css', 'theme/terminal.css', 'ui/BrandLogo.tsx'
]);
const dynamic = new Map([
  ['pages/audits/AuditReportsPage.tsx', 'height'],
  ['pages/replay/ReplayPage.tsx', 'left'],
  ['pages/assets/AssetConnectPanel.tsx', 'backgroundColor']
]);
let violations = 0;
let checked = 0;
let styles = 0;
for (const problem of await syncThemeTokens({ check: true })) {
  console.error('W5-G10 theme drift ' + problem);
  violations++;
}
let w6 = 0;
function report(problems) {
  for (const problem of problems) console.error(problem);
  violations += problems.length;
  w6 += problems.length;
}
const read = path => { try { return readFileSync(new URL(path, import.meta.url), 'utf8'); } catch { return ''; } };
report(checkFouc({ html: read('../index.html'), themeInit: read('../public/theme-init.js'),
  variables: read('../src/theme/variables.css') }));
// W5-G11：CSS 只允许三档断点，可读文本 >= 12px
const widths = new Set(['max-width: 767px', 'max-width: 1023px', 'max-width: 1279px',
  'min-width: 768px', 'min-width: 1024px', 'min-width: 1280px']);
for (const path of readdirSync(root, { recursive: true }).sort()) {
  if (!/\.(tsx?|css)$/.test(path) || /\.test\.tsx?$/.test(path)) continue;
  const source = readFileSync(root + path, 'utf8');
  checked++;
  report(checkArchitecture(path, source));
  report(path.endsWith('.css') ? checkScale(path, source) : checkConfirm(path, source));
  function fail(index, reason) {
    console.error(path + ':' + source.slice(0, index).split('\n').length + ' ' + reason);
    violations++;
  }
  if (!palette.has(path)) {
    for (const hit of source.matchAll(/#[a-f\d]{3,8}\b|\brgba?\s*\(/ig)) fail(hit.index, 'G-02 hardcoded color');
  }
  if (path.endsWith('.css')) {
    for (const hit of source.matchAll(/\.jg-(?:replay[\w-]*|card-grid|settings-nav(?:-item)?|settings-section)\b/g)) {
      fail(hit.index, 'G-02 obsolete selector');
    }
    for (const rule of source.matchAll(/@media[^{]*/g)) {
      for (const hit of rule[0].matchAll(/(?:min|max)-width\s*:\s*[\d.]+\w+/g)) {
        if (!widths.has(hit[0].replace(/\s*:\s*/, ': '))) fail(rule.index, 'W5-G11 breakpoint ' + hit[0]);
      }
      if (/\bwidth\s*[<>]/.test(rule[0])) fail(rule.index, 'W5-G11 range syntax breakpoint');
    }
    for (const hit of source.matchAll(/(?<![\w-])(font-size|font)\s*:\s*([^;}]+)/g)) {
      const size = /(?<![\w.-])(\d*\.?\d+)px/.exec(hit[2]);
      if (size && Number(size[1]) < 12) fail(hit.index, 'W5-G11 font below 12px: ' + size[0]);
    }
    continue;
  }
  const stage = /^pages\/(connect|replay)\//.test(path);
  if (stage) {
    for (const hit of source.matchAll(/fontFamily\s*:\s*['"\x60][^'"\x60]*ui-monospace/g)) {
      fail(hit.index, 'G-09 use shared terminal typography');
    }
  }
  if (!path.endsWith('.tsx')) continue;
  const tree = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true);
  function visit(node) {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const name = node.tagName.getText(tree);
      const attr = key => node.attributes.properties.find(item => ts.isJsxAttribute(item) && item.name.text === key);
      if (stage && /\bjg-stage\b/.test(attr('className')?.getText(tree) ?? '') &&
          attr('data-theme')?.initializer?.text !== 'dark') fail(node.getStart(), 'G-09 stage requires data-theme="dark"');
      if (name === 'Table' && path !== 'ui/DataTable.tsx') fail(node.getStart(), 'G-01 bare Table');
      if (/^(select|progress|table|dialog)$/.test(name) ||
          (/^(input|textarea)$/.test(name) && !/^(pages\/(connect|replay)|ui)\//.test(path))) {
        fail(node.getStart(), 'G-03 native control');
      }
      const style = attr('style') ?? attr('styles');
      if (style) {
        const expr = style.initializer?.expression;
        const property = expr && ts.isObjectLiteralExpression(expr) && expr.properties.length === 1 && expr.properties[0];
        const value = property?.initializer;
        if (!dynamic.has(path) || !style.getText().includes('/* jg-dynamic-style */') ||
            !property || property.name?.getText() !== dynamic.get(path) || !value ||
            !(ts.isBinaryExpression(value) || ts.isPropertyAccessExpression(value))) {
          fail(style.getStart(), 'G-03 static or undocumented style');
        } else styles++;
      }
      if (/(Drawer|Modal|Dialog)$/.test(name)) {
        const open = attr('open');
        if ((open && (!open.initializer || open.initializer.expression?.kind === ts.SyntaxKind.TrueKeyword)) ||
            (!open && ['Drawer', 'Modal'].includes(name))) fail(node.getStart(), 'G-03 uncontrolled overlay');
        for (let parent = node.parent; parent && !ts.isFunctionLike(parent); parent = parent.parent) {
          if ((ts.isBinaryExpression(parent) && parent.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) ||
              ts.isConditionalExpression(parent)) {
            fail(node.getStart(), 'G-03 conditional overlay unmount');
            break;
          }
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
}
console.log(`W6-G13~W6-G16 (scale, audited confirm, zero-FOUC/CSP, domain CSS): ${w6} violation(s)`);
console.log({ checked, dynamicStyleExpressions: styles, violations });
if (violations) process.exitCode = 1;
