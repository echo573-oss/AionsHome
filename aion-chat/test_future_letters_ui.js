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

test('renderEnvelopeCardHtml displays custom category_label and falls back to unlock_mode label', () => {
  const customHtml = ui.renderEnvelopeCardHtml({
    id: 'flt_cat_1',
    author_id: 'aion',
    author_name: '岚',
    recipient_id: 'user',
    recipient_name: '知',
    title: '给累了的你',
    unlock_mode: 'condition',
    category_label: '拥抱信',
    display_category: '拥抱信',
    writing_mode: 'present_note',
    is_opened: false,
    can_open: true,
    requires_condition_confirm: true,
    integrity_ok: true,
  });
  assert.ok(customHtml.includes('拥抱信'));

  const fallbackHtml = ui.renderEnvelopeCardHtml({
    id: 'flt_cat_2',
    author_id: 'aion',
    author_name: '岚',
    recipient_id: 'user',
    recipient_name: '知',
    title: '明年今日',
    unlock_mode: 'scheduled',
    category_label: '',
    writing_mode: 'quiet_solitude',
    is_opened: false,
    can_open: false,
    requires_condition_confirm: false,
    integrity_ok: true,
  });
  assert.ok(fallbackHtml.includes('定时信'));
});

test('SystemNoticeUI renders clickable centered future_letter_sealed notice', () => {
  const noticeUI = require('./static/system-notice-ui.js');
  const msg = {
    role: 'system',
    content: '✉️ 岚给你寄了一封拥抱信',
    attachments: [{ type: 'future_letter_sealed', letter_id: 'flt_1', href: '/future-letters' }],
  };
  assert.equal(noticeUI.isFutureLetterNotice(msg), true);
  const html = noticeUI.renderSystemNoticeContent(msg.content, { attachments: msg.attachments });
  assert.ok(html.includes('future-letter-sealed-link'));
  assert.ok(html.includes('href="/future-letters"'));
  assert.ok(html.includes('✉️ 岚给你寄了一封拥抱信'));
  assert.ok(html.includes('SystemNoticeUI.openFutureLetters(event)'));
});

test('chat and chatroom plus-menu expose write-letter prompt button', () => {
  const noticeUI = require('./static/system-notice-ui.js');
  const chatHtml = fs.readFileSync(path.join(__dirname, 'static', 'chat.html'), 'utf8');
  const chatroomHtml = fs.readFileSync(path.join(__dirname, 'static', 'chatroom.html'), 'utf8');

  assert.ok(noticeUI.FUTURE_LETTER_CHAT_PROMPT.includes('[FUTURE_LETTER_REQUEST:'));
  assert.ok(chatHtml.includes('insertFutureLetterPrompt()'));
  assert.ok(chatroomHtml.includes('crInsertFutureLetterPrompt()'));
});

test('reader audio helpers render dual-track buttons, loading state, and audio players without exposing scripts', () => {
  const aiLetter = {
    id: 'flt_audio_1',
    author_id: 'aion',
    author_name: '岚',
    audio: {
      body: { ready: false, url: null },
      voice_note: { has_script: true, ready: false, url: null },
    },
  };
  assert.equal(ui.canSynthesizeLetterAudio(aiLetter), true);
  assert.equal(ui.canSynthesizeLetterAudio({ author_id: 'user' }), false);

  const bodyIdle = ui.renderBodyAudioHtml(aiLetter, { loading: false });
  assert.ok(bodyIdle.includes('听岚读这封信'));
  assert.ok(bodyIdle.includes('data-audio-generate="body"'));

  const bodyLoading = ui.renderBodyAudioHtml(aiLetter, { loading: true });
  assert.ok(bodyLoading.includes('正在生成语音…'));
  assert.ok(bodyLoading.includes('disabled'));

  const bodyReady = ui.renderBodyAudioHtml({
    ...aiLetter,
    audio: { body: { ready: true, url: '/api/future-letters/letters/flt_audio_1/audio/body?viewer_id=user' } },
  });
  assert.ok(bodyReady.includes('<audio'));
  assert.ok(bodyReady.includes('controls'));

  const noteIdle = ui.renderVoiceNoteCardHtml(aiLetter, { loading: false });
  assert.ok(noteIdle.includes('岚留下的语音留言'));
  assert.ok(noteIdle.includes('data-audio-generate="voice_note"'));

  const noteReady = ui.renderVoiceNoteCardHtml({
    ...aiLetter,
    audio: {
      voice_note: {
        has_script: true,
        ready: true,
        url: '/api/future-letters/letters/flt_audio_1/audio/voice_note?viewer_id=user',
      },
    },
  });
  assert.ok(noteReady.includes('<audio'));
  assert.ok(noteReady.includes('data-audio-kind="voice_note"'));

  const noNote = ui.renderVoiceNoteCardHtml({
    ...aiLetter,
    audio: { voice_note: { has_script: false, ready: false, url: null } },
  });
  assert.equal(noNote, '');
});


test('renderLetterContentParts embeds inline illustrations, groups end gifts, and uses img instead of inline svg', () => {
  const letter = {
    id: 'flt_svg_ui_1',
    body: '第一段文字。\n\n[[图:botanical_1]]\n\n中间还有一段。\n\n[[图:missing_key]]\n\n结尾一段。',
    attachments: [
      {
        id: 'fla_1',
        filename: 'botanical_1.svg',
        mime_type: 'image/svg+xml',
        kind: 'illustration',
        slot_key: 'botanical_1',
        title: '银杏标本',
        caption: '秋日午后拾得',
        placement: 'inline',
      },
      {
        id: 'fla_2',
        filename: 'bookmark.svg',
        mime_type: 'image/svg+xml',
        kind: 'illustration',
        slot_key: 'bookmark_end',
        title: '复古书签',
        caption: '夹在书页里',
        placement: 'end',
      },
    ],
  };

  const parts = ui.renderLetterContentParts(letter, { viewerId: 'user' });
  assert.equal(parts.visualCount, 2);
  assert.equal(parts.inlineCount, 1);
  assert.equal(parts.endCount, 1);
  // 正文内嵌第一幅插画，且通过安全 <img> 渲染，不内联 <svg> DOM
  assert.ok(parts.bodyHtml.includes('fl-illus-card is-inline'));
  assert.ok(parts.bodyHtml.includes('<img class="fl-illus-img"'));
  assert.ok(!parts.bodyHtml.includes('<svg'));
  assert.ok(parts.bodyHtml.includes('银杏标本'));
  // 缺失占位符静默忽略，不露出原始标记
  assert.ok(!parts.bodyHtml.includes('missing_key'));
  // 信末独立陈列复古书签
  assert.ok(parts.endIllustrationsHtml.includes('复古书签'));
  assert.ok(parts.endIllustrationsHtml.includes('fla_2'));
  assert.equal(parts.otherAttachmentsHtml, '');

  // 复制正文清理占位符
  const cleaned = ui.stripMediaPlaceholders(letter.body);
  assert.ok(!cleaned.includes('[[图:'));
  assert.ok(cleaned.includes('第一段文字。'));
  assert.ok(cleaned.includes('结尾一段。'));
});
