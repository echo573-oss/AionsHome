'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ui = require('./static/future-letters.js');

test('renderEnvelopeCardHtml hides body, renders visual traits, and escapes XSS', () => {
  const html = ui.renderEnvelopeCardHtml({
    id: 'flt_demo1',
    author_id: 'aion',
    author_name: '岚',
    recipient_id: 'user',
    recipient_name: '知',
    title: '写给<script>alert(1)</script>以后',
    epigraph: '雨天再拆',
    body: 'SHOULD_NEVER_RENDER_ON_ENVELOPE',
    visual_style: {
      envelope_color: 'sage-mist',
      wax_seal: 'pine-wax',
      postmark: '冬夜窗边',
    },
    written_at: '2026-12-15T10:00:00Z',
    unlock_hint: '随机来信（2027-01-01 至 2027-06-01 之间某天到来）',
    writing_mode: 'quiet_solitude',
    is_opened: false,
    can_open: false,
    requires_condition_confirm: false,
    integrity_ok: true,
  });

  assert.ok(!html.includes('SHOULD_NEVER_RENDER_ON_ENVELOPE'));
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('&lt;script&gt;'));
  assert.ok(html.includes('data-color="sage-mist"'));
  assert.ok(html.includes('data-wax="pine-wax"'));
  assert.ok(html.includes('冬夜窗边'));
  assert.ok(html.includes('disabled'));
});

test('envelopeActionLabel distinguishes opened, condition, ready, and sealed states', () => {
  assert.equal(ui.envelopeActionLabel({ is_opened: true, can_open: true }), '重新展信');
  assert.equal(ui.envelopeActionLabel({ is_opened: false, can_open: false }), '静候拆封');
  assert.equal(
    ui.envelopeActionLabel({ is_opened: false, can_open: true, requires_condition_confirm: true }),
    '确认情境并拆封'
  );
  assert.equal(
    ui.envelopeActionLabel({ is_opened: false, can_open: true, requires_condition_confirm: false }),
    '拆开这封信'
  );
});

test('future-letters frontend avoids native dialogs and is registered in home-apps.js', () => {
  const jsSource = fs.readFileSync(path.join(__dirname, 'static', 'future-letters.js'), 'utf8');
  const htmlSource = fs.readFileSync(path.join(__dirname, 'static', 'future-letters.html'), 'utf8');
  const homeAppsSource = fs.readFileSync(path.join(__dirname, 'static', 'home-apps.js'), 'utf8');

  assert.ok(!/\b(?:alert|confirm|prompt)\s*\(/.test(jsSource), '不得使用浏览器原生弹窗');
  assert.ok(htmlSource.includes('/static/aion-dialog.js'), '应复用统一模态弹窗');
  assert.ok(homeAppsSource.includes("id: 'future-letters'"), '应在首页与手账目录注册入口');
  assert.ok(homeAppsSource.includes("url: '/future-letters'"));
  assert.ok(jsSource.includes("model_verification === 'verified'"), '应区分显示已确认与未回报的模型状态');
  assert.ok(jsSource.includes("searchParams") || jsSource.includes("URLSearchParams"), '应支持通过 tab 参数直达写信日面板');
});

test('persona-lab branch modal exposes future_letter target without auto-triggering model', () => {
  const plabSource = fs.readFileSync(path.join(__dirname, 'static', 'persona-lab.js'), 'utf8');
  assert.ok(plabSource.includes('/api/chat-branch/targets'), '分支弹窗应动态查询已注册目标');
  assert.ok(plabSource.includes('future_letter'), '分支弹窗应支持分支到寄往以后');
  assert.ok(plabSource.includes("if (targetType === 'future_letter')"), '分支到寄往以后后不应自动触发模型回复');
});
