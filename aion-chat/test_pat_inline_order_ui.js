'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PatUI = require('./static/pat.js');
const ROOT = __dirname;

function sourceBlock(source, start, end) {
  const i = source.indexOf(start);
  const j = source.indexOf(end, i + start.length);
  assert.notEqual(i, -1, start);
  assert.notEqual(j, -1, end);
  return source.slice(i, j);
}

function patMessage(order = {}) {
  return {
    id: 'pat-inline', sender: 'system', role: 'system', content: '「Connor」捏住了「Ithil」的脸',
    attachments: [
      {type: 'pat', actor: 'connor', target: 'user'},
      {type: 'system_notice_order', after_msg_id: 'reply-inline', inline_offset: 8,
       inline_before: '至于始作俑者——', inline_after: '[心里嘀咕：她还笑得这么开心。]', ...order},
    ],
  };
}

test('inline pat is attached to its source reply and split at the original position', () => {
  const pat = patMessage();
  const reply = {id: 'reply-inline', sender: 'connor', content: '至于始作俑者——[心里嘀咕：她还笑得这么开心。]'};
  const collected = PatUI.collectInlineNotices([pat, reply]);

  assert.equal(collected.noticeIds.has('pat-inline'), true);
  const parts = PatUI.interleaveContent(reply.content, collected.bySourceId.get(reply.id));
  assert.deepEqual(parts.map(part => part.type), ['text', 'notice', 'text']);
  assert.equal(parts[0].text, '至于始作俑者——');
  assert.equal(parts[1].message.id, 'pat-inline');
  assert.equal(parts[2].text, '[心里嘀咕：她还笑得这么开心。]');
});

test('private and chatroom renderers wire inline pats into the message text flow', () => {
  const privateSource = fs.readFileSync(path.join(ROOT, 'static', 'chat.js'), 'utf8');
  const chatroomSource = fs.readFileSync(path.join(ROOT, 'static', 'chatroom.js'), 'utf8');

  for (const source of [privateSource, chatroomSource]) {
    assert.match(source, /collectInlineNotices/);
    assert.match(source, /_inlinePatNotices/);
    assert.match(source, /interleaveContent/);
  }
  assert.match(privateSource, /privateSystemMessageHTML\(item\.message\)/);
  assert.match(chatroomSource, /msgHTML\(item\.message\)/);
});

function rendererContext(surface) {
  const source = fs.readFileSync(path.join(ROOT, 'static', surface + '.js'), 'utf8');
  const ctx = {
    window: {AionPat: PatUI},
    streamingAiId: null,
    worldBook: {ai_name: 'Aion'},
    _dedupeMessagesById: messages => messages,
    currentRoom: {id: 'room'},
    AVATARS: {},
    crMemoryRecordMsgIds: new Set(),
    crName: String,
    crMsgSenderLineHtml: () => '',
    esc: String, escHtml: String, escWithTransfer: String, escWithImages: String,
    fmtTime: () => '', timeStr: () => '',
    renderAttachments: atts => atts.some(att => att.type === 'voice') ? '<div>语音卡片</div>' : '',
    renderBandVibrationNote: () => '', renderToyAttachments: () => '',
    withWishFallbackAttachments: m => m.attachments || [],
    crWithWishFallbackAttachments: m => m.attachments || [],
    stripWishFulfillmentMarker: String, crStripWishFulfillmentMarker: String,
    formatMsg: String, crMarkdownMessageHtml: String,
    crMessageContentItems: value => value ? [{type: 'message', text: value}] : [],
    crRenderMusicCards() {},
    crMessagesById: {},
  };
  vm.createContext(ctx);
  const blocks = surface === 'chat' ? [
    ['const LEGACY_COMMAND_SYSTEM_NOTICE_RE', 'function formatPrivateSystemNoticeContent'],
    ['function formatPrivateSystemNoticeContent', '// ── 渲染 ──'],
    ['function privateSystemMessageHTML', 'function updatePrivateStreamingMessage'],
  ] : [
    ['function crMsgSelector', 'function crSystemNoticeRowAfterMsgId'],
    ['function crMsgMenuHtml', 'function crCanRateAiMsg'],
    ['function crMessageContentItemsWithInlinePats', 'function crRenderProactiveOrbit'],
    ['function crBubbleUnitHtml', 'function crPrivateWhisperNoteHtml'],
    ['function crPrivateWhisperNoteHtml', 'let crMsgFeedbackPopover'],
  ];
  for (const [start, end] of blocks) vm.runInContext(sourceBlock(source, start, end), ctx);
  return {ctx, source};
}

