const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const docUI = require('./static/chat-document-attachments.js');

test('identifies .md and .txt files/items without confusing images or videos', () => {
  assert.equal(docUI.isDocumentFile({ name: '往事.md', type: 'text/markdown' }), true);
  assert.equal(docUI.isDocumentFile({ name: 'notes.TXT', type: '' }), true);
  assert.equal(docUI.isDocumentFile({ name: 'photo.jpg', type: 'image/jpeg' }), false);
  assert.equal(docUI.isDocumentFile({ name: 'clip.mp4', type: 'video/mp4' }), false);

  assert.equal(docUI.isDocumentItem({ type: 'document', url: '/uploads/1.md', name: 'a.md' }), true);
  assert.equal(docUI.isDocumentItem('/uploads/1.txt'), true);
  assert.equal(docUI.isDocumentItem('/uploads/1.jpg'), false);
});

test('serializePending keeps document metadata objects and media URL strings', () => {
  const serialized = docUI.serializePending([
    {
      type: 'document',
      doc_id: 'doc_12345678',
      url: '/uploads/1700.md',
      name: '施工报告.md',
      ext: '.md',
      format: 'md',
      mime: 'text/markdown',
      size_bytes: 2048,
      char_count: 800,
      line_count: 42,
    },
    {
      type: 'image/jpeg',
      url: '/uploads/1701.jpg',
      name: 'pic.jpg',
    },
  ]);

  assert.equal(typeof serialized[0], 'object');
  assert.equal(serialized[0].type, 'document');
  assert.equal(serialized[0].doc_id, 'doc_12345678');
  assert.equal(serialized[0].name, '施工报告.md');
  assert.equal(serialized[0].size_bytes, 2048);
  assert.equal(serialized[1], '/uploads/1701.jpg');
});

test('renders lightweight pending card and message card without dumping raw body text', () => {
  const item = {
    type: 'document',
    doc_id: 'doc_abcdef12',
    url: '/uploads/chat.md',
    name: '历史聊天记录.md',
    format: 'md',
    size_bytes: 4096,
    line_count: 120,
  };

  const pendingHtml = docUI.renderPendingCard(item, 0, 'removeAttachment');
  assert.match(pendingHtml, /doc-preview-item/);
  assert.match(pendingHtml, /历史聊天记录\.md/);
  assert.match(pendingHtml, /MD/);
  assert.match(pendingHtml, /4\.0 KB/);
  assert.match(pendingHtml, /removeAttachment\(0\)/);

  const cardHtml = docUI.renderMessageCard(item);
  assert.match(cardHtml, /class="chat-doc-card"/);
  assert.match(cardHtml, /data-doc-url="\/uploads\/chat\.md"/);
  assert.match(cardHtml, /历史聊天记录\.md/);
  assert.match(cardHtml, /120 行/);
});

test('chat.html and chatroom.html accept .md/.txt and load shared document UI assets', () => {
  for (const fname of ['chat.html', 'chatroom.html']) {
    const html = fs.readFileSync(path.join(__dirname, 'static', fname), 'utf8');
    assert.match(html, /accept="image\/\*,\s*video\/\*,\s*\.md,\s*\.txt/i, `${fname} fileInput accept should include .md and .txt`);
    assert.match(html, /chat-document-attachments\.css\?v=/, `${fname} should include chat-document-attachments.css`);
    assert.match(html, /chat-document-attachments\.js\?v=/, `${fname} should include chat-document-attachments.js`);
  }
});
