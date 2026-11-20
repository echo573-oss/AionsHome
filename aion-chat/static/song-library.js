(() => {
  const list = document.getElementById('songList');
  const count = document.getElementById('songCount');
  const notice = document.getElementById('songNotice');
  const status = document.getElementById('songStatus');
  const retry = document.getElementById('songRetry');
  const template = document.getElementById('songCard');
  const tablist = document.getElementById('songAuthors');
  const tabs = [...tablist.querySelectorAll('[role="tab"]')];
  const panel = document.getElementById('songPanel');
  const date = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' });
  let playing = null;
  let songs = [];
  let authors = {};

  function songDownloadBridge() {
    for (const frame of new Set([window, window.parent, window.top])) {
      try {
        if (frame.AionRepairFiles?.supportsSongDownload?.()) return frame.AionRepairFiles;
      } catch (_) { /* 跳过不可访问的父窗口。 */ }
    }
    return null;
  }

  function renderSong(song) {
    const card = template.content.firstElementChild.cloneNode(true);
    card.querySelector('h3').textContent = song.title;
    const author = authors[song.author];
    const source = song.source === 'private' ? '私聊' : '聊天室';
    const dateValue = new Date(song.created_at * 1000);
    card.querySelector('.song-meta').textContent = [
      author, source, Number.isFinite(dateValue.getTime()) ? date.format(dateValue) : '',
    ].filter(Boolean).join(' · ');
    card.querySelector('.song-lyrics').textContent = song.lyrics || '这首歌没有保存歌词。';

    const audio = card.querySelector('audio');
    const error = card.querySelector('.song-card-error');
    audio.src = song.audio_url;
    audio.setAttribute('aria-label', '播放《' + song.title + '》');
    audio.addEventListener('play', () => {
      if (playing !== audio) playing?.pause();
      playing = audio;
    });
    audio.addEventListener('error', () => {
      error.textContent = '暂时无法播放这首歌。可以下载到本地再听。';
      error.hidden = false;
    });

    const download = card.querySelector('.song-download');
    download.href = song.download_url;
    download.download = song.download_name;
    download.setAttribute('aria-label', '下载《' + song.title + '》');
    download.addEventListener('click', event => {
      const bridge = songDownloadBridge();
      if (bridge) {
        event.preventDefault();
        bridge.save(download.href, song.download_name);
      } else if (navigator.userAgent.includes('AionChatApp')) {
        event.preventDefault();
        error.textContent = '当前 App 版本不支持下载歌曲。可在手机浏览器打开小家，再从拾音集下载。';
        error.hidden = false;
      }
    });
    return card;
  }

  function showAuthor(tab) {
    const author = tab.dataset.author;
    const authorSongs = songs.filter(song => song.author === author);
    playing?.pause();
    playing = null;
    for (const item of tabs) {
      item.setAttribute('aria-selected', String(item === tab));
      item.tabIndex = item === tab ? 0 : -1;
    }
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    list.replaceChildren(...authorSongs.map(renderSong));
    count.textContent = authorSongs.length + ' 首';
    notice.hidden = authorSongs.length > 0;
    if (!notice.hidden) status.textContent = songs.length
      ? '还没有收录「' + authors[author] + '」的歌曲。'
      : '还没有保存的歌曲。下次在聊天里写好的歌，会自动收进这里。';
  }

  for (const tab of tabs) {
    tab.addEventListener('click', () => {
      if (tab.getAttribute('aria-selected') !== 'true') showAuthor(tab);
    });
    tab.addEventListener('keydown', event => {
      const index = tabs.indexOf(tab);
      let target;
      if (event.key === 'ArrowLeft') target = tabs[(index + tabs.length - 1) % tabs.length];
      if (event.key === 'ArrowRight') target = tabs[(index + 1) % tabs.length];
      if (event.key === 'Home') target = tabs[0];
      if (event.key === 'End') target = tabs[tabs.length - 1];
      if (!target) return;
      event.preventDefault();
      target.click();
      target.focus();
    });
  }

  async function loadSongs() {
    retry.hidden = true;
    status.textContent = '正在整理歌曲…';
    try {
      const catalog = await api('GET', '/api/song-library');
      songs = catalog.songs;
      authors = { connor: catalog.authors.connor || '另一位 AI', aion: catalog.authors.aion || 'AI' };
      for (const tab of tabs) tab.textContent = authors[tab.dataset.author];
      showAuthor(tabs.find(tab => songs.some(song => song.author === tab.dataset.author)) || tabs[0]);
      tablist.hidden = false;
    } catch (_) {
      notice.hidden = false;
      status.textContent = '暂时打不开拾音集，请稍后重试。';
      retry.hidden = false;
    }
  }

  document.getElementById('songBack').addEventListener('click', event => {
    if (window.parent === window) return;
    event.preventDefault();
    navigateSubPageBack();
  });
  window.onAionSubPageVisibilityChanged = visible => {
    if (!visible) playing?.pause();
  };
  retry.addEventListener('click', loadSongs);
  loadSongs();
})();
