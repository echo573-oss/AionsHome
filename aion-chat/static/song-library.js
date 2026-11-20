(() => {
  const list = document.getElementById('songList');
  const count = document.getElementById('songCount');
  const notice = document.getElementById('songNotice');
  const status = document.getElementById('songStatus');
  const retry = document.getElementById('songRetry');
  const template = document.getElementById('songCard');
  const date = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric' });
  let playing = null;

  function songDownloadBridge() {
    for (const frame of new Set([window, window.parent, window.top])) {
      try {
        if (frame.AionRepairFiles?.supportsSongDownload?.()) return frame.AionRepairFiles;
      } catch (_) { /* 跳过不可访问的父窗口。 */ }
    }
    return null;
  }

  function renderSong(song, authors) {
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

  async function loadSongs() {
    retry.hidden = true;
    status.textContent = '正在整理歌曲…';
    try {
      const { songs, authors } = await api('GET', '/api/song-library');
      list.replaceChildren(...songs.map(song => renderSong(song, authors)));
      count.textContent = songs.length + ' 首';
      notice.hidden = songs.length > 0;
      if (!notice.hidden) status.textContent = '还没有保存的歌曲。下次在聊天里写好的歌，会自动收进这里。';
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
