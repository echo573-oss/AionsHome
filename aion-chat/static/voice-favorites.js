(() => {
  const $ = id => document.getElementById(id);
  const audio = $('audio'), seek = $('seek'), play = $('play');
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const endpoint = '/api/voice-favorites';
  const svg = 'http://www.w3.org/2000/svg';
  let items = [], active, frame = 0;

  const date = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'short', day:'numeric'});
  const time = seconds => {
    const n = Math.floor(Math.max(0, seconds || 0));
    return [Math.floor(n / 60), n % 60].map(x => String(x).padStart(2, '0')).join(':');
  };

  const strands = Array.from({length:24}, (_, i) => {
    const path = document.createElementNS(svg, 'path');
    path.setAttribute('fill', i === 0 ? 'url(#crest)' : 'none');
    path.setAttribute('stroke', 'url(#salt)');
    path.setAttribute('stroke-width', i === 0 ? '.8' : '.65');
    path.setAttribute('opacity', i === 0 ? '.95' : String(.19 + (i % 5) * .12));
    $('water').append(path);
    return path;
  });
  const foam = Array.from({length:32}, (_, i) => {
    const dot = document.createElementNS(svg, 'circle');
    dot.setAttribute('r', .45 + (i % 5) * .21);
    dot.setAttribute('opacity', .19 + (i % 6) * .095);
    dot.setAttribute('fill', '#dbebd7');
    $('water').append(dot);
    return dot;
  });

  // 这是跟着播放位置走的潮纹，不把没有分析过的录音画成伪波形。
  function draw(progress, motion) {
    const position = Math.max(0, Math.min(1, progress));
    const center = 720 * position;
    const raised = active && !audio.error && (audio.currentTime > 0 || !audio.paused);
    function elevation(x, i) {
      const edge = Math.max(0, Math.sin(Math.PI * x / 720)) ** .38;
      const tip = center - i * 2.7;
      const crest = raised ? 124 - i * 4.3 : 3 + i * .12;
      const dx = (x - tip) / (x < tip ? 138 - i * 2 : 25 + i * 2.6);
      const wave = Math.exp(-dx * dx);
      const trail = raised ? 17 * Math.exp(-(((x - center - 63 - i * 4) / 104) ** 2))
        * Math.sin(x * .037 - motion - i * .18) : 0;
      const ripples = Math.sin(x * .054 - i * .42 - motion) * (1.8 + i * .1);
      return 153 - edge * ((crest + 3 * Math.sin(motion + i * .17)) * wave + trail + ripples)
        + (i - 8) * .38;
    }
    strands.forEach((path, i) => {
      const d = Array.from({length:73}, (_, s) => {
        const x = s * 10, y = elevation(x, i);
        return (s ? 'L' : 'M') + x + ' ' + y.toFixed(1);
      }).join(' ');
      path.setAttribute('d', i === 0 ? d + ' L720 158 L0 158 Z' : d);
    });
    foam.forEach((dot, i) => {
      const x = Math.min(719, Math.max(1, raised ? center - 156 + i * 7.9 : i * 23.1));
      dot.setAttribute('cx', x);
      dot.setAttribute('cy', elevation(x, i % 3) - (i % 6) * 1.68);
    });
    $('needle').setAttribute('visibility', active && getDuration() ? 'visible' : 'hidden');
    $('needle').setAttribute('x1', center);
    $('needle').setAttribute('x2', center);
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
    draw(duration ? at / duration : 0, at * 3);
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
      $('recorded').textContent = date.format(new Date(item.created_at * 1000));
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
