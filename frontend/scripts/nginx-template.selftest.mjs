import assert from 'node:assert/strict';
import test from 'node:test';
import { checkTemplate } from './check-nginx-template.mjs';

test('rejects the original /api/ duplicate across intervening directives', () => {
  assert.throws(() => checkTemplate(
    'location /api/ { proxy_send_timeout 3600s; proxy_read_timeout 3600s; proxy_send_timeout 3600s; }'
  ), /Duplicate nginx directive: proxy_send_timeout/);
});

test('checks each block independently and substitutes only backend settings', () => {
  const rendered = checkTemplate(
    'http { # }\n server { root /app; location / { root /other; add_header X "}"; add_header Y "#;"; ' +
    'proxy_pass http://${BACKEND_HOST}:${BACKEND_PORT}; proxy_set_header Host $host; } } }'
  );
  assert.match(rendered, /http:\/\/backend:8000; proxy_set_header Host \$host;/);
  for (const name of ['proxy_read_timeout', 'proxy_connect_timeout', 'proxy_buffering', 'root', 'index']) {
    assert.throws(() => checkTemplate(name + ' a; ' + name + ' b;'), /Duplicate/);
  }
  assert.throws(() => checkTemplate('server {'), /Missing closing brace/);
  assert.throws(() => checkTemplate('} server {'), /Unexpected closing brace/);
});
