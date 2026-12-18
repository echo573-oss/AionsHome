'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

globalThis.location = { origin: 'http://localhost:8080', href: 'http://localhost:8080/chat' };
require('./static/chat-image-preview.js');

test('ChatImagePreview renders SVG attachments with dedicated class and original src', () => {
  const attrs = globalThis.ChatImagePreview.attributes('/uploads/svg_1234567890ab.svg');
  assert.match(attrs, /class="chat-svg-img"/);
  assert.match(attrs, /src="\/uploads\/svg_1234567890ab\.svg"/);
  assert.match(attrs, /data-original-src="\/uploads\/svg_1234567890ab\.svg"/);
  assert.doesNotMatch(attrs, /\/api\/chat-media\/thumbnail/);
  assert.doesNotMatch(attrs, /width="120"/);
});

test('ChatImagePreview keeps thumbnail behavior for raster chat images', () => {
  const attrs = globalThis.ChatImagePreview.attributes('/uploads/photo.png');
  assert.match(attrs, /\/api\/chat-media\/thumbnail\?src=%2Fuploads%2Fphoto\.png/);
  assert.match(attrs, /width="120" height="90"/);
  assert.doesNotMatch(attrs, /class="chat-svg-img"/);
});

test('image-viewer marks SVG images with is-svg class for full-viewport vector rendering', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const js = fs.readFileSync(path.join(__dirname, 'static', 'image-viewer.js'), 'utf8');
  const css = fs.readFileSync(path.join(__dirname, 'static', 'image-viewer.css'), 'utf8');
  assert.match(js, /img\.classList\.toggle\('is-svg'/);
  assert.match(css, /\.aion-image-stage img\.is-svg[\s\S]*will-change:\s*auto/);
  assert.match(css, /:not\(\.chat-svg-img\)\s*\{[\s\S]*width:\s*160px/);
});