function replyMessage(content, attachments = []) {
  return {id: 'reply-inline', sender: 'connor', role: 'assistant', content, attachments};
}

function assertOnePat(html) {
  assert.equal((html.match(/data-msg-id="pat-inline"/g) || []).length, 1);
}

test('private final rendering keeps a pat with no body, with or without voice', () => {
  const {ctx} = rendererContext('chat');
  for (const attachments of [[], [{type: 'voice'}]]) {
    const messages = ctx.messagesForDisplay([patMessage(), replyMessage('', attachments)]);
    assert.equal(messages.length, 1);
    const html = ctx.renderPrivateMessageHTML(messages[0]);
    assertOnePat(html);
    assert.doesNotMatch(html, /empty-msg-bubble/);
    if (attachments.length) assert.match(html, /语音卡片/);
  }
});

test('private streaming keeps the saved pat outside the body until the final reply arrives', () => {
  const {ctx} = rendererContext('chat');
  ctx.streamingAiId = 'reply-inline';
  const messages = ctx.messagesForDisplay([replyMessage('生成中'), patMessage()]);
  assert.equal(messages.length, 2);
  assert.equal(messages[1].id, 'pat-inline');
  assert.equal(messages[0]._inlinePatNotices, undefined);
  ctx.streamingAiId = null;
  const done = ctx.messagesForDisplay([replyMessage('定稿'), patMessage()]);
  assert.equal(done.length, 1);
  assertOnePat(ctx.renderPrivateMessageHTML(done[0]));
});

test('chatroom voice reply keeps the pat without exposing the voice transcript again', () => {
  const {ctx} = rendererContext('chatroom');
  const reply = replyMessage('语音转写', [{type: 'voice', transcript: '语音转写'}]);
  const messages = ctx.crMessagesForDisplay([patMessage(), reply]);
  assert.equal(messages.length, 1);
  const html = ctx.msgHTML(messages[0]);
  assertOnePat(html);
  assert.match(html, /语音卡片/);
  assert.doesNotMatch(html, /语音转写/);
});

function liveChatroom() {
  const {ctx, source} = rendererContext('chatroom');
  const rows = [];
  function makeRow(html) {
    return {
      id: html.match(/data-msg-id="([^"]+)"/)?.[1], html,
      classList: {contains: () => false},
      replaceWith(replacement) { rows.splice(rows.indexOf(this), 1, replacement); },
      remove() { rows.splice(rows.indexOf(this), 1); },
    };
  }
  Object.assign(ctx, {
    isSending: true, crMessageRevision: 0, pendingStreamId: null,
    crSongGenMsgId: null,
    scrollToBottom() {}, crHasGeneratedSongAttachment: () => false, crMovePrecedingRelatedSystemNoticesAfter() {},
    document: {
      getElementById: () => null,
      createElement: () => ({set innerHTML(html) { this.firstElementChild = makeRow(html); }}),
    },
    messagesEl: {
      querySelector(selector) {
        const id = selector.match(/data-msg-id="([^"]+)"/)?.[1];
        if (!id) return null;
        return rows.find(row => row.id === id || (!selector.startsWith(':scope >') && row.html.includes(`data-msg-id="${id}"`))) || null;
      },
      appendChild(row) { rows.push(row); },
    },
  });
  vm.runInContext(sourceBlock(source, 'function crPaintMessageRow', 'function appendTyping'), ctx);
  vm.runInContext(sourceBlock(source, 'const crFinalMessageIds =', 'const crNativeMessages ='), ctx);
  return {
    receive(msg) { ctx.crApplyReceivedMessage({...msg, room_id: 'room'}); },
    html() { return rows.map(row => row.html).join(''); },
  };
}

test('chatroom live receive and replacement keep one inline pat in either arrival order', () => {
  const pat = patMessage({inline_offset: 3, inline_before: '前半句', inline_after: '后半句'});
  const reply = replyMessage('前半句后半句');
  for (const messages of [[pat, reply], [reply, pat]]) {
    const room = liveChatroom();
    for (const msg of [...messages, pat]) room.receive(msg);
    for (const edited of [false, true]) {
      if (edited) room.receive({...reply, starred: true});
      const html = room.html();
      assertOnePat(html);
      assert.ok(html.indexOf('前半句') < html.indexOf(pat.content));
      assert.ok(html.indexOf(pat.content) < html.indexOf('后半句'));
    }
  }
});
