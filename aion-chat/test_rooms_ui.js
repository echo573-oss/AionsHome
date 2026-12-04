'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

test('rooms.js parses cleanly without syntax errors', () => {
  const roomsJs = fs.readFileSync(path.join(__dirname, 'static', 'rooms.js'), 'utf8');
  assert.doesNotThrow(() => new vm.Script(roomsJs, { filename: 'rooms.js' }));
});

test('rooms.html, home.html, river.html, chat.html and chatroom.html wire rooms and river cleanly', () => {
  const roomsHtml = fs.readFileSync(path.join(__dirname, 'static', 'rooms.html'), 'utf8');
  const homeHtml = fs.readFileSync(path.join(__dirname, 'static', 'home.html'), 'utf8');
  const homeApps = fs.readFileSync(path.join(__dirname, 'static', 'home-apps.js'), 'utf8');
  const riverHtml = fs.readFileSync(path.join(__dirname, 'static', 'river.html'), 'utf8');
  const chatHtml = fs.readFileSync(path.join(__dirname, 'static', 'chat.html'), 'utf8');
  const chatJs = fs.readFileSync(path.join(__dirname, 'static', 'chat.js'), 'utf8');
  const chatroomHtml = fs.readFileSync(path.join(__dirname, 'static', 'chatroom.html'), 'utf8');
  const chatroomJs = fs.readFileSync(path.join(__dirname, 'static', 'chatroom.js'), 'utf8');

  assert.match(roomsHtml, /id="roomTabs"/);
  assert.match(roomsHtml, /id="thoughtsActorTabs"/);
  assert.match(roomsHtml, /data-thought-actor="connor"/);
  assert.match(roomsHtml, /id="thoughtCardsSection"/);
  assert.match(roomsHtml, /id="thoughtCardOverlay"/);
  assert.match(roomsHtml, /id="miniCalendarPanel"/);
  assert.match(roomsHtml, /id="composerOverlay"/);
  assert.match(roomsHtml, /id="detailOverlay"/);
  assert.match(roomsHtml, /chatroom-markdown\.js/);
  assert.match(roomsHtml, /rooms\.js\?v=/);

  assert.match(homeApps, /id:\s*'diary'[^}]*url:\s*'\/rooms'/);
  assert.match(homeApps, /id:\s*'river'[^}]*url:\s*'\/river'/);
  assert.match(homeHtml, /home-apps\.js\?v=/);
  assert.match(homeHtml, /id="roomsBadge"/);
  assert.match(homeHtml, /\/api\/rooms\/unread/);

  assert.doesNotMatch(riverHtml, /href="\/diary"/);
  assert.match(riverHtml, /href="\/river"/);

  assert.match(chatHtml, /openSubPage\('\/rooms'\)/);
  assert.match(chatHtml, /syslog-filter\.js\?v=\d{8}-/);
  assert.match(chatHtml, /syslog-archive\.css\?v=\d{8}-/);
  assert.match(chatHtml, /syslog-archive\.js\?v=\d{8}-/);
  assert.match(chatHtml, /chat\.js\?v=\d{8}-/);
  assert.match(chatHtml, /class="syslog-filters" id="sysLogFilters"/);
  assert.match(chatJs, /'\/rooms':\s*'私人空间'/);
  assert.match(chatJs, /'\/river':\s*'河'/);

  assert.match(chatroomHtml, /<span>私人空间<\/span>/);
  assert.match(chatroomHtml, /syslog-filter\.js\?v=\d{8}-/);
  assert.match(chatroomHtml, /syslog-archive\.css\?v=\d{8}-/);
  assert.match(chatroomHtml, /syslog-archive\.js\?v=\d{8}-/);
  assert.match(chatroomHtml, /chatroom\.js\?v=\d{8}-/);
  assert.match(chatroomHtml, /class="cr-syslog-filters" id="crSysLogFilters"/);
  assert.match(chatroomJs, /'\/rooms\?return=%2Fchatroom'/);
});

test('rooms.js renders sealed, locked_invited, and frozen cards properly', () => {
  const roomsJs = fs.readFileSync(path.join(__dirname, 'static', 'rooms.js'), 'utf8');
  assert.match(roomsJs, /state === 'sealed'/);
  assert.match(roomsJs, /这一天在这里亮过一盏灯/);
  assert.match(roomsJs, /state === 'locked_invited'/);
  assert.match(roomsJs, /还没打开/);
  assert.match(roomsJs, /原文已固定/);
  assert.match(roomsJs, /（已编辑）/);
  assert.match(roomsJs, /actor=connor/);
  assert.match(roomsJs, /\/thought-cards/);
  assert.match(roomsJs, /\/recent-thoughts\/\$\{encodeURIComponent\(thoughtId\)\}\/promote/);
  assert.match(roomsJs, /card\.embedding_stale/);
  assert.match(roomsJs, /向量待重建/);
  assert.match(roomsJs, /saved\?\.card\?\.embedding_stale/);
  assert.match(roomsJs, /暂时沿用旧向量索引/);
  assert.match(roomsJs, /isOwner && note\.status === 'locked'/);
  assert.match(roomsJs, /note\.passphrase/);
  assert.match(roomsJs, /existingNote\.passphrase/);
});
