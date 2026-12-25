import { readFileSync } from 'node:fs';

// Simple directives are singletons by default. Headers, includes and listeners can repeat.
const repeatable = new Set([
  'access_log', 'add_header', 'add_trailer', 'allow', 'deny', 'error_log', 'error_page',
  'include', 'listen', 'log_format', 'proxy_hide_header', 'proxy_pass_header',
  'proxy_redirect', 'proxy_set_header', 'return', 'rewrite', 'server_name', 'set'
]);

export function checkTemplate(template) {
  const defaults = { BACKEND_HOST: 'backend', BACKEND_PORT: '8000' };
  const rendered = template.replace(/\$\{(\w+)\}|\$(\w+)/g,
    (token, braced, bare) => Object.hasOwn(defaults, braced ?? bare) ? defaults[braced ?? bare] : token);
  const blocks = [new Set()];
  let directive;
  // Keep quoted strings, escaped delimiters and nginx variables out of the block grammar.
  const tokens = /#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\\.|\$\{\w+\}|[{};]|[^\s{};#"'\\$]+|\$/g;
  for (const [token] of rendered.matchAll(tokens)) {
    if (token.startsWith('#')) continue;
    if (token === '{') {
      blocks.push(new Set());
    } else if (token === '}') {
      if (blocks.length === 1) throw new Error('Unexpected closing brace');
      blocks.pop();
    } else if (token === ';') {
      const seen = blocks.at(-1);
      if (seen.has(directive) && !repeatable.has(directive)) {
        throw new Error('Duplicate nginx directive: ' + directive);
      }
      seen.add(directive);
    } else {
      directive ??= token;
      continue;
    }
    directive = undefined;
  }
  if (blocks.length !== 1) throw new Error('Missing closing brace');
  return rendered;
}

if (import.meta.main) {
  checkTemplate(readFileSync(new URL('../nginx.conf.template', import.meta.url), 'utf8'));
}
