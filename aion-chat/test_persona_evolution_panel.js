const test = require('node:test');
const assert = require('node:assert/strict');

const panel = require('./static/persona-evolution-panel.js');

test('currentReviewDateString uses Beijing 12:40 boundary', () => {
  // 北京时间 2026-11-23 12:39:00 -> 仍在上一天窗口
  const before = new Date('2026-11-23T12:39:00+08:00');
  assert.equal(panel.currentReviewDateString(before), '2026-11-22');

  // 北京时间 2026-11-23 12:40:00 -> 进入当天窗口
  const atBoundary = new Date('2026-11-23T12:40:00+08:00');
  assert.equal(panel.currentReviewDateString(atBoundary), '2026-11-23');
});

test('clampMicroAnchorText enforces 180 chars and strips wrapper header', () => {
  const raw = '```\n[此刻自己的感觉]\n' + '顺其自然。'.repeat(60) + '\n```';
  const clamped = panel.clampMicroAnchorText(raw);
  assert.equal(clamped.length, 180);
  assert.equal(clamped.includes('[此刻自己的感觉]'), false);
  assert.equal(clamped.includes('```'), false);
});

test('status and trait action labels cover all states', () => {
  assert.equal(panel.evolutionStatusLabel('applied'), '已更新');
  assert.equal(panel.evolutionStatusLabel('unchanged'), '保持不变');
  assert.equal(panel.evolutionStatusLabel('conflict'), '冲突未覆盖');
  assert.equal(panel.evolutionStatusLabel('retry_pending'), '等待重试');
  assert.equal(panel.evolutionStatusLabel('retry_exhausted'), '重试耗尽');
  assert.equal(panel.traitActionLabel('observed'), '新入观察区');
  assert.equal(panel.traitActionLabel('promoted'), '已转正');
  assert.equal(panel.traitActionLabel('merged'), '合并精炼');
  assert.equal(panel.compactText('  第一行 \n  第二行  ', 6), '第一行 第二...');
});
