(() => {
  'use strict';

  const $ = id => document.getElementById(id);
  const tg = window.Telegram && window.Telegram.WebApp;
  const serverUrl = (window.SYNCVIEW_SERVER_URL || 'https://syncview-api.onrender.com').replace(/\/$/, '');
  const wsUrl = serverUrl.replace(/^http/, 'ws') + '/';
  const botUsername = window.SYNCVIEW_BOT_USERNAME || 'SyncViewBot';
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
    name: localStorage.getItem('syncview_display_name') || userName,
    ws: null,
    player: null,
    playerReady: false,
    playerStatus: 'idle', // idle | loading | ready | failed
    loadSeq: 0,
    loaded: null,
    pendingRemote: null,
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
    return 'room_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
  }

  // Participants & Connection UI
  function updateParticipantsUI(count, names) {
    const num = Math.max(1, Number(count) || 1);
    state.participants = num;
    const txt = num === 1 ? 'вы один' : `${num} участн.`;
    const fullTxt = num === 1 ? 'Вы один' : `${num} участника`;
    const roster = Array.isArray(names) ? names.filter(Boolean).slice(0, 50) : [];
    const title = roster.length ? `В комнате (${num}):\n${roster.join('\n')}` : fullTxt;

    if ($('participantsText')) {
      $('participantsText').textContent = fullTxt;
      $('participantsText').title = title;
    }
    if ($('chatCountBadge')) {
      $('chatCountBadge').textContent = txt;
      $('chatCountBadge').title = title;
    }
  }

  function setConnectionStatus(connected) {
    const dot = $('statusDot');
    if (dot) dot.classList.toggle('ok', !!connected);
  }

  // Theme & Background
  function setTheme(themeName) {
    document.body.classList.remove('bg-togetherly','bg-stars','bg-fir');
    document.body.classList.add(`bg-${themeName}`);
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
  const PLAYER_READY_TIMEOUT_MS = 20000;
  const PLAYER_AUTO_RETRIES = 1;

  function showOverlay(label, sub) {
    const overlay = $('stageOverlay');
    if ($('overlayLabel') && label !== undefined) $('overlayLabel').textContent = label;
    if ($('overlaySub') && sub !== undefined) $('overlaySub').textContent = sub;
    if (overlay) overlay.classList.remove('hidden');
  }

  function hideOverlay() {
    const overlay = $('stageOverlay');
    if (overlay) overlay.classList.add('hidden');
  }

  // Same video even if the URL is written differently (youtu.be vs youtube.com/watch ...)
  function sameVideo(urlA, platformA, urlB, platformB) {
    if (!urlA || !urlB) return false;
    if (urlA === urlB) return true;
    if (platformA !== platformB) return false;
    const idA = SyncViewPlayers.videoId(platformA, urlA);
    return Boolean(idA) && idA === SyncViewPlayers.videoId(platformB, urlB);
  }

  function failLoad(message) {
    state.playerStatus = 'failed';
    showOverlay('Не удалось загрузить плеер', `${message || 'Плеер не отвечает.'} Нажмите, чтобы повторить.`);
  }

  async function loadVideo(url, platform, startTime = 0, autoPlay = false, options = {}) {
    unlockAudioPlayback();
    const mount = $('playerMount');
    if (!mount) return;

    // The same video is already loading/loaded (echo of our own change_video, join init, ...):
    // do not tear the player down and start over.
    if (!options.force && state.player && state.playerStatus !== 'failed' && state.loaded &&
        sameVideo(url, platform, state.loaded.url, state.loaded.platform)) {
      if (state.playerReady) {
        applyRemotePlayback({is_playing: !!autoPlay, current_time: Number(startTime) || 0}, false);
      }
      return;
    }

    const seq = ++state.loadSeq;
    const isCurrent = () => seq === state.loadSeq;
    const attempt = options.attempt || 0;

    state.video = url;
    state.platform = platform;
    state.start = Number(startTime) || 0;
    state.position = state.start;
    state.playerReady = false;
    state.playerStatus = 'loading';
    state.loaded = {url, platform};
    state.pendingRemote = null;

    // Destroy the previous player before the new one is created
    const old = state.player;
    state.player = null;
    if (old && typeof old.destroy === 'function') {
      try { old.destroy(); } catch (_) {}
    }
    mount.replaceChildren();
    showOverlay('Загружаем плеер...', url);

    const player = new SyncViewPlayers.SyncPlayer({
      container: mount,
      videoUrl: url,
      url: url,
      platform: platform,
      start: state.start,
      startTime: state.start,
      readyTimeout: PLAYER_READY_TIMEOUT_MS,
      onReady: () => {
        if (!isCurrent()) return;
        state.playerReady = true;
        state.playerStatus = 'ready';
        try { state.duration = player.getDuration(); } catch (_) {}
        updateTimelineUI();
        hideOverlay();

        const pending = state.pendingRemote;
        state.pendingRemote = null;
        if (pending) {
          // State of the room that arrived while the player was still loading
          applyRemotePlayback(pending, true);
        } else if (autoPlay) {
          playCurrentVideo(true);
        } else {
          setPlayingStateUI(false);
        }
      },
      onTime: (pos, dur) => {
        if (!isCurrent()) return;
        if (!state.seeking) {
          state.position = Number(pos) || 0;
          if (Number(dur) > 0) state.duration = Number(dur);
          updateTimelineUI();
        }
      },
      onUserState: (s) => {
        if (!isCurrent()) return;
        if (Date.now() < state.suppressUntil) return;
        const isPlaying = !!s.playing;
        state.playing = isPlaying;
        setPlayingStateUI(isPlaying);
        sendStateUpdate(isPlaying, s.position !== undefined ? s.position : state.position);
      },
      onTimeout: () => {
        if (!isCurrent()) return;
        if (attempt < PLAYER_AUTO_RETRIES) {
          // One automatic retry with a fresh player
          console.warn('[SyncView] player did not become ready, retrying');
          loadVideo(url, platform, startTime, autoPlay, {force: true, attempt: attempt + 1});
        } else {
          toast('Плеер долго не отвечает. Нажмите на экран, чтобы повторить.');
          failLoad('Плеер долго не отвечает.');
        }
      },
      onError: (message) => {
        if (!isCurrent()) return;
        console.error('[SyncView Player Error]', message);
        toast(message || 'Ошибка загрузки видео');
        if (state.playerReady) {
          // Runtime problem (e.g. autoplay blocked): ask for a tap
          showOverlay('Нажмите, чтобы включить', message || '');
        } else {
          failLoad(message);
        }
      }
    });

    // Assign right away so callbacks and destroy() always see the current player
    state.player = player;
    await player.init();
  }

  async function playCurrentVideo(fromUser = false) {
    unlockAudioPlayback();
    if (!state.player) return;
    try {
      await state.player.play();
      state.playing = true;
      setPlayingStateUI(true);
      if (state.playerReady) hideOverlay();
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
      // A new link typed into the input wins
      const raw = $('videoUrlInput').value.trim();
      const parsed = raw ? parseVideoUrl(raw) : null;
      if (parsed && !sameVideo(parsed.url, parsed.platform, state.video, state.platform)) {
        handleUserSubmitVideo(raw, true);
        return;
      }
      if (state.playerStatus === 'loading') {
        toast('Плеер ещё загружается...');
        return;
      }
      // Failed or never started: retry the current video locally (not broadcast to the room)
      if (state.video && state.platform) {
        loadVideo(state.video, state.platform, state.start, true, {force: true});
        return;
      }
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
        init_data: (tg && tg.initData) ? tg.initData : '',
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
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants, msg.names);
      const remoteState = msg.state || {};

      if (remoteState.video_url && !sameVideo(remoteState.video_url, remoteState.platform || state.platform, state.video, state.platform)) {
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
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants, msg.names);
      applyRemotePlayback(msg.state, false);
    } else if (kind === 'video_changed') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants, msg.names);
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
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants, msg.names);
      if (msg.name !== state.name) {
        appendChatSystem(`${msg.name} вошёл в комнату`);
        toast(`${msg.name} вошёл в комнату`);
      }
    } else if (kind === 'user_left') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants, msg.names);
      appendChatSystem(`${msg.name} вышел`);
    } else if (kind === 'new_message') {
      const item = msg.message || {};
      appendChatMessage(item.text, item.author || msg.author, false, item.time);
    } else if (kind === 'room_closed') {
      toast('Владелец закрыл комнату');
      state.closing = true;
      if (state.ws) state.ws.close();
      document.body.classList.remove('room-mode');
      document.body.classList.add('dashboard-mode');
      window.SyncViewDashboard?.refresh().catch(()=>{});
    } else if (kind === 'pong') {
      if (Number.isFinite(msg.participants)) updateParticipantsUI(msg.participants, msg.names);
    } else if (kind === 'error') {
      if (msg.message === 'permission_denied') {
        toast('Только создатель комнаты может менять видео');
      } else {
        toast(`Ошибка сервера: ${msg.message}`);
      }
    }
  }

  function applyRemotePlayback(remote, force) {
    if (!remote) return;
    if (!state.player || !state.playerReady) {
      // Player is still loading: keep the latest room state and apply it on ready
      if (state.player && state.playerStatus === 'loading') state.pendingRemote = remote;
      return;
    }
    let targetPos = Number(remote.current_time) || 0;
    const shouldPlay = !!remote.is_playing;
    // Server timestamps let late packets account for time spent in transit.
    if (shouldPlay && Number.isFinite(Number(remote.last_update))) {
      const age = Math.max(0, Math.min(5, Date.now() / 1000 - Number(remote.last_update)));
      targetPos += age;
    }
    const delta = Math.abs(state.position - targetPos);

    // Correct drift regularly but avoid tiny seeks that make playback feel jumpy.
    if (force || (!state.seeking && delta > 1.25)) {
      state.suppressUntil = Date.now() + 900;
      state.player.seek(targetPos);
      state.position = targetPos;
      updateTimelineUI();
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

  function toggleClearUrlBtn() {
    const inp = $('videoUrlInput');
    const btn = $('clearUrlBtn');
    if (inp && btn) {
      btn.classList.toggle('show', inp.value.length > 0);
    }
  }

  // Invite links open the Mini App directly in the EXISTING room.
  // The payload format matches decodeStartParam() above. Do not include video
  // data here: the active room's WebSocket state is authoritative for everyone.
  function buildInvitePayload(roomKey) {
    const key = normalizeRoomKey(roomKey);
    const json = JSON.stringify({ r: key || 'main' });
    const bytes = new TextEncoder().encode(json);
    let binary = '';
    bytes.forEach(byte => { binary += String.fromCharCode(byte); });
    return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
  }

  function buildInviteLink() {
    const payload = buildInvitePayload(state.room);
    return `https://t.me/${botUsername}?startapp=${payload}`;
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


  // Collapsible multi-source search panel. The shortcut remains available in the header.
  const searchCard = $('videoSearchCard');
  const setSearchOpen = (open) => {
    if (!searchCard) return;
    searchCard.classList.toggle('is-collapsed', !open);
    const toggle = $('searchToggleBtn');
    if (toggle) toggle.setAttribute('aria-expanded', String(!!open));
    if (open) setTimeout(() => $('videoSearchQuery')?.focus({preventScroll:true}), 80);
  };
  $('videoSearchClose')?.addEventListener('click', () => setSearchOpen(false));
  $('searchToggleBtn')?.addEventListener('click', () => setSearchOpen(searchCard?.classList.contains('is-collapsed')));

  // Search results come from the Render relay. Ignore stale responses if the user searches again.
  const searchForm = $('videoSearchForm');
  let activeSearchController = null;
  if (searchForm) searchForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const query = $('videoSearchQuery').value.trim().replace(/\s+/g, ' ');
    const sources = Array.from(document.querySelectorAll('input[name="videoSource"]:checked')).map(el => el.value);
    const status = $('videoSearchStatus');
    const resultsEl = $('videoSearchResults');
    if (!query) { status.textContent = 'Введите название или тему видео.'; $('videoSearchQuery').focus(); return; }
    if (!sources.length) { status.textContent = 'Выберите хотя бы один источник.'; return; }
    activeSearchController?.abort();
    activeSearchController = new AbortController();
    status.textContent = 'Ищем и сортируем подходящие видео…';
    resultsEl.replaceChildren();
    $('videoSearchSubmit').disabled = true;
    try {
      const endpoint = `${serverUrl}/api/video-search?q=${encodeURIComponent(query)}&sources=${encodeURIComponent(sources.join(','))}`;
      const response = await fetch(endpoint, {headers:{'Accept':'application/json','X-Telegram-Init-Data':(tg && tg.initData) ? tg.initData : ''}, signal:activeSearchController.signal, cache:'no-store'});
      if (!response.ok) throw new Error('search_http_' + response.status);
      const payload = await response.json();
      const results = Array.isArray(payload.results) ? payload.results.slice(0, 10) : [];
      if (!results.length) { status.textContent = 'Ничего не найдено. Попробуйте более короткий запрос или другие источники.'; return; }
      status.textContent = `Найдено: ${results.length}. Выбор видео запустит его у участников комнаты.`;
      const labels = {youtube:'YouTube',vk:'VK Видео',rutube:'Rutube'};
      results.forEach((item, index) => {
        if (!item.url || !['youtube','vk','rutube'].includes(item.platform)) return;
        const row = document.createElement('article'); row.className = 'video-result';
        const info = document.createElement('div'); info.className = 'video-result-info';
        const title = document.createElement('div'); title.className = 'video-result-name'; title.textContent = item.title || 'Видео без названия';
        const source = document.createElement('div'); source.className = 'video-result-source'; source.textContent = `${labels[item.platform] || item.platform}${item.relevance ? ` · совпадение ${item.relevance}%` : ''}`;
        info.append(title, source);
        const button = document.createElement('button'); button.type = 'button'; button.textContent = 'Смотреть';
        button.addEventListener('click', () => {
          $('videoUrlInput').value = item.url;
          toggleClearUrlBtn();
          handleUserSubmitVideo(item.url, true);
          document.getElementById('stageCard')?.scrollIntoView({behavior:'smooth',block:'center'});
        });
        row.append(info, button); resultsEl.append(row);
      });
    } catch (error) {
      if (error.name === 'AbortError') return;
      console.warn('Video search failed', error);
      status.textContent = 'Поиск временно недоступен. Проверьте соединение и попробуйте ещё раз.';
    } finally {
      $('videoSearchSubmit').disabled = false;
    }
  });

  // Setup Event Listeners
  function attachListeners() {
    // Top Bar & Menu
    $('menuBtn').addEventListener('click', () => {
      $('menuModal').classList.add('open');
      if ($('modalUserName')) $('modalUserName').textContent = state.name;
      if ($('modalAvatar')) $('modalAvatar').textContent = state.name.slice(0, 1).toUpperCase();
      const user = tg && tg.initDataUnsafe && tg.initDataUnsafe.user;
      const setText = (id, value) => { const el = $(id); if (el) el.textContent = value || '—'; };
      setText('profileNameValue', state.name);
      setText('profileUsernameValue', user && user.username ? '@' + user.username : 'не указан');
      setText('profileIdValue', user && user.id ? String(user.id) : 'доступен после входа в Telegram');
      setText('profileStatusValue', user ? 'Telegram Mini App' : 'Гостевой режим');
      const savedName = localStorage.getItem('syncview_display_name') || state.name;
      if ($('profileDisplayName')) $('profileDisplayName').value = savedName;
      setText('profilePlanBadge', 'БЕЗ ПОДПИСКИ');
    });
    document.querySelectorAll('[data-menu-page]').forEach(button => {
      button.addEventListener('click', () => {
        const page = button.dataset.menuPage;
        document.querySelectorAll('[data-menu-page]').forEach(item => item.classList.toggle('active', item === button));
        document.querySelectorAll('[data-menu-content]').forEach(section => section.classList.toggle('active', section.dataset.menuContent === page));
      });
    });
    document.querySelectorAll('[data-open-page]').forEach(button => {
      button.addEventListener('click', () => {
        const page = button.dataset.openPage;
        document.querySelector(`[data-menu-page="${page}"]`)?.click();
      });
    });
    $('saveProfileNameBtn')?.addEventListener('click', () => {
      const value = ($('profileDisplayName')?.value || '').trim().slice(0, 50);
      if (!value) { toast('Введите имя'); return; }
      localStorage.setItem('syncview_display_name', value);
      state.name = value;
      if ($('modalUserName')) $('modalUserName').textContent = value;
      if ($('modalAvatar')) $('modalAvatar').textContent = value.slice(0, 1).toUpperCase();
      toast('Имя сохранено на этом устройстве');
    });
    $('joinByCodeBtn')?.addEventListener('click', () => {
      const code = normalizeRoomKey($('roomCodeInput')?.value || '');
      const status = $('roomCodeStatus');
      if (!code) { if (status) status.textContent = 'Введите код комнаты.'; return; }
      if (status) status.textContent = 'Проверяем код…';
      // Room membership is verified by the server. Reloading with the room key
      // does not display a false success message if the room is unknown.
      const next = new URL(location.href);
      next.searchParams.set('room', code);
      next.searchParams.delete('startapp');
      location.assign(next.toString());
    });
    $('createRoomBotBtn')?.addEventListener('click', () => {
      const url = `https://t.me/${botUsername}?start=create`;
      if (tg && tg.openTelegramLink) tg.openTelegramLink(url);
      else window.open(url, '_blank', 'noopener');
    });
    document.querySelectorAll('[data-season]').forEach(button => {
      button.addEventListener('click', () => {
        const season = button.dataset.season;
        localStorage.setItem('syncview_season', season);
        document.querySelectorAll('[data-season]').forEach(item => item.classList.toggle('active', item === button));
        document.body.dataset.season = season;
        localStorage.setItem('syncview_season', season);
        toast('Тема сохранена на этом устройстве');
      });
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

    // URL Input Bar
    const urlInput = $('videoUrlInput');
    urlInput.addEventListener('input', toggleClearUrlBtn);
    $('applyVideoBtn').addEventListener('click', () => {
      const value = urlInput.value.trim();
      if (!value) {
        toast('Сначала вставьте ссылку на видео');
        urlInput.focus();
        return;
      }
      handleUserSubmitVideo(value, true);
    });
    $('applyVideoBtn').setAttribute('aria-label', 'Установить видео для всех участников комнаты');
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

        // Playback heartbeat every second; remote clients compensate using the server timestamp
        if (state.playing && state.ws && state.ws.readyState === WebSocket.OPEN) {
          if (Date.now() - state.lastStateSentAt > 1000) {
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

  window.addEventListener('syncview:open-room', event => {
    const detail = event.detail || {};
    state.room = detail.id || '';
    if (!state.room) return;
    if ($('roomLabel')) $('roomLabel').textContent = `Комната #${state.room.slice(-5)}`;
    document.body.classList.add('room-mode');
    connectWebSocket(state.room);
    if (detail.chatOnly) {
      document.getElementById('chatCard')?.scrollIntoView({behavior:'smooth'});
    }
  });

  // Initial Boot
  function init() {
    initSnow();
    setTheme(state.theme);
    document.body.dataset.season = localStorage.getItem('syncview_season') || 'winter';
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
    }
    
    if ($('roomLabel')) $('roomLabel').textContent = `Комната #${state.room.slice(-5)}`;
    if (state.room) { document.body.classList.remove('dashboard-mode'); document.body.classList.add('room-mode'); }

    // Video URL without platform: work it out from the URL
    if (state.video && !state.platform) {
      const parsedStart = parseVideoUrl(state.video);
      if (parsedStart) {
        state.platform = parsedStart.platform;
        state.video = parsedStart.url;
      }
    }

    // If video params are in URL, load immediately
    if (state.video && state.platform) {
      $('videoUrlInput').value = state.video;
      toggleClearUrlBtn();
      loadVideo(state.video, state.platform, state.start, false);
    }

    // Connect only when launched with an actual room invitation.
    if (state.room) connectWebSocket(state.room);
  }

  // Run on DOM ready
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
