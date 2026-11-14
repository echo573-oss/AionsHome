const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function loadSkinLoader({ initialCache = null } = {}) {
  const styleMap = new Map();
  const storageMap = new Map();
  if (initialCache) {
    storageMap.set('aion_active_skin_v1', JSON.stringify(initialCache));
  }
  const listeners = new Map();
  const dispatched = [];
  const channelMessages = [];

  class FakeBroadcastChannel {
    constructor(name) {
      this.name = name;
      this._listeners = [];
    }
    postMessage(msg) {
      channelMessages.push(msg);
    }
    addEventListener(type, fn) {
      this._listeners.push(fn);
    }
  }

  class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }

  const sandbox = {
    BroadcastChannel: FakeBroadcastChannel,
    CustomEvent: FakeCustomEvent,
    localStorage: {
      getItem: key => (storageMap.has(key) ? storageMap.get(key) : null),
      setItem: (key, val) => storageMap.set(key, String(val)),
      removeItem: key => storageMap.delete(key),
    },
    document: {
      documentElement: {
        style: {
          setProperty: (k, v) => styleMap.set(k, v),
          removeProperty: k => styleMap.delete(k),
        },
      },
      querySelectorAll: () => [],
    },
    window: null,
    fetch: null,
  };

  sandbox.window = {
    addEventListener: (type, fn) => {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent: ev => {
      dispatched.push(ev);
      for (const fn of listeners.get(ev.type) || []) {
        fn(ev);
      }
    },
    parent: null,
  };
  sandbox.window.parent = sandbox.window;

  const code = fs.readFileSync(path.join(__dirname, 'static', 'skin-loader.js'), 'utf8');
  vm.runInNewContext(code, sandbox);
  return { sandbox, styleMap, storageMap, dispatched, channelMessages };
}

test('skin-loader 同步读取 localStorage 并立即设置 CSS 变量与回退解析', () => {
  const cachedSkin = {
    id: 'watercolor-v2',
    revision: 3,
    backgrounds: {
      home_light: '/api/themes/watercolor-v2/assets/bg-home.png?v=1',
      chat_dark: '/api/themes/watercolor-v2/assets/bg-chat-dark.jpg?v=1',
    },
    avatars: {
      aion_private: '/api/themes/watercolor-v2/assets/ai.png?v=1',
    },
    icons: {
      chat: '/api/themes/watercolor-v2/assets/chat.png?v=1',
    },
  };

  const { sandbox, styleMap, storageMap, dispatched, channelMessages } = loadSkinLoader({
    initialCache: cachedSkin,
  });

  const skin = sandbox.window.AionSkin;
  assert.ok(skin);
  assert.equal(styleMap.get('--aion-skin-home-bg-light'), 'url("/api/themes/watercolor-v2/assets/bg-home.png?v=1")');
  assert.equal(styleMap.get('--aion-skin-chat-bg-dark'), 'url("/api/themes/watercolor-v2/assets/bg-chat-dark.jpg?v=1")');
  assert.equal(skin.getHomeIcon('chat', '/public/home-icons-v4/chat.svg'), '/api/themes/watercolor-v2/assets/chat.png?v=1');
  assert.equal(skin.getHomeIcon('diary', '/public/funIcon_0006_日记本.png'), '/public/funIcon_0006_日记本.png');
  assert.equal(skin.getAvatar('aion_private', '/public/AIIcon.png'), '/api/themes/watercolor-v2/assets/ai.png?v=1');
  assert.equal(skin.getAvatar('connor', '/public/codexicon.png'), '/public/codexicon.png');

  // 应用新皮肤时写入缓存、广播频道并派发事件
  skin.apply({
    id: 'pixel-v3',
    revision: 1,
    backgrounds: { home_dark: '/api/themes/pixel-v3/assets/bg-n.png?v=2' },
    avatars: {},
    icons: {},
  });

  assert.equal(styleMap.get('--aion-skin-home-bg-dark'), 'url("/api/themes/pixel-v3/assets/bg-n.png?v=2")');
  assert.equal(styleMap.has('--aion-skin-home-bg-light'), false);
  assert.equal(JSON.parse(storageMap.get('aion_active_skin_v1')).id, 'pixel-v3');
  assert.equal(channelMessages.length, 1);
  assert.ok(dispatched.some(e => e.type === 'aion-skin-changed' && e.detail.id === 'pixel-v3'));
});

test('前端页面已接入 skin-loader、主题管理工坊与实时同步', () => {
  const staticDir = path.join(__dirname, 'static');
  for (const page of ['home.html', 'chat.html', 'chatroom.html', 'settings.html', 'diary.html', 'reading.html', 'moments.html', 'repair.html', 'theater.html', 'themes.html']) {
    const content = fs.readFileSync(path.join(staticDir, page), 'utf8');
    assert.match(content, /skin-loader\.js/, `${page} 应引入 skin-loader.js`);
  }

  const chatJs = fs.readFileSync(path.join(staticDir, 'chat.js'), 'utf8');
  assert.match(chatJs, /msg\.type === 'skin_changed'/);
  assert.match(chatJs, /AionSkin\.getAvatar/);

  const chatroomJs = fs.readFileSync(path.join(staticDir, 'chatroom.js'), 'utf8');
  assert.match(chatroomJs, /data\.type === 'skin_changed'/);
  assert.match(chatroomJs, /getChatroomAvatar/);

  const settingsHtml = fs.readFileSync(path.join(staticDir, 'settings.html'), 'utf8');
  assert.match(settingsHtml, /href="\/themes"/);
  assert.match(settingsHtml, /quickThemeSelect/);
});
