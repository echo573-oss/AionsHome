'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const STATIC_DIR = path.join(__dirname, 'static');
// 末尾负向前瞻不可少：否则 "samples.json" 里的 ".js" 会被当成 js 后缀误报。
const ASSET_RE = /\/static\/[A-Za-z0-9_\-./]*?\.(?:js|css)(?![A-Za-z0-9_])(?:\?[A-Za-z0-9_\-.&=]*)?/g;

function listSourceFiles() {
  return fs
    .readdirSync(STATIC_DIR)
    .filter((name) => /\.(?:html|js|css)$/.test(name))
    .sort();
}

function collectReferences() {
  const refs = new Map(); // 资源路径 -> Map(来源文件名 -> 版本号集合)
  const missing = [];
  for (const name of listSourceFiles()) {
    const content = fs.readFileSync(path.join(STATIC_DIR, name), 'utf8');
    for (const match of content.matchAll(ASSET_RE)) {
      const raw = match[0];
      const [assetPath, query] = raw.split('?');
      let version = '';
      for (const part of (query || '').split('&')) {
        if (part.startsWith('v=')) {
          version = part.slice(2);
          break;
        }
      }
      if (!fs.existsSync(path.join(__dirname, assetPath.replace(/^\/static\//, 'static/')))) {
        missing.push(`${name} -> ${assetPath}`);
        continue;
      }
      if (!refs.has(assetPath)) refs.set(assetPath, new Map());
      const perPage = refs.get(assetPath);
      if (!perPage.has(name)) perPage.set(name, new Set());
      perPage.get(name).add(version);
    }
  }
  return { refs, missing };
}

test('所有静态资源引用都指向真实存在的文件', () => {
  const { missing } = collectReferences();
  assert.deepEqual(missing, [], `以下引用指向不存在的文件：\n${missing.join('\n')}`);
});

test('所有静态资源引用都带 ?v= 版本号', () => {
  const { refs } = collectReferences();
  const noVersion = [];
  for (const [assetPath, perPage] of refs) {
    for (const [page, versions] of perPage) {
      if (versions.has('')) noVersion.push(`${assetPath} (${page})`);
    }
  }
  assert.deepEqual(noVersion, [], `以下引用缺少版本号：\n${noVersion.join('\n')}`);
});

test('同一个静态资源在所有页面使用同一个版本号', () => {
  const { refs } = collectReferences();
  const divergent = [];
  for (const [assetPath, perPage] of refs) {
    const all = new Set();
    for (const versions of perPage.values()) versions.forEach((v) => all.add(v));
    if (all.size > 1) {
      const detail = [...perPage.entries()]
        .map(([page, versions]) => `${page}=${[...versions].join('/')}`)
        .sort()
        .join(', ');
      divergent.push(`${assetPath}: ${detail}`);
    }
  }
  assert.deepEqual(divergent, [], `以下资源版本号不一致：\n${divergent.join('\n')}`);
});

test('版本号格式为日期或日期加短说明', () => {
  const { refs } = collectReferences();
  const bad = [];
  for (const [assetPath, perPage] of refs) {
    for (const versions of perPage.values()) {
      for (const version of versions) {
        if (!/^\d{8}(-[A-Za-z0-9._-]+)?$/.test(version)) {
          bad.push(`${assetPath}: ${version}`);
        }
      }
    }
  }
  assert.deepEqual(bad, [], `以下版本号格式不合法：\n${bad.join('\n')}`);
});
