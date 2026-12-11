/* SyncView player adapters: YouTube IFrame API, VK VideoPlayer, Rutube postMessage and HTML5. */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.SyncViewPlayers = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function (root) {
  'use strict';

  const YT_SRC = 'https://www.youtube.com/iframe_api';
  const VK_SRC = 'https://vk.ru/js/api/videoplayer.js';
  const DEFAULT_READY_TIMEOUT = 20000;

  const scriptPromises = new Map();
  let youtubePromise = null;

  function finiteTime(value, fallback = 0) {
    const number = Number(value);
    return Number.isFinite(number) ? Math.max(0, Math.min(number, 86400)) : fallback;
  }

  function videoId(platform, rawUrl) {
    let url;
    try {
      url = new URL(rawUrl);
    } catch (_) {
      return '';
    }
    const host = url.hostname.replace(/^www\./, '').toLowerCase();
    if (platform === 'youtube') {
      if (host === 'youtu.be') {
        return url.pathname.split('/').filter(Boolean)[0] || '';
      }
      if (url.searchParams.get('v')) return url.searchParams.get('v');
      const parts = url.pathname.split('/').filter(Boolean);
      if (['embed', 'shorts', 'live'].includes(parts[0])) return parts[1] || '';
    }
    if (platform === 'vk') {
      const full = url.pathname + url.search;
      const match = full.match(/(?:video|clip)(-?\d+_\d+)/);
      return match ? match[1] : '';
    }
    if (platform === 'rutube') {
      const match = url.pathname.match(/\/(?:video|shorts|play\/embed)\/([a-fA-F0-9-]{8,})/);
      return match ? match[1] : '';
    }
    return '';
  }

  function remotePosition(remote, now = Date.now() / 1000) {
    const position = finiteTime(remote && remote.current_time);
    if (!remote || !remote.is_playing) return position;
    const updated = Number(remote.last_update);
    const elapsed = Number.isFinite(updated) ? Math.max(0, now - updated) : 0;
    return finiteTime(position + elapsed);
  }

  // Forget a script so the next loadScript() really downloads it again.
  function forgetScript(src) {
    scriptPromises.delete(src);
    if (typeof document === 'undefined') return;
    document.querySelectorAll('script[src="' + src + '"]').forEach(node => node.remove());
  }

  function loadScript(src, isReady, timeoutMs = 12000) {
    if (isReady()) return Promise.resolve();
    if (scriptPromises.has(src)) return scriptPromises.get(src);
    const promise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      let done = false;
      const finish = error => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        if (error) {
          script.remove();
          reject(error);
        } else {
          resolve();
        }
      };
      const timer = setTimeout(() => finish(new Error('Плеер не загрузился. Проверьте интернет.')), timeoutMs);
      script.src = src;
      script.async = true;
      script.onload = () => finish();
      script.onerror = () => finish(new Error('Не удалось загрузить API плеера.'));
      document.head.appendChild(script);
    });
    scriptPromises.set(src, promise);
    // A failed download must not be cached forever: the next attempt loads the script again.
    promise.catch(() => { if (scriptPromises.get(src) === promise) scriptPromises.delete(src); });
    return promise;
  }

  function waitFor(isReady, timeoutMs, step = 150) {
    return new Promise((resolve, reject) => {
      if (isReady()) { resolve(); return; }
      const started = Date.now();
      const timer = setInterval(() => {
        if (isReady()) { clearInterval(timer); resolve(); }
        else if (Date.now() - started >= timeoutMs) { clearInterval(timer); reject(new Error('YouTube API не отвечает.')); }
      }, step);
    });
  }

  function youtubeReady() {
    return Boolean(root.YT && root.YT.Player);
  }

  function loadYouTube() {
    if (youtubeReady()) return Promise.resolve();
    if (youtubePromise) return youtubePromise;

    const promise = new Promise((resolve, reject) => {
      const maxAttempts = 3;
      let attempts = 0;
      let finished = false;
      const finish = error => {
        if (finished) return;
        finished = true;
        if (error) reject(error); else resolve();
      };

      // YouTube calls this global when its API is ready.
      const previous = root.onYouTubeIframeAPIReady;
      root.onYouTubeIframeAPIReady = function () {
        if (typeof previous === 'function') { try { previous(); } catch (_) {} }
        finish();
      };

      const retry = error => {
        if (finished) return;
        forgetScript(YT_SRC);
        if (attempts >= maxAttempts) finish(error);
        else setTimeout(attempt, 600 * attempts);
      };

      const attempt = () => {
        if (finished) return;
        attempts += 1;
        loadScript(YT_SRC, youtubeReady, 10000)
          .then(() => waitFor(youtubeReady, 8000))
          .then(() => finish(), retry);
      };

      attempt();
    });

    youtubePromise = promise;
    // Do not keep a failed promise: the next video must be able to try again.
    promise.catch(() => { if (youtubePromise === promise) youtubePromise = null; });
    return promise;
  }

  class SyncPlayer {
    constructor(options = {}) {
      this.options = options;
      this.container = options.container;
      this.platform = options.platform;
      this.videoUrl = options.videoUrl || options.url || '';
      this.start = finiteTime(options.start !== undefined ? options.start : options.startTime);
      this.lastPosition = this.start;
      this.lastDuration = 0;
      this.adapter = null;
      this.root = null;
      this.ready = false;
      this.destroyed = false;
      this.pendingRemote = null;
      this.suppressUntil = 0;
      this.watchdog = null;
      this.readyTimeout = options.readyTimeout !== undefined ? Number(options.readyTimeout) : DEFAULT_READY_TIMEOUT;
    }

    // Every player lives in its own wrapper, so destroying an old player
    // can never wipe the DOM of a newer one in the same container.
    ensureRoot() {
      if (!this.root) {
        this.root = document.createElement('div');
        this.root.className = 'sv-player-root';
        this.root.style.cssText = 'width:100%;height:100%;';
        this.container.appendChild(this.root);
      }
      return this.root;
    }

    async init() {
      if (this.destroyed) return this;
      this.startWatchdog();
      try {
        this.ensureRoot();
        let adapter = null;
        if (this.platform === 'direct') adapter = this.createDirect();
        else if (this.platform === 'youtube') adapter = await this.createYouTube();
        else if (this.platform === 'vk') adapter = await this.createVk();
        else if (this.platform === 'rutube') adapter = await this.createRutube();
        else throw new Error('Эта платформа пока не поддерживается.');
        if (this.destroyed) {
          if (adapter && adapter.destroy) { try { adapter.destroy(); } catch (_) {} }
          return this;
        }
        this.adapter = adapter;
      } catch (error) {
        if (!this.destroyed) {
          this.clearWatchdog();
          this.error(error);
        }
      }
      return this;
    }

    startWatchdog() {
      this.clearWatchdog();
      if (this.ready || this.destroyed || !(this.readyTimeout > 0)) return;
      this.watchdog = setTimeout(() => {
        this.watchdog = null;
        if (this.ready || this.destroyed) return;
        if (this.options.onTimeout) this.options.onTimeout(this);
        else this.error(new Error('Плеер не отвечает. Проверьте интернет и попробуйте ещё раз.'));
      }, this.readyTimeout);
    }

    clearWatchdog() {
      if (this.watchdog) {
        clearTimeout(this.watchdog);
        this.watchdog = null;
      }
    }

    error(error) {
      if (this.options.onError) this.options.onError(error instanceof Error ? error.message : String(error));
    }

    time(position, duration) {
      this.lastPosition = finiteTime(position, this.lastPosition);
      if (Number.isFinite(Number(duration)) && Number(duration) > 0) this.lastDuration = Number(duration);
      if (this.options.onTime) this.options.onTime(this.lastPosition, this.lastDuration);
    }

    local(playing, position, duration) {
      this.time(position, this.lastDuration || duration);
      if (Date.now() < this.suppressUntil) return;
      if (this.options.onUserState) {
        this.options.onUserState({playing: Boolean(playing), position: this.lastPosition, duration: this.lastDuration});
      }
    }

    markReady() {
      if (this.ready || this.destroyed) return;
      this.ready = true;
      this.clearWatchdog();
      try {
        if (this.options.onReady) this.options.onReady(this);
      } catch (error) {
        if (root.console) root.console.error('[SyncView] onReady failed', error);
      }
      if (this.pendingRemote) {
        const pending = this.pendingRemote;
        this.pendingRemote = null;
        this.applyRemote(pending);
      }
    }

    createDirect() {
      const video = document.createElement('video');
      video.controls = true;
      video.playsInline = true;
      video.preload = 'metadata';
      video.src = this.videoUrl;
      this.ensureRoot().appendChild(video);
      let started = false;
      // iOS and data-saver modes may skip loadedmetadata, so canplay/loadeddata also count as "ready".
      const onLoaded = () => {
        if (started) return;
        started = true;
        if (this.start > 0) video.currentTime = this.start;
        this.time(video.currentTime, video.duration);
        this.markReady();
      };
      ['loadedmetadata', 'loadeddata', 'canplay'].forEach(name => video.addEventListener(name, onLoaded));
      video.addEventListener('timeupdate', () => this.time(video.currentTime, video.duration));
      video.addEventListener('play', () => this.local(true, video.currentTime, video.duration));
      video.addEventListener('pause', () => this.local(false, video.currentTime, video.duration));
      video.addEventListener('ended', () => this.local(false, video.currentTime, video.duration));
      video.addEventListener('seeked', () => this.local(!video.paused, video.currentTime, video.duration));
      video.addEventListener('error', () => this.error(new Error('Видеофайл не удалось открыть.')));
      return {
        play: () => video.play(),
        pause: () => video.pause(),
        seek: seconds => { video.currentTime = seconds; },
        changeVideo: (nextUrl, seconds = 0) => {
          video.pause();
          video.src = nextUrl;
          video.load();
          if (seconds > 0) video.addEventListener('loadedmetadata', () => { video.currentTime = seconds; }, {once: true});
        },
        getPosition: () => video.currentTime,
        getDuration: () => video.duration,
        destroy: () => { video.pause(); video.removeAttribute('src'); video.load(); video.remove(); }
      };
    }

    async createYouTube() {
      const id = videoId('youtube', this.videoUrl);
      if (!id) throw new Error('Не удалось определить YouTube-видео.');
      await loadYouTube();
      if (this.destroyed) return null;
      const mount = document.createElement('div');
      this.ensureRoot().appendChild(mount);
      let player;
      player = new root.YT.Player(mount, {
        videoId: id,
        playerVars: {start: Math.floor(this.start), playsinline: 1, rel: 0},
        events: {
          onReady: () => {
            try { this.time(player.getCurrentTime(), player.getDuration()); } catch (_) {}
            this.markReady();
          },
          onStateChange: event => {
            this.playerState = event.data;
            if (event.data === root.YT.PlayerState.PLAYING) this.local(true, player.getCurrentTime(), player.getDuration());
            else if (event.data === root.YT.PlayerState.PAUSED || event.data === root.YT.PlayerState.ENDED) {
              this.local(false, player.getCurrentTime(), player.getDuration());
            }
          },
          onError: () => this.error(new Error('YouTube не разрешил воспроизведение этого видео.'))
        }
      });
      return {
        play: () => player.playVideo(),
        pause: () => player.pauseVideo(),
        seek: seconds => player.seekTo(seconds, true),
        changeVideo: (nextUrl, seconds = 0) => {
          const nextId = videoId('youtube', nextUrl);
          if (!nextId) throw new Error('Не удалось определить YouTube-видео.');
          player.loadVideoById({videoId: nextId, startSeconds: seconds});
        },
        getPosition: () => player.getCurrentTime(),
        getDuration: () => player.getDuration(),
        getState: () => player.getPlayerState(),
        destroy: () => player.destroy()
      };
    }

    async createVk() {
      const id = videoId('vk', this.videoUrl);
      const match = id.match(/^(-?\d+)_(\d+)$/);
      if (!match) throw new Error('Не удалось определить видео VK.');
      await loadScript(VK_SRC, () => root.VK && root.VK.VideoPlayer);
      if (this.destroyed) return null;
      const iframe = document.createElement('iframe');
      const start = `${String(Math.floor(this.start / 3600)).padStart(2, '0')}h${String(Math.floor(this.start / 60) % 60).padStart(2, '0')}m${String(Math.floor(this.start) % 60).padStart(2, '0')}s`;
      iframe.src = `https://vk.ru/video_ext.php?oid=${encodeURIComponent(match[1])}&id=${encodeURIComponent(match[2])}&hd=2&js_api=1&t=${start}`;
      iframe.allow = 'autoplay; encrypted-media; fullscreen; picture-in-picture';
      iframe.allowFullscreen = true;
      this.ensureRoot().appendChild(iframe);
      const player = root.VK.VideoPlayer(iframe);
      const onState = (playing, data) => this.local(playing, data && data.time, data && data.duration);
      player.on('inited', data => {
        this.time(data && data.time, data && data.duration);
        this.markReady();
      });
      player.on('timeupdate', data => this.time(data && data.time, data && data.duration));
      player.on('started', data => onState(true, data));
      player.on('resumed', data => onState(true, data));
      player.on('paused', data => onState(false, data));
      player.on('ended', data => onState(false, data));
      player.on('error', () => this.error(new Error('VK не разрешил воспроизведение этого видео.')));
      return {
        play: () => player.play(),
        pause: () => player.pause(),
        seek: seconds => player.seek(seconds),
        changeVideo: (nextUrl, seconds = 0) => {
          const video = videoId('vk', nextUrl).match(/^(-?\d+)_(\d+)$/);
          if (!video) throw new Error('Не удалось определить видео VK.');
          iframe.src = `https://vk.ru/video_ext.php?oid=${encodeURIComponent(video[1])}&id=${encodeURIComponent(video[2])}&hd=2&js_api=1&t=${Math.floor(seconds)}s`;
        },
        getPosition: () => finiteTime(player.getCurrentTime(), this.lastPosition),
        getDuration: () => player.getDuration(),
        destroy: () => { player.destroy(); iframe.remove(); }
      };
    }

    async createRutube() {
      const id = videoId('rutube', this.videoUrl);
      if (!id) throw new Error('Не удалось определить видео Rutube.');
      const iframe = document.createElement('iframe');
      iframe.src = `https://rutube.ru/play/embed/${encodeURIComponent(id)}?t=${Math.floor(this.start)}`;
      iframe.allow = 'autoplay; encrypted-media; fullscreen; picture-in-picture';
      iframe.allowFullscreen = true;
      let position = this.start;
      let duration = 0;
      const post = (type, data = {}) => {
        if (iframe.contentWindow) iframe.contentWindow.postMessage(JSON.stringify({type, data}), 'https://rutube.ru');
      };
      const onMessage = event => {
        if (event.origin !== 'https://rutube.ru' || event.source !== iframe.contentWindow) return;
        let message;
        try { message = typeof event.data === 'string' ? JSON.parse(event.data) : event.data; }
        catch (_) { return; }
        if (!message || typeof message.type !== 'string') return;
        const data = message.data || {};
        if (message.type === 'player:ready') this.markReady();
        else if (message.type === 'player:currentTime') {
          // Rutube sends the position as data.time
          position = finiteTime(data.time !== undefined ? data.time : data.currentTime, position);
          this.time(position, duration);
        } else if (message.type === 'player:durationChange') {
          duration = Number(data.duration) || 0;
          this.time(position, duration);
        } else if (message.type === 'player:changeState') {
          if (data.state === 'playing') this.local(true, position, duration);
          else if (['paused', 'pause', 'stopped'].includes(data.state)) this.local(false, position, duration);
        } else if (message.type === 'player:error') this.error(new Error('Rutube не разрешил воспроизведение этого видео.'));
      };
      // Listener first, then the iframe: Rutube sends player:ready only once.
      root.addEventListener('message', onMessage);
      this.ensureRoot().appendChild(iframe);
      return {
        play: () => post('player:play'),
        pause: () => post('player:pause'),
        // Rutube expects the target second in data.time
        seek: seconds => { position = seconds; post('player:setCurrentTime', {time: seconds}); },
        changeVideo: (nextUrl, seconds = 0) => {
          const nextId = videoId('rutube', nextUrl);
          if (!nextId) throw new Error('Не удалось определить видео Rutube.');
          position = seconds;
          iframe.src = `https://rutube.ru/play/embed/${encodeURIComponent(nextId)}?t=${Math.floor(seconds)}`;
        },
        getPosition: () => position,
        getDuration: () => duration,
        destroy: () => { root.removeEventListener('message', onMessage); iframe.remove(); }
      };
    }

    play() {
      this.suppressUntil = 0;
      if (!this.adapter) return;
      try {
        const result = this.adapter.play();
        if (result && result.catch) result.catch(() => this.error(new Error('Нажмите Play ещё раз: браузер заблокировал автозапуск.')));
      } catch (error) { this.error(error); }
    }

    pause() {
      this.suppressUntil = 0;
      if (this.adapter) this.adapter.pause();
    }

    seek(seconds) {
      this.suppressUntil = 0;
      this.lastPosition = finiteTime(seconds, this.lastPosition);
      if (this.adapter) this.adapter.seek(this.lastPosition);
      this.time(this.lastPosition, this.lastDuration);
    }

    async changeVideo(videoUrl, nextPlatform, startTime = 0) {
      const nextId = videoId(nextPlatform, videoUrl);
      if (nextPlatform !== 'direct' && !nextId) throw new Error('Не удалось прочитать ID видео. Проверьте ссылку.');
      const nextStart = finiteTime(startTime);
      const oldAdapter = this.adapter;
      const samePlatform = nextPlatform === this.platform;
      this.videoUrl = videoUrl;
      this.platform = nextPlatform;
      this.start = nextStart;
      this.lastPosition = nextStart;
      this.lastDuration = 0;
      this.ready = false;
      this.pendingRemote = {is_playing: false, current_time: nextStart, last_update: Date.now() / 1000, force_seek: true};
      this.suppressUntil = Date.now() + 1500;
      if (oldAdapter && samePlatform && typeof oldAdapter.changeVideo === 'function') {
        oldAdapter.changeVideo(videoUrl, nextStart);
        this.time(nextStart, 0);
        return;
      }
      if (oldAdapter && oldAdapter.destroy) { try { oldAdapter.destroy(); } catch (_) {} }
      if (this.root) this.root.replaceChildren();
      this.adapter = null;
      await this.init();
    }

    applyRemote(remote) {
      const target = remotePosition(remote);
      this.pendingRemote = remote;
      if (!this.ready || !this.adapter) return;
      this.pendingRemote = null;
      this.suppressUntil = Date.now() + 1200;
      const current = finiteTime(this.adapter.getPosition(), this.lastPosition);
      if (remote.force_seek || Math.abs(current - target) > 2) this.adapter.seek(target);
      if (remote.is_playing) {
        try {
          const result = this.adapter.play();
          if (result && result.catch) result.catch(() => this.error(new Error('Нажмите Play, чтобы разрешить синхронное воспроизведение.')));
        } catch (error) { this.error(error); }
      } else this.adapter.pause();
      this.time(target, this.lastDuration);
    }

    getPosition() {
      if (!this.adapter) return this.lastPosition;
      return finiteTime(this.adapter.getPosition(), this.lastPosition);
    }

    getDuration() {
      if (!this.adapter) return this.lastDuration;
      const duration = Number(this.adapter.getDuration());
      return Number.isFinite(duration) && duration > 0 ? duration : this.lastDuration;
    }

    destroy() {
      this.destroyed = true;
      this.clearWatchdog();
      const adapter = this.adapter;
      this.adapter = null;
      if (adapter && adapter.destroy) { try { adapter.destroy(); } catch (_) {} }
      if (this.root) {
        this.root.remove();
        this.root = null;
      }
    }
  }

  function create(options) {
    return new SyncPlayer(options).init();
  }

  return {create, SyncPlayer, videoId, remotePosition, finiteTime};
});
