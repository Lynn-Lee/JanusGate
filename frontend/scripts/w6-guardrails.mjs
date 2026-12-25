// Wave 6 视觉护栏（W6-G13~G16）：纯函数，便于 node --test 自测。
import ts from 'typescript';

const FONT_PX = new Set([12, 13, 14, 16, 20, 28]);
const SPACE_PX = new Set([0, 1, 2, 4, 8, 12, 16, 24, 32]);
const lineOf = (source, index) => source.slice(0, index).split('\n').length;
const strip = source => source.replace(/\/\*[\s\S]*?\*\//g, hit => hit.replace(/[^\n]/g, ' '));

/** W6-G13：字号与间距只取阶梯值；calc()/clamp() 等流体表达式不检查。 */
export function checkScale(path, css) {
  if (path === 'theme/fonts.css') return [];
  const source = strip(css);
  const problems = [];
  for (const hit of source.matchAll(/(?<![\w-])(font-size|font)\s*:\s*([^;}]+)/g)) {
    const value = hit[2].replace(/!important/, '').trim();
    const px = /(?<![\w.-])(\d*\.?\d+)px/.exec(value);
    const ok = hit[1] === 'font-size'
      ? /^(var\(--jg-text-[\w]+\)|inherit)$/.test(value) || (px?.[0] === value && FONT_PX.has(Number(px[1])))
      : !px || FONT_PX.has(Number(px[1]));
    if (!ok) problems.push(`${path}:${lineOf(source, hit.index)} W6-G13 font scale: ${value}`);
  }
  const spacing = /(?<![\w-])(gap|row-gap|column-gap|(?:padding|margin)(?:-[a-z-]+)?)\s*:\s*([^;}]+)/g;
  for (const hit of source.matchAll(spacing)) {
    const fixed = hit[2].replace(/(?:calc|clamp|min|max|var)\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)/g, '');
    for (const px of fixed.matchAll(/(?<![\w.])(\d*\.?\d+)px/g)) {
      if (!SPACE_PX.has(Number(px[1]))) problems.push(`${path}:${lineOf(source, hit.index)} W6-G13 spacing scale: ${px[0]}`);
    }
  }
  return problems;
}

const HIGH_RISK = /delete|remove|terminate|revoke|batch/i;
const confirmCall = node => ts.isCallExpression(node) && ts.isIdentifier(node.expression) &&
  /^confirm(Audited)?$/.test(node.expression.text);

/** W6-G14：删除/移除/终止/撤销/批量类确认必须强制填写理由。 */
export function checkConfirm(path, source) {
  const tree = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true);
  const problems = [];
  // 嵌套的确认框单独判定，不算进外层语义。
  const semantics = node => {
    let text = node.getText(tree);
    const drop = child => {
      if (child !== node && confirmCall(child)) text = text.replace(child.getText(tree), '');
      else ts.forEachChild(child, drop);
    };
    ts.forEachChild(node, drop);
    return HIGH_RISK.test(text);
  };
  const report = node => problems.push(
    `${path}:${tree.getLineAndCharacterOfPosition(node.getStart(tree)).line + 1} W6-G14 high-risk confirm without required reason`);
  function visit(node) {
    if (ts.isCallExpression(node) && ts.isIdentifier(node.expression) && node.expression.text === 'confirm') {
      const [options] = node.arguments;
      if (options && ts.isObjectLiteralExpression(options) && semantics(options)) {
        const mode = options.properties.find(p => p.name?.getText(tree) === 'reasonMode');
        if (!mode?.initializer || mode.initializer.text !== 'required') report(node);
      }
    }
    if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) &&
        node.tagName.getText(tree) === 'ConfirmAction' && semantics(node)) {
      const mode = node.attributes.properties.find(p => ts.isJsxAttribute(p) && p.name.getText(tree) === 'reasonMode');
      if (mode?.initializer?.text !== 'required') report(node);
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return problems;
}

/** W6-G15：首屏主题脚本同源外置（CSP script-src 'self'），暗色关键 token 不回退。 */
export function checkFouc({ html, themeInit, variables }) {
  const problems = [];
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)];
  if (scripts.some(([, attrs, body]) => body.trim() || !/\bsrc=/.test(attrs))) {
    problems.push('index.html W6-G15 inline script is forbidden');
  }
  if (!/<head>[\s\S]*<script src="\/theme-init\.js"><\/script>[\s\S]*<\/head>/.test(html)) {
    problems.push('index.html W6-G15 <head> must load /theme-init.js synchronously');
  }
  if (!themeInit) problems.push('public/theme-init.js W6-G15 missing');
  const dark = variables.slice(variables.indexOf(":root[data-theme='dark']"));
  for (const declaration of ['--jg-border-control: #64748B;', '--jg-danger-solid-bg: #DC2626;']) {
    if (!dark.includes(declaration)) problems.push(`theme/variables.css W6-G15 dark token drift: ${declaration}`);
  }
  return problems;
}

/** W6-G16：按领域组织 CSS。 */
export function checkArchitecture(path, source) {
  const problems = [];
  if (/(^|\/)wave[^/]*\.css$/.test(path)) problems.push(`${path} W6-G16 wave*.css is forbidden`);
  if (path.endsWith('.css') && path !== 'ui/ui.css') {
    for (const rule of strip(source).matchAll(/\.jg-ellipsis(?:-sm)?(?![\w-])[^{};]*\{[^}]*max-width\s*:\s*[\d.]+px/g)) {
      problems.push(`${path}:${lineOf(source, rule.index)} W6-G16 .jg-ellipsis width belongs to ui/ui.css`);
    }
  }
  if (!/^(pages\/(connect|replay)|theme)\//.test(path)) {
    for (const hit of source.matchAll(/--jg-term-/g)) {
      problems.push(`${path}:${lineOf(source, hit.index)} W6-G16 terminal token outside the dark stage`);
    }
  }
  return problems;
}
