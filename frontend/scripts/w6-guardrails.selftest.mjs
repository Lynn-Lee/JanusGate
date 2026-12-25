import assert from 'node:assert/strict';
import { test } from 'node:test';
import { checkArchitecture, checkConfirm, checkFouc, checkScale } from './w6-guardrails.mjs';

test('W6-G13 rejects off-scale font and spacing values', () => {
  assert.equal(checkScale('a.css', '.a { font-size: var(--jg-text-sm); gap: 8px; margin: -1px 0 auto; ' +
    'padding: calc(var(--jg-space-8) + 5px) clamp(40px, 5vw, 72px); scroll-margin-top: 72px; }').length, 0);
  for (const bad of ['font-size: 11px', 'font: 600 24px/32px sans-serif', 'font-size: 1.2em',
    'padding: 8px 10px', 'margin-inline-start: 6px', 'row-gap: 20px']) {
    assert.equal(checkScale('a.css', `.a { ${bad}; }`).length, 1, bad);
  }
  assert.equal(checkScale('theme/fonts.css', '.a { font-size: 11px; }').length, 0);
});

test('W6-G14 requires a reason on destructive and batch confirmations', () => {
  const bad = [
    'confirm({ title: t("x.delete"), onConfirm: () => go() })',
    'confirm({ title, reasonMode: "none", onConfirm: () => api.post("/sessions/1/terminate") })',
    'confirm({ title: t("batchDisable"), reasonMode: "optional", onConfirm: go })',
    'const a = <ConfirmAction title={t("revoke")} onConfirm={go}>{x}</ConfirmAction>'
  ];
  for (const source of bad) assert.equal(checkConfirm('a.tsx', source).length, 1, source);
  const good = [
    'confirmAudited({ title: t("x.delete"), onConfirm: go })',
    'confirm({ title: t("revoke"), reasonMode: "required", onConfirm: go })',
    'confirm({ title: t("rename"), onConfirm: () => { confirmAudited({ title: t("remove") }); } })'
  ];
  for (const source of good) assert.deepEqual(checkConfirm('a.tsx', source), [], source);
});

test('W6-G15 rejects inline scripts and dark token drift', () => {
  const html = '<head><script src="/theme-init.js"></script></head>';
  const variables = ":root[data-theme='dark'] { --jg-border-control: #64748B; --jg-danger-solid-bg: #DC2626; }";
  assert.deepEqual(checkFouc({ html, themeInit: 'x', variables }), []);
  assert.equal(checkFouc({ html: html + '<script>go()</script>', themeInit: 'x', variables }).length, 1);
  assert.equal(checkFouc({ html, themeInit: '', variables: variables.replace('#DC2626', '#EF4444') }).length, 2);
});

test('W6-G16 keeps domain CSS and terminal tokens in place', () => {
  assert.equal(checkArchitecture('pages/wave9.css', '').length, 1);
  assert.equal(checkArchitecture('styles/a.css', '.jg-ellipsis { max-width: 90px; }').length, 1);
  assert.equal(checkArchitecture('styles/a.css', '.a { color: var(--jg-term-fg); }').length, 1);
  assert.deepEqual(checkArchitecture('ui/ui.css', '.jg-ellipsis-sm { max-width: 180px; }'), []);
  assert.deepEqual(checkArchitecture('pages/replay/a.tsx', "'--jg-term-fg'"), []);
});
