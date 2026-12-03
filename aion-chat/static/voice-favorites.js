(() => {
  const $ = id => document.getElementById(id);
  const audio = $('audio'), seek = $('seek'), play = $('play');
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const endpoint = '/api/voice-favorites';
  const canvas = $('tide'), wave = $('wave-art'), ctx = canvas.getContext('2d');
  const needle = $('needle');
  let items = [], active, frame = 0;

  const date = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'short', day:'numeric'});
  const time = seconds => {
    const n = Math.floor(Math.max(0, seconds || 0));
    return [Math.floor(n / 60), n % 60].map(x => String(x).padStart(2, '0')).join(':');
  };

  // 图层坐标来自透明原画：把浪尖锚到游标，按细条错相呼吸，保留盐粒和薄膜的原有光泽。
  function draw(at, duration) {
    const position = duration ? Math.min(1, at / duration) : 0;
    needle.hidden = !duration;
    needle.style.left = (position * 100).toFixed(3) + '%';
    if (!ctx || !wave.complete || !wave.naturalWidth) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.round(canvas.clientWidth * dpr), h = Math.round(canvas.clientHeight * dpr);
    if (!w || !h) return;
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    ctx.clearRect(0, 0, w, h);
    const base = h * .89;
    ctx.globalAlpha = .46;
    ctx.drawImage(wave, 72, 525, 2020, 45, 0, base - 4 * dpr, w, 8 * dpr);
    if (!duration) return;
    const still = reduced.matches;
    const amount = still ? (at > 0 && at < duration ? .95 : 0)
      : Math.min(1, at / .68, Math.max(0, (duration - at) / .72));
    if (amount < .02) return;
    const width = Math.max(w * .96, 385 * dpr);
    const left = position * w - width * .523;
    const height = Math.min(h * .91, width * .252);
    const phase = still ? 0 : at * 3.15;
    const strips = 28;
    ctx.globalAlpha = .9 * Math.min(1, amount * 1.9);
    for (let i = 0; i < strips; i++) {
      const start = i / strips;
      const dx = left + width * start;
      const dw = width / strips;
      if (dx + dw < 0 || dx > w) continue;
      const flutter = still ? 0 : .045 * Math.sin(phase - start * 12)
        + .018 * Math.sin(phase * 1.6 + start * 22);
      const rise = height * amount * (1 + flutter) + (1 - amount) * 4 * dpr;
      ctx.drawImage(wave, 72 + start * 2020, 198, 2020 / strips + 1, 380,
        dx, base - rise * .916, dw + .65, rise);
    }
    ctx.globalAlpha = 1;
  }

  function getDuration() {
    if (!active || audio.error || audio.readyState === 0) return 0;
    return Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : active.duration || 0;
  }

  function sync() {
    const duration = getDuration();
    const at = audio.currentTime || 0;
    seek.disabled = !duration;
    $('mark').disabled = !duration;
    seek.max = duration || 1;
    seek.value = Math.min(duration, at);
    seek.setAttribute('aria-valuetext', time(at) + ' / ' + (duration ? time(duration) : '未知时长'));
    $('elapsed').textContent = time(at);
    $('duration').textContent = duration ? time(duration) : '—';
    const playing = !audio.paused && !audio.ended;
    play.textContent = playing ? 'Ⅱ' : '▶';
    play.setAttribute('aria-label', playing ? '暂停' : '播放');
    draw(at, duration);
    for (const button of $('marks').children) {
      if (Math.abs(Number(button.dataset.seconds) - at) < .35) button.setAttribute('aria-current', 'time');
      else button.removeAttribute('aria-current');
    }
  }

  let lastPaint = 0;
  function tick(now = performance.now()) {
    if (now - lastPaint >= 32) {
      lastPaint = now;
      sync();
    }
    frame = !audio.paused && !reduced.matches ? requestAnimationFrame(tick) : 0;
  }

  async function api(suffix = '', options) {
    const response = await fetch(endpoint + suffix, options);
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '操作没有完成，请稍后再试');
    return data;
  }

  function renderMarks() {
    $('marks').replaceChildren();
    for (const at of active.marks) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = time(at);
      button.dataset.seconds = at;
      button.setAttribute('aria-label', '跳到 ' + at + ' 秒');
      button.onclick = () => {
        const duration = getDuration();
        if (!duration) return;
        audio.currentTime = Math.min(at, duration);
        startPlayback();
      };
      $('marks').append(button);
    }
  }

  function renderList() {
    const list = $('list'), q = $('search').value.trim().toLowerCase();
    $('count').textContent = items.length + ' 段';
    list.replaceChildren();
    const filtered = items.filter(item => [item.speaker, item.transcript].some(value => value.toLowerCase().includes(q)));
    $('no-results').hidden = !q || !!filtered.length;
    for (const item of filtered) {
      const li = document.createElement('li'), button = document.createElement('button');
      const excerpt = document.createElement('span'), meta = document.createElement('small');
      button.type = 'button';
      if (item === active) button.setAttribute('aria-current', 'true');
      const line = item.transcript.replace(/\s+/g, ' ');
      excerpt.textContent = line ? line.slice(0, 32) + (line.length > 32 ? '…' : '') : '一段语音';
      meta.textContent = item.speaker + ' · ' + date.format(new Date(item.created_at * 1000));
      button.append(excerpt, meta);
      button.onclick = () => select(item, true);
      li.append(button);
      list.append(li);
    }
  }

  function select(item, navigate = false) {
    if (item === active && navigate) return;
    audio.pause();
    active = item;
    $('empty').hidden = !!item;
    $('current').hidden = $('controls').hidden = !item;
    $('notice').textContent = '';
    if (item) {
      if (navigate) history.replaceState(null, '', '#' + item.id);
      $('speaker').textContent = item.speaker;
      const title = item.transcript.split(/[。！？\r\n]/u)[0].trim();
      $('excerpt').textContent = title ? title.slice(0, 24) + (title.length > 24 ? '…' : '') : '一段语音';
      $('source').href = item.source_url;
      $('transcript').textContent = item.transcript;
      $('text-block').hidden = !item.transcript;
      play.disabled = false;
      audio.src = item.audio_url;
      audio.playbackRate = Number($('speed').value);
      renderMarks();
    } else {
      audio.removeAttribute('src');
      audio.load();
    }
    sync();
    renderList();
  }

  function startPlayback() {
    $('notice').textContent = '';
    audio.play().catch(error => {
      if (error.name !== 'AbortError') $('notice').textContent = '暂时无法播放这段语音。';
    });
  }

  play.onclick = () => { if (audio.paused) startPlayback(); else audio.pause(); };
  seek.oninput = () => { audio.currentTime = Number(seek.value); sync(); };
  $('speed').onchange = () => { audio.playbackRate = Number($('speed').value); };
  $('search').oninput = renderList;
  $('mark').onclick = async () => {
    const item = active;
    try {
      const data = await api('/' + item.id + '/marks', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({seconds:audio.currentTime}),
      });
      item.marks = data.marks;
      if (item === active) renderMarks();
    } catch (error) { $('notice').textContent = error.message; }
  };
  $('remove').onclick = async () => {
    const item = active;
    if (!window.confirm('移除这段收藏？聊天里的原语音不会被删除。')) return;
    audio.pause();
    try {
      await api('/' + item.id, {method:'DELETE'});
      items = items.filter(entry => entry !== item);
      if (active === item) {
        history.replaceState(null, '', window.location.pathname);
        select(items[0]);
      } else renderList();
    } catch (error) { $('notice').textContent = error.message; }
  };

  wave.addEventListener('load', sync);
  new ResizeObserver(sync).observe(canvas);
  reduced.addEventListener('change', sync);
  audio.addEventListener('playing', () => { if (!frame) tick(); });
  for (const event of ['loadedmetadata','timeupdate','durationchange','seeking','pause','ended','emptied']) {
    audio.addEventListener(event, sync);
  }
  audio.addEventListener('error', () => {
    if (!active) return;
    $('notice').textContent = '这段语音暂时无法播放，你仍可以回到原对话。';
    sync();
  });
  window.addEventListener('hashchange', () => {
    const item = items.find(entry => '#' + entry.id === window.location.hash);
    if (item && item !== active) select(item);
  });
  api().then(data => {
    items = data.items;
    select(items.find(item => '#' + item.id === window.location.hash) || items[0]);
  }).catch(() => {
    $('notice').textContent = '暂时读不到语音收藏，请稍后刷新。';
    sync();
  });
})();
