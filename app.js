(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const tg = window.Telegram && window.Telegram.WebApp;
  const wsUrl = 'wss://syncview-bot.onrender.com';
  const botUsername = 'SyncViewBot';
  const params = new URLSearchParams(location.search);

  // User from Telegram WebApp
  const tgUser = tg && tg.initDataUnsafe && tg.initDataUnsafe.user;
  const userName = (tgUser && (tgUser.first_name + (tgUser.last_name ? ' ' + tgUser.last_name : ''))) ||
    `Гость-${Math.floor(1000 + Math.random() * 9000)}`;

  if (tg) {
    try {
      tg.ready();
      tg.expand();
      if (tg.enableClosingConfirmation) tg.enableClosingConfirmation();
      if (tg.setHeaderColor) tg.setHeaderColor('#20060c');
      if (tg.setBackgroundColor) tg.setBackgroundColor('#0e0407');
    } catch (_) {}
  }

  // App State
  const state = {
    room: params.get('room') || '',
    video: params.get('video') || '',
    platform: params.get('platform') || '',
    start: Math.max(0, Number(params.get('start')) || 0),
    name: userName,
    ws: null,
    player: null,
    playerReady: false,
    playing: false,
    position: 0,
    duration: 0,
    seeking: false,
    suppressUntil: 0,
    lastRemoteTime: 0,
    lastStateSentAt: 0,
    lastPingAt: 0,
    reconnectTimer: null,
    reconnectAttempts: 0,
    closing: false,
    theme: localStorage.getItem('syncview_theme') || 'togetherly',
    chatVisible: true,
    audioUnlocked: false,
    participants: 1
  };

  // Expose for debugging if on localhost
  if (['localhost', '127.0.0.1'].includes(location.hostname)) {
    window.__syncState = state;
  }

  // Toast UI
  function toast(message) {
    const el = $('toast');
    if (!el) return;
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove('show'), 3200);
  }

  function formatTime(seconds) {
    const val = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(val / 3600);
    const m = Math.floor(val / 60) % 60;
    const s = val % 60;
    return h > 0
      ? `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
      : `${m}:${String(s).padStart(2, '0')}`;
  }

  function parseTimeSeconds(raw) {
    if (!raw) return 0;
    const str = String(raw).trim().toLowerCase();
    if (/^\d+$/.test(str)) return Number(str);
    const colonMatch = str.split(':');
    if (colonMatch.length === 2) return Number(colonMatch[0]) * 60 + Number(colonMatch[1]);
    if (colonMatch.length === 3) return Number(colonMatch[0]) * 3600 + Number(colonMatch[1]) * 60 + Number(colonMatch[2]);
    let total = 0;
    const h = str.match(/(\d+)h/);
    const m = str.match(/(\d+)m/);
    const s = str.match(/(\d+)s/);
    if (h) total += Number(h[1]) * 3600;
    if (m) total += Number(m[1]) * 60;
    if (s) total += Number(s[1]);
    return total;
  }

  // Robust URL Parser supporting VK Video, YouTube, Rutube, Direct
  function parseVideoUrl(raw) {
    if (!raw) return null;
    const str = String(raw).trim();
    let url;
    try {
      url = new URL(str);
    } catch (_) {
      // Direct file path without protocol? Try prefixing https://
      try { url = new URL('https://' + str); } catch (_) { return null; }
    }
    const host = url.hostname.replace(/^www\./, '').toLowerCase();

    // YouTube: youtu.be, youtube.com, m.youtube.com, music.youtube.com
    if (['youtu.be', 'youtube.com', 'm.youtube.com', 'music.youtube.com'].includes(host)) {
      let vid = '';
      if (host === 'youtu.be') {
        vid = url.pathname.split('/').filter(Boolean)[0] || '';
      } else if (url.searchParams.get('v')) {
        vid = url.searchParams.get('v');
      } else {
        const parts = url.pathname.split('/').filter(Boolean);
        if (['shorts', 'embed', 'live'].includes(parts[0])) vid = parts[1] || '';
      }
      if (!vid || !/^[A-Za-z0-9_-]{6,20}$/.test(vid)) return null;

      const rawTime = url.searchParams.get('t') || url.searchParams.get('start') || '';
      const start = parseTimeSeconds(rawTime);
      return {
        url: `https://www.youtube.com/watch?v=${vid}`,
        platform: 'youtube',
        start_time: start
      };
    }

    // VK Video: vk.com, m.vk.com, vkvideo.ru, m.vkvideo.ru
    if (['vk.com', 'm.vk.com', 'vkvideo.ru', 'm.vkvideo.ru'].includes(host)) {
      const full = url.pathname + url.search;
      const match = full.match(/(?:video|clip)(-?\d+_\d+)/);
      if (!match) return null;
      const rawTime = url.searchParams.get('t') || '';
      const start = parseTimeSeconds(rawTime);
      return {
        url: `https://vk.com/video${match[1]}`,
        platform: 'vk',
        start_time: start
      };
    }

    // Rutube: rutube.ru, rutube.com
    if (['rutube.ru', 'rutube.com'].includes(host)) {
      const match = url.pathname.match(/\/(?:video|shorts|play\/embed)\/([a-fA-F0-9-]{8,})/);
      if (!match) return null;
      const rawTime = url.searchParams.get('t') || '';
      const start = parseTimeSeconds(rawTime);
      return {
        url: `https://rutube.ru/video/${match[1]}/`,
        platform: 'rutube',
        start_time: start
      };
    }

    // Direct MP4 / WEBM / M4V / MOV
    if (/\.(mp4|m4v|webm|mov)(\?|$)/i.test(url.pathname)) {
      const rawTime = url.searchParams.get('t') || '';
      const start = parseTimeSeconds(rawTime);
      return {
        url: url.href,
        platform: 'direct',
        start_time: start
      };
    }

    return null;
  }

  // Room key helpers. One canonical form everywhere: "mxerauqd_yo31".
  function normalizeRoomKey(raw) {
    const key = String(raw || '')
      .trim()
      .replace(/^roomid_/, '')
      .replace(/^room_/, '')
      .replace(/^room_/, '')
      .replace(/[^A-Za-z0-9_-]/g, '')
      .slice(0, 32);
    return key;
  }

  function decodeStartParam(raw) {
    try {
      const b64 = String(raw || '').replace(/-/g, '+').replace(/_/g, '/');
      if (!b64) return null;
      const bin = atob(b64 + '='.repeat((4 - b64.length % 4) % 4));
      const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
      const obj = JSON.parse(new TextDecoder().decode(bytes));
      if (obj && typeof obj.r === 'string' && /^[A-Za-z0-9_-]{1,32}$/.test(obj.r)) return obj;
    } catch (_) {}
    return null;
  }

  function generateRoomKey() {
    return Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
  }

  // Participants & Connection UI
  function updateParticipantsUI(count) {
    const num = Number(count) || 1;
    state.participants = num;
    const txt = num === 1 ? 'вы один' : `${num} участн.`;
    const fullTxt = num === 1 ? 'Вы один' : `${num} участника`;

    if ($('participantsText')) $('participantsText').textContent = fullTxt;
    if ($('chatCountBadge')) $('chatCountBadge').textContent = txt;
  }

  function setConnectionStatus(connected) {
    const dot = $('statusDot');
    if (dot) dot.classList.toggle('ok', !!connected);
  }

  // Theme & Background
  function setTheme(themeName) {
    document.body.className = `bg-${themeName}`;
    localStorage.setItem('syncview_theme', themeName);
    state.theme = themeName;
    document.querySelectorAll('.theme-choice').forEach(el => {
      el.classList.toggle('active', el.dataset.theme === themeName);
    });
  }

  // Snow Particles Animation on Canvas
  function initSnow() {
    const canvas = $('snowCanvas');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    let width = (canvas.width = window.innerWidth);
    let height = (canvas.height = window.innerHeight);

    window.addEventListener('resize', () => {
      width = canvas.width = window.innerWidth;
      height = canvas.height = window.innerHeight;
    });

    const flakes = Array.from({length: 42}, () => ({
      x: Math.random() * width,
      y: Math.random() * height,
      r: Math.random() * 2.2 + 0.8,
      speed: Math.random() * 0.7 + 0.3,
      sway: Math.random() * 0.02,
      phase: Math.random() * Math.PI * 2,
      opacity: Math.random() * 0.55 + 0.25
    }));

    function frame() {
      ctx.clearRect(0, 0, width, height);
      for (const f of flakes) {
        f.y += f.speed;
        f.phase += f.sway;
        f.x += Math.sin(f.phase) * 0.45;
        if (f.y > height + 5) {
          f.y = -5;
          f.x = Math.random() * width;
        }
        ctx.beginPath();
        ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(255, 255, 255, ${f.opacity})`;
        ctx.fill();
      }
      requestAnimationFrame(frame);
    }
    frame();
  }

  // Audio / Video Interaction Unlock
  function unlockAudioPlayback() {
    if (state.audioUnlocked) return;
    state.audioUnlocked = true;
    try {
      const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === 'suspended') audioCtx.resume();
    } catch (_) {}
  }

  // Player Lifecycle & Controls
  async function loadVideo(url, platform, startTime = 0, autoPlay = false) {
    unlockAudioPlayback();
    const mount = $('playerMount');
    if (!mount) return;

    state.video = url;
    state.platform = platform;
    state.start = Number(startTime) || 0;
    state.position = state.start;
    state.playerReady = false;

    // Destroy previous adapter if existing
    if (state.player && typeof state.player.destroy === 'function') {
      try { state.player.destroy(); } catch (_) {}
    }
    mount.replaceChildren();

    // Update Stage Overlay Label
    const overlay = $('stageOverlay');
    const overlayLabel = $('overlayLabel');
    const overlaySub = $('overlaySub');
    if (overlayLabel) overlayLabel.textContent = 'Загружаем плеер...';
    if (overlaySub) overlaySub.textContent = url;
    if (overlay) overlay.classList.remove('hidden');

    try {
      state.player = await SyncViewPlayers.create({
        container: mount,
        videoUrl: url,
        url: url,
        platform: platform,
        start: state.start,
        startTime: state.start,
        onReady: () => {
          state.playerReady = true;
          state.duration = state.player.getDuration();
          updateTimelineUI();
          if (overlay) overlay.classList.add('hidden');

          if (autoPlay) {
            playCurrentVideo(true);
          } else {
            setPlayingStateUI(false);
          }
        },
        onTime: (pos, dur) => {
          if (!state.seeking) {
            state.position = Number(pos) || 0;
            if (Number(dur) > 0) state.duration = Number(dur);
            updateTimelineUI();
          }
        },
        onUserState: (s) => {
          if (Date.now() < state.suppressUntil) return;
          const isPlaying = !!s.playing;
          state.playing = isPlaying;
          setPlayingStateUI(isPlaying);
          sendStateUpdate(isPlaying, s.position !== undefined ? s.position : state.position);
        },
        onError: (err) => {
          console.error('[SyncView Player Error]', err);
          toast(err && err.message ? err.message : 'Ошибка загрузки видео');
          if (overlay) overlay.classList.remove('hidden');
          if (overlayLabel) overlayLabel.textContent = 'Нажмите, чтобы включить';
        }
      });
    } catch (error) {
      console.error('[SyncView Create Error]', error);
      toast(error && error.message ? error.message : 'Не удалось открыть плеер');
      if (overlayLabel) overlayLabel.textContent = 'Ошибка загрузки';
    }
  }

  async function playCurrentVideo(fromUser = false) {
    unlockAudioPlayback();
    if (!state.player) return;
    try {
      await state.player.play();
      state.playing = true;
      setPlayingStateUI(true);
      if (fromUser) {
        sendStateUpdate(true, state.position);
      }
    } catch (err) {
      console.warn('Playback blocked by browser policy:', err);
      toast('Нажмите на видео или кнопку ещё раз для запуска звука');
      setPlayingStateUI(false);
    }
  }

  async function pauseCurrentVideo(fromUser = false) {
    if (!state.player) return;
    try {
      await state.player.pause();
      state.playing = false;
      setPlayingStateUI(false);
      if (fromUser) {
        sendStateUpdate(false, state.position);
      }
    } catch (_) {}
  }

  function togglePlayPause() {
    unlockAudioPlayback();
    if (!state.player || !state.playerReady) {
      // If user provided a link in the input, activate it directly!
      const raw = $('videoUrlInput').value.trim();
      if (raw) {
        handleUserSubmitVideo(raw, true);
        return;
      }
      toast('Вставьте ссылку на видео');
      return;
    }
    if (state.playing) {
      pauseCurrentVideo(true);
    } else {
      playCurrentVideo(true);
    }
  }

  function setPlayingStateUI(isPlaying) {
    const btn = $('mainPlayBtn');
    const icon = $('playIcon');
    const label = $('playLabel');
    if (!btn || !icon || !label) return;

    if (isPlaying) {
      btn.classList.add('playing');
      icon.textContent = '⏸';
      label.textContent = 'Пауза';
    } else {
      btn.classList.remove('playing');
      icon.textContent = '▶';
      label.textContent = 'Включить';
    }
  }

  function updateTimelineUI() {
    const cur = $('timeCurrent');
    const dur = $('timeDuration');
    const bar = $('seekBar');
    if (cur) cur.textContent = formatTime(state.position);
    if (dur) dur.textContent = formatTime(state.duration);
    if (bar && state.duration > 0 && !state.seeking) {
      const val = Math.min(1000, Math.max(0, Math.round((state.position / state.duration) * 1000)));
      bar.value = val;
    }
  }

  // Fullscreen Management
  function toggleFullscreen() {
    const stage = $('stageCard');
    if (!stage) return;

    const isFull = stage.classList.contains('fullscreen-active') || !!document.fullscreenElement;
    if (isFull) {
      exitFullscreen();
    } else {
      enterFullscreen();
    }
  }

  async function enterFullscreen() {
    const stage = $('stageCard');
    if (!stage) return;

    stage.classList.add('fullscreen-active');
    try {
      if (stage.requestFullscreen) await stage.requestFullscreen();
      else if (stage.webkitRequestFullscreen) stage.webkitRequestFullscreen();
    } catch (_) {}
  }

  async function exitFullscreen() {
    const stage = $('stageCard');
    if (stage) stage.classList.remove('fullscreen-active');
    try {
      if (document.exitFullscreen) await document.exitFullscreen();
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
    } catch (_) {}
  }

  document.addEventListener('fullscreenchange', () => {
    const stage = $('stageCard');
    if (!stage) return;
    if (!document.fullscreenElement) {
      stage.classList.remove('fullscreen-active');
    }
  });

  // WebSocket Sync Protocol
  function connectWebSocket(roomId) {
    if (state.ws) {
      state.closing = true;
      try { state.ws.close(); } catch (_) {}
    }
    state.closing = false;
    setConnectionStatus(false);

    try {
      state.ws = new WebSocket(wsUrl);
    } catch (err) {
      console.error('WS Connect error:', err);
      scheduleReconnect();
      return;
    }

    state.ws.onopen = () => {
      state.reconnectAttempts = 0;
      setConnectionStatus(true);
      state.ws.send(JSON.stringify({
        type: 'join',
        room_id: roomId,
        name: state.name,
        video_url: state.video,
        platform: state.platform,
        start_time: state.start
      }));
    };

    state.ws.onmessage = event => {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch (_) {
        return;
      }
      handleIncomingWsMessage(data);
    };

    state.ws.onclose = () => {
      setConnectionStatus(false);
      scheduleReconnect();
    };

    state.ws.onerror = () => {
      setConnectionStatus(false);
    };
  }

  function scheduleReconnect() {
    if (state.closing || !state.room) return;
    clearTimeout(state.reconnectTimer);
    state.reconnectAttempts++;
    const delay = Math.min(25000, 1000 * Math.pow(1.8, state.reconnectAttempts));
    state.reconnectTimer = setTimeout(() => connectWebSocket(state.room), delay);
  }

  function sendStateUpdate(isPlaying, position) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    state.lastStateSentAt = Date.now();
    state.ws.send(JSON.stringify({
      type: 'update_state',
      state: {
        is_playing: !!isPlaying,
        current_time: Number(position) || 0
      }
    }));
  }

  function handleIncomingWsMessage(msg) {
    const kind = msg.type;

    if (kind === 'init') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants);
      const remoteState = msg.state || {};

      if (remoteState.video_url && remoteState.video_url !== state.video) {
        state.video = remoteState.video_url;
        state.platform = remoteState.platform || state.platform;
        state.start = Number(remoteState.current_time) || 0;
        $('videoUrlInput').value = state.video;
        toggleClearUrlBtn();
        loadVideo(state.video, state.platform, state.start, !!remoteState.is_playing);
      } else if (remoteState.video_url) {
        applyRemotePlayback(remoteState, true);
      }

      if (Array.isArray(msg.messages)) {
        renderChatMessages(msg.messages);
      }
    } else if (kind === 'state_updated') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants);
      applyRemotePlayback(msg.state, false);
    } else if (kind === 'video_changed') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants);
      const v = msg.video || {};
      if (v.url && v.platform) {
        state.video = v.url;
        state.platform = v.platform;
        state.start = Number(v.start_time) || 0;
        $('videoUrlInput').value = state.video;
        toggleClearUrlBtn();
        toast(`${msg.changed_by || 'Кто-то'} сменил видео`);
        loadVideo(v.url, v.platform, state.start, !!v.auto_play);
      }
    } else if (kind === 'user_joined') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants);
      if (msg.name !== state.name) {
        appendChatSystem(`${msg.name} вошёл в комнату`);
        toast(`${msg.name} вошёл в комнату`);
      }
    } else if (kind === 'user_left') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants);
      appendChatSystem(`${msg.name} вышел`);
    } else if (kind === 'new_message') {
      const item = msg.message || {};
      appendChatMessage(item.text, item.author || msg.author, false, item.time);
    } else if (kind === 'pong') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants);
    } else if (kind === 'error') {
      if (msg.message === 'permission_denied') {
        toast('Только создатель комнаты может менять видео');
      } else {
        toast(`Ошибка сервера: ${msg.message}`);
      }
    }
  }

  function applyRemotePlayback(remote, force) {
    if (!remote || !state.player || !state.playerReady) return;
    const targetPos = Number(remote.current_time) || 0;
    const shouldPlay = !!remote.is_playing;
    const delta = Math.abs(state.position - targetPos);

    // Плавная синхронизация: если рассинхрон > 3 сек — резкий скачок, иначе игнорируем (ждём следующего обновления)
    if (force || delta > 3.0) {
      state.suppressUntil = Date.now() + 1500;
      state.player.seek(targetPos);
      state.position = targetPos;
      updateTimelineUI();
      toast('Синхронизация с комнатой');
    }

    if (shouldPlay !== state.playing) {
      // Синхронизация Play/Pause всегда немедленная
      state.suppressUntil = Date.now() + 1000;
      if (shouldPlay) {
        playCurrentVideo(false);
      } else {
        pauseCurrentVideo(false);
      }
    }
  }

  // Chat Rendering
  function renderChatMessages(messages) {
    const list = $('chatList');
    if (!list) return;
    list.replaceChildren();
    if (!messages.length) {
      list.innerHTML = `<div class="chat-empty" id="chatEmpty">Здесь пока пусто.<br>Напишите первым или пригласите друга.</div>`;
      return;
    }
    for (const m of messages) {
      appendChatMessage(m.text, m.author, m.author === state.name, m.time);
    }
  }

  function appendChatMessage(text, author, mine, time) {
    const list = $('chatList');
    if (!list) return;
    const empty = $('chatEmpty');
    if (empty) empty.remove();

    const bubble = document.createElement('div');
    bubble.className = `chat-bubble ${mine ? 'mine' : 'other'}`;

    if (!mine) {
      const authorSpan = document.createElement('span');
      authorSpan.className = 'author';
      authorSpan.textContent = author;
      bubble.appendChild(authorSpan);
    }

    const textNode = document.createElement('div');
    textNode.textContent = text;
    bubble.appendChild(textNode);

    const timeSpan = document.createElement('span');
    timeSpan.className = 'timestamp';
    timeSpan.textContent = time || new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    bubble.appendChild(timeSpan);

    list.appendChild(bubble);
    list.scrollTop = list.scrollHeight;
  }

  function appendChatSystem(text) {
    const list = $('chatList');
    if (!list) return;
    const empty = $('chatEmpty');
    if (empty) empty.remove();

    const sys = document.createElement('div');
    sys.className = 'chat-system';
    sys.textContent = text;
    list.appendChild(sys);
    list.scrollTop = list.scrollHeight;
  }

  function handleSendChatMessage() {
    const inp = $('chatTextInput');
    if (!inp) return;
    const text = inp.value.trim();
    if (!text) return;
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      toast('Нет соединения с комнатой');
      return;
    }
    const time = new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
    appendChatMessage(text, state.name, true, time);
    state.ws.send(JSON.stringify({
      type: 'chat_message',
      message: {text, time}
    }));
    inp.value = '';
  }

  // Handle Video URL Change from User
  function handleUserSubmitVideo(rawUrl, autoPlay = true) {
    const parsed = parseVideoUrl(rawUrl);
    if (!parsed) {
      toast('Поддерживаются VK Video, YouTube, Rutube и прямые MP4');
      return;
    }

    if (!state.room) {
      // Create a new room key on the fly (one canonical form, no "room_" prefix)
      state.room = generateRoomKey();
      if ($('roomLabel')) $('roomLabel').textContent = `Комната #${state.room.slice(-5)}`;
      connectWebSocket(state.room);
    }

    // Load local player
    loadVideo(parsed.url, parsed.platform, parsed.start_time || 0, autoPlay);

    // Notify room if connected
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify({
        type: 'change_video',
        video: {
          url: parsed.url,
          platform: parsed.platform,
          start_time: parsed.start_time || 0,
          auto_play: autoPlay
        }
      }));
    }
  }

  function setPickerTab(tab) {
    ['search', 'allSearch', 'link'].forEach(name => {
      const active = name === tab;
      $(name + 'Tab').classList.toggle('active', active);
      $(name + 'Panel').hidden = !active;
    });
  }

  async function searchEverywhere() {
    const query = $('allSearchInput').value.trim();
    if (!query) { toast('Напиши название видео'); return; }
    const selected = [...document.querySelectorAll('.search-source-option:checked')].map(el => el.value);
    const provider = $('searchAllSources').checked ? ['youtube','vk','rutube','dailymotion','vimeo'] : selected;
    if (!provider.length) { toast('Выбери хотя бы одну платформу'); return; }
    const results = $('allSearchResults');
    const button = $('allSearchBtn');
    button.disabled = true; button.textContent = 'Ищем…';
    results.innerHTML = '<div class="search-empty">Ищем на выбранных платформах…</div>';
    try {
      const platforms = provider;
      results.replaceChildren();
      if (platforms.includes('youtube')) {
        const response = await fetch(`/api/search?q=${encodeURIComponent(query)}`, {headers: {'Accept':'application/json'}});
        if (!response.ok) throw new Error('Поиск YouTube временно недоступен.');
        const data = await response.json();
        (data.results || []).forEach(item => {
          const card = document.createElement('button'); card.type = 'button'; card.className = 'search-result';
          const img = document.createElement('img'); img.src = item.thumbnail || ''; img.alt = ''; img.loading = 'lazy';
          const copy = document.createElement('span'); copy.className = 'search-result-copy';
          const title = document.createElement('span'); title.className = 'search-result-title'; title.textContent = item.title || 'Видео';
          const meta = document.createElement('span'); meta.className = 'search-result-meta'; meta.textContent = `YouTube · ${[item.channel, item.duration].filter(Boolean).join(' · ')}`;
          copy.append(title, meta); card.append(img, copy);
          card.addEventListener('click', () => {
            const url = `https://www.youtube.com/watch?v=${encodeURIComponent(item.id)}`;
            $('videoUrlInput').value = url; toggleClearUrlBtn(); handleUserSubmitVideo(url, true);
          });
          results.append(card);
        });
      }
      const external = {
        vk: {name:'VK Видео', url:`https://vk.com/video?q=${encodeURIComponent(query)}`},
        rutube: {name:'Rutube', url:`https://rutube.ru/search/?query=${encodeURIComponent(query)}`},
        dailymotion: {name:'Dailymotion', url:`https://www.dailymotion.com/search/${encodeURIComponent(query)}/videos`},
        vimeo: {name:'Vimeo', url:`https://vimeo.com/search?q=${encodeURIComponent(query)}`}
      };
      Object.keys(external).filter(key => platforms.includes(key)).forEach(key => {
        const item = external[key];
        const card = document.createElement('button'); card.type = 'button'; card.className = 'search-result';
        const img = document.createElement('img'); img.src = key === 'vk' ? 'https://vk.com/images/video/thumb_placeholder.png' : 'https://rutube.ru/static/img/logo.png'; img.alt = item.name;
        const copy = document.createElement('span'); copy.className = 'search-result-copy';
        const title = document.createElement('span'); title.className = 'search-result-title'; title.textContent = `Искать «${query}» на ${item.name}`;
        const meta = document.createElement('span'); meta.className = 'search-result-meta'; meta.textContent = 'Откроется поиск платформы; найденное видео можно добавить по ссылке';
        copy.append(title, meta); card.append(img, copy); card.addEventListener('click', () => window.open(item.url, '_blank', 'noopener'));
        results.append(card);
      });
      if (!results.children.length) results.innerHTML = '<div class="search-empty">Ничего не найдено. Попробуй другое название.</div>';
    } catch (error) {
      results.innerHTML = ''; const msg = document.createElement('div'); msg.className = 'search-empty'; msg.textContent = error.message || 'Ошибка поиска'; results.append(msg);
    } finally { button.disabled = false; button.textContent = 'Найти'; }
  }

  async function searchVideos() {
    const query = $('videoSearchInput').value.trim();
    if (!query) { toast('Напиши, что ищем'); return; }
    const results = $('videoSearchResults');
    const button = $('videoSearchBtn');
    button.disabled = true;
    button.textContent = 'Ищем…';
    results.innerHTML = '<div class="search-empty">Ищем видео…</div>';
    try {
      const endpoint = `/api/search?q=${encodeURIComponent(query)}`;
      const response = await fetch(endpoint, {headers: {'Accept': 'application/json'}});
      if (!response.ok) throw new Error('Поиск временно недоступен. Попробуй вставить ссылку.');
      const data = await response.json();
      if (!Array.isArray(data.results) || !data.results.length) {
        results.innerHTML = '<div class="search-empty">Ничего не найдено. Попробуй другой запрос.</div>';
        return;
      }
      results.replaceChildren();
      data.results.forEach(item => {
        const card = document.createElement('button');
        card.type = 'button'; card.className = 'search-result';
        const thumb = document.createElement('img'); thumb.src = item.thumbnail || ''; thumb.alt = ''; thumb.loading = 'lazy';
        const copy = document.createElement('span'); copy.className = 'search-result-copy';
        const title = document.createElement('span'); title.className = 'search-result-title'; title.textContent = item.title || 'Видео';
        const meta = document.createElement('span'); meta.className = 'search-result-meta'; meta.textContent = [item.channel, item.duration].filter(Boolean).join(' · ');
        copy.append(title, meta); card.append(thumb, copy);
        card.addEventListener('click', () => {
          const url = `https://www.youtube.com/watch?v=${encodeURIComponent(item.id)}`;
          $('videoUrlInput').value = url;
          toggleClearUrlBtn();
          handleUserSubmitVideo(url, true);
        });
        results.append(card);
      });
    } catch (error) {
      results.innerHTML = '';
      const message = document.createElement('div'); message.className = 'search-empty'; message.textContent = error.message || 'Ошибка поиска'; results.append(message);
    } finally {
      button.disabled = false;
      button.textContent = 'Найти';
    }
  }

  function toggleClearUrlBtn() {
    const inp = $('videoUrlInput');
    const btn = $('clearUrlBtn');
    if (inp && btn) {
      btn.classList.toggle('show', inp.value.length > 0);
    }
  }

  // Invite link generation
  // Telegram allows at most 64 chars of [A-Za-z0-9_-] in a start payload.
  // Mini App room keys look like "room_mxerauqd_yo31", so strip the leading
  // "room_" and tag the payload once with "roomid_".
  function buildInvitePayload(roomKey) {
    const key = String(roomKey || 'main').trim().replace(/^room_/, '');
    const safe = key.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 32);
    return 'roomid_' + (safe || 'main');
  }

  function buildInviteLink() {
    return `https://t.me/${botUsername}?start=${buildInvitePayload(state.room)}`;
  }

  async function copyInviteLink() {
    const link = buildInviteLink();
    let success = false;
    try {
      await navigator.clipboard.writeText(link);
      success = true;
    } catch (_) {
      const area = document.createElement('textarea');
      area.value = link;
      document.body.appendChild(area);
      area.select();
      success = document.execCommand('copy');
      area.remove();
    }
    if (success) {
      toast('Ссылка на комнату скопирована!');
    } else {
      prompt('Скопируйте ссылку на комнату:', link);
    }
  }

  // Setup Event Listeners
  function attachListeners() {
    // Top Bar & Menu
    $('menuBtn').addEventListener('click', () => {
      $('menuModal').classList.add('open');
      if ($('modalUserName')) $('modalUserName').textContent = state.name;
      if ($('modalAvatar')) $('modalAvatar').textContent = state.name.slice(0, 1).toUpperCase();
    });
    $('modalCloseBtn').addEventListener('click', () => $('menuModal').classList.remove('open'));
    $('menuModal').addEventListener('click', e => {
      if (e.target === $('menuModal')) $('menuModal').classList.remove('open');
    });

    // Theme selector
    document.querySelectorAll('.theme-choice').forEach(choice => {
      choice.addEventListener('click', () => setTheme(choice.dataset.theme));
    });

    // Invite Buttons
    $('inviteBtn').addEventListener('click', copyInviteLink);
    $('modalInviteBtn').addEventListener('click', copyInviteLink);

    // Search / link picker
    $('searchTab').addEventListener('click', () => setPickerTab('search'));
    $('allSearchTab').addEventListener('click', () => setPickerTab('allSearch'));
    $('linkTab').addEventListener('click', () => setPickerTab('link'));
    $('allSearchBtn').addEventListener('click', searchEverywhere);
    $('searchAllSources').addEventListener('change', e => { document.querySelectorAll('.search-source-option').forEach(el => { el.checked = e.target.checked; }); });
    document.querySelectorAll('.search-source-option').forEach(el => el.addEventListener('change', () => { const options = [...document.querySelectorAll('.search-source-option')]; $('searchAllSources').checked = options.every(item => item.checked); }));
    $('allSearchInput').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); searchEverywhere(); } });
    $('videoSearchBtn').addEventListener('click', searchVideos);
    $('videoSearchInput').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); searchVideos(); } });

    // URL Input Bar
    const urlInput = $('videoUrlInput');
    urlInput.addEventListener('input', toggleClearUrlBtn);
    urlInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        handleUserSubmitVideo(urlInput.value, true);
      }
    });

    $('clearUrlBtn').addEventListener('click', () => {
      urlInput.value = '';
      toggleClearUrlBtn();
      urlInput.focus();
    });

    $('pasteUrlBtn').addEventListener('click', async () => {
      try {
        const clip = await navigator.clipboard.readText();
        if (clip) {
          urlInput.value = clip;
          toggleClearUrlBtn();
          handleUserSubmitVideo(clip, true);
        }
      } catch (_) {
        toast('Разрешите доступ к буферу или вставьте вручную');
      }
    });

    // Main Control Buttons
    $('mainPlayBtn').addEventListener('click', togglePlayPause);
    $('overlayPlayBtn').addEventListener('click', togglePlayPause);
    $('stageOverlay').addEventListener('click', togglePlayPause);

    // Fullscreen buttons
    $('fullscreenBtn').addEventListener('click', toggleFullscreen);
    $('videoFullscreenBadge').addEventListener('click', enterFullscreen);
    $('fullscreenExitBtn').addEventListener('click', exitFullscreen);

    // Chat Toggle button (hides/shows chat to focus on video)
    $('chatToggleBtn').addEventListener('click', () => {
      state.chatVisible = !state.chatVisible;
      $('chatCard').style.display = state.chatVisible ? 'flex' : 'none';
      $('chatToggleBtn').classList.toggle('active', state.chatVisible);
    });

    // Timeline Slider
    const seekBar = $('seekBar');
    seekBar.addEventListener('input', () => {
      if (!state.duration) return;
      const pct = Number(seekBar.value);
      const target = (pct / 1000) * state.duration;
      $('timeCurrent').textContent = formatTime(target);
    });
    seekBar.addEventListener('change', () => {
      if (!state.duration || !state.player) return;
      const pct = Number(seekBar.value);
      const target = (pct / 1000) * state.duration;
      state.seeking = true;
      state.suppressUntil = Date.now() + 1000;
      state.player.seek(target);
      state.position = target;
      state.seeking = false;
      sendStateUpdate(state.playing, target);
    });

    // Chat Form Submit
    $('chatForm').addEventListener('submit', e => {
      e.preventDefault();
      handleSendChatMessage();
    });

    // Cleanup on window close
    window.addEventListener('pagehide', () => {
      state.closing = true;
      clearTimeout(state.reconnectTimer);
      if (state.ws) {
        try { state.ws.close(); } catch (_) {}
      }
      if (state.player && typeof state.player.destroy === 'function') {
        try { state.player.destroy(); } catch (_) {}
      }
    });
  }

  // Animation Loop for Position & Heartbeat Sync
  function startSyncLoop() {
    function tick() {
      if (state.player && state.playerReady && !state.seeking) {
        const cur = state.player.getPosition();
        if (Number.isFinite(cur) && Math.abs(cur - state.position) > 0.4) {
          state.position = cur;
          updateTimelineUI();
        }

        // Heartbeat state broadcast every 0.5 seconds when playing for real-time sync
        if (state.playing && state.ws && state.ws.readyState === WebSocket.OPEN) {
          if (Date.now() - state.lastStateSentAt > 500) {
            state.lastStateSentAt = Date.now();
            sendStateUpdate(true, state.position);
          }
        }
      }

      // Ping room every 10 seconds
      if (state.ws && state.ws.readyState === WebSocket.OPEN) {
        if (Date.now() - state.lastPingAt > 10000) {
          state.lastPingAt = Date.now();
          state.ws.send(JSON.stringify({type: 'ping'}));
        }
      }

      requestAnimationFrame(tick);
    }
    requestAnimationFrame(tick);
  }

  // Initial Boot
  function init() {
    initSnow();
    setTheme(state.theme);
    attachListeners();
    startSyncLoop();

    // One-tap room link: t.me startapp carries room key + video in start_param
    const startParam = params.get('tgWebAppStartParam') ||
      (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param) || '';
    const fromStart = decodeStartParam(startParam);
    if (fromStart) {
      state.room = fromStart.r.startsWith('room_') ? fromStart.r : `room_${fromStart.r}`;
      if (fromStart.v) {
        state.video = fromStart.v;
        state.platform = fromStart.p || state.platform;
        state.start = Number(fromStart.s) || 0;
      }
    }

    // Room key from URL: support both old numeric IDs and new room_key format
    const urlRoom = params.get('room') || '';
    if (urlRoom && /^[A-Za-z0-9_-]{1,32}$/.test(urlRoom)) {
      state.room = urlRoom.startsWith('room_') ? urlRoom : `room_${urlRoom}`;
    } else if (!fromStart) {
      state.room = generateRoomKey();
    }
    
    if ($('roomLabel')) $('roomLabel').textContent = `Комната #${state.room.slice(-5)}`;

    // If video params are in URL, load immediately
    if (state.video) {
      $('videoUrlInput').value = state.video;
      toggleClearUrlBtn();
      loadVideo(state.video, state.platform, state.start, false);
    }

    // Connect to room websocket
    connectWebSocket(state.room);
  }

  // Run on DOM ready
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
