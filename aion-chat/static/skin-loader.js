(function () {
  const STORAGE_KEY = 'aion_active_skin_v1';
  const CHANNEL_NAME = 'aion_skin_v1';
  let currentSkin = null;
  let refreshPromise = null;
  let channel = null;

  try {
    if (typeof BroadcastChannel === 'function') {
      channel = new BroadcastChannel(CHANNEL_NAME);
    }
  } catch (_) {
    channel = null;
  }

  function safeCssUrl(url) {
    const raw = String(url || '').trim();
    if (!raw || /[\r\n"'()\\]/.test(raw)) return '';
    return `url("${raw}")`;
  }

  function setCssVar(name, url) {
    const root = document.documentElement;
    if (!root) return;
    const cssUrl = safeCssUrl(url);
    if (cssUrl) root.style.setProperty(name, cssUrl);
    else root.style.removeProperty(name);
  }

  function applyCssVars(skin) {
    const bg = (skin && skin.backgrounds) || {};
    setCssVar('--aion-skin-home-bg-light', bg.home_light);
    setCssVar('--aion-skin-home-bg-dark', bg.home_dark);
    setCssVar('--aion-skin-chat-bg-light', bg.chat_light);
    setCssVar('--aion-skin-chat-bg-dark', bg.chat_dark);
    setCssVar('--aion-skin-chatroom-bg-light', bg.chatroom_light);
    setCssVar('--aion-skin-chatroom-bg-dark', bg.chatroom_dark);
  }

  function skinSignature(skin) {
    if (!skin || typeof skin !== 'object') return '';
    return JSON.stringify({
      id: skin.id || '',
      revision: skin.revision || 0,
      backgrounds: skin.backgrounds || {},
      avatars: skin.avatars || {},
      icons: skin.icons || {},
    });
  }

  function readCachedSkin() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return parsed && typeof parsed === 'object' ? parsed : null;
    } catch (_) {
      return null;
    }
  }

  function notifyFrames(skin) {
    try {
      if (window.parent && window.parent !== window && window.parent.AionSkin && typeof window.parent.AionSkin._receiveSync === 'function') {
        window.parent.AionSkin._receiveSync(skin);
      }
    } catch (_) {}
    try {
      const frames = document.querySelectorAll('iframe');
      frames.forEach(frame => {
        try {
          const childSkin = frame.contentWindow && frame.contentWindow.AionSkin;
          if (childSkin && typeof childSkin._receiveSync === 'function') {
            childSkin._receiveSync(skin);
          }
        } catch (_) {}
      });
    } catch (_) {}
  }

  function applySkin(skin, options = {}) {
    if (!skin || typeof skin !== 'object') return currentSkin;
    const changed = skinSignature(skin) !== skinSignature(currentSkin);
    currentSkin = skin;
    applyCssVars(skin);
    if (options.persist !== false) {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(skin));
      } catch (_) {}
    }
    if (options.broadcast !== false) {
      if (channel) {
        try { channel.postMessage(skin); } catch (_) {}
      }
      if (options.propagateFrames !== false) {
        notifyFrames(skin);
      }
    }
    if (changed || options.forceEvent) {
      window.dispatchEvent(new CustomEvent('aion-skin-changed', { detail: skin }));
    }
    return skin;
  }

  async function refreshSkin(forceEvent = false) {
    if (refreshPromise) return refreshPromise;
    refreshPromise = fetch('/api/themes/active', { cache: 'no-store' })
      .then(res => (res.ok ? res.json() : null))
      .then(data => {
        if (data && data.id) {
          return applySkin(data, { persist: true, broadcast: false, forceEvent });
        }
        return currentSkin;
      })
      .catch(() => currentSkin)
      .finally(() => { refreshPromise = null; });
    return refreshPromise;
  }

  const cached = readCachedSkin();
  if (cached) {
    applySkin(cached, { persist: false, broadcast: false, propagateFrames: false });
  }

  window.AionSkin = {
    key: STORAGE_KEY,
    current: () => currentSkin,
    apply: applySkin,
    refresh: refreshSkin,
    getBackground: (slotKey, fallbackUrl) => (currentSkin && currentSkin.backgrounds && currentSkin.backgrounds[slotKey]) || fallbackUrl || '',
    getHomeIcon: (appId, fallbackUrl) => (currentSkin && currentSkin.icons && currentSkin.icons[appId]) || fallbackUrl || '',
    getAvatar: (roleKey, fallbackUrl) => (currentSkin && currentSkin.avatars && currentSkin.avatars[roleKey]) || fallbackUrl || '',
    _receiveSync: skin => applySkin(skin, { persist: false, broadcast: false, propagateFrames: false }),
  };

  window.addEventListener('storage', event => {
    if (event.key === STORAGE_KEY && event.newValue) {
      try {
        const parsed = JSON.parse(event.newValue);
        applySkin(parsed, { persist: false, broadcast: false, propagateFrames: false });
      } catch (_) {}
    }
  });

  if (channel) {
    channel.addEventListener('message', event => {
      if (event.data && typeof event.data === 'object') {
        applySkin(event.data, { persist: false, broadcast: false, propagateFrames: false });
      }
    });
  }

  if (typeof fetch === 'function') {
    refreshSkin();
  }
})();
