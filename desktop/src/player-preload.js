'use strict';
// Preload da janela oculta do player (modo "Link da live", recorder.js). Roda no mundo isolado da pagina da
// plataforma (Twitch, YouTube ou Kick), com sandbox: nada e exposto a pagina (sem contextBridge, sem
// propriedades em window, sem elementos no DOM) e a pagina nao alcanca o ipcRenderer.
//
// O que faz, como um espectador que deixou a live tocando:
// - antes de a pagina carregar, pede a qualidade mais alta e o som ligado (preferencias do proprio player);
// - acha o <video> que esta tocando (o maior) e o desenha num canvas fora da pagina, no tamanho da qualidade
//   escolhida (com faixas pretas se a proporcao for outra): essa e a imagem gravada;
// - tira o som direto do <video> (AudioContext + createMediaElementSource) para um destino de gravacao. Esse
//   grafo nunca e ligado a saida de som: nenhum som da live sai no PC (e o processo principal ainda deixa a
//   janela muda). Se o elemento ja estiver preso a outro grafo, usa video.captureStream();
// - grava em trechos sobrepostos com as mesmas mensagens do gravador de tela (recorder/recorder-page.js):
//   'started', 'segment-open', 'segment-closed', 'health', 'preview', 'stopping', 'stopped'/'lost' e os pedacos
//   de 1 s em 'gravador:chunk'. O divisor em partes e o medidor de saude sao os mesmos de la (mantenha os dois
//   iguais): um preload com sandbox nao pode carregar outro arquivo;
// - a cada 1 s diz ao processo principal o estado do player ('player'): carregando, tocando, anuncio,
//   carregando de novo (buffering), pausado, fora do ar ou erro. Quem decide recarregar a pagina ou encerrar a
//   gravacao e o processo principal;
// - a cada 2 s fecha o que um espectador fecharia (aviso de conteudo, "ainda esta assistindo?", pular anuncio),
//   liga o som do elemento e despausa. Botoes sao clicados pelo processo principal com um clique de verdade
//   ('click'): o YouTube ignora o clique feito por script.
// So comeca a gravar quando a live esta tocando, sem anuncio na frente e na resolucao alta (a Twitch comeca em
// 360p e sobe em alguns segundos), para o trecho 0 nao comecar com tela de carregamento.

const { ipcRenderer } = require('electron');

(() => {
  // So na pagina principal da janela (o preload nao roda em iframes; conferido de novo por seguranca).
  if (window.top !== window) return;

  const FORMATS = [
    ['video/x-matroska;codecs=avc1.640033,opus', 'mkv', 'avc1.640033'],
    ['video/x-matroska;codecs=avc1,opus', 'mkv', 'avc1'],
    ['video/webm;codecs=h264,opus', 'webm', 'h264'],
    ['video/webm;codecs=vp9,opus', 'webm', 'vp9'],
    ['video/webm;codecs=vp8,opus', 'webm', 'vp8'],
  ];
  const KEYFRAME_MS = 2000;
  const SILENT_DB = -60;
  const LOW_FPS = 5;
  const PREVIEW_WIDTH = 320;
  const PREVIEW_EVERY = 5; // segundos
  const HEADROOM = 0.89; // ~-1 dB: o som da live chegava a 0 dB e estourava no arquivo
  const HIGH_RES_WAIT_S = 15; // tocando abaixo da resolucao alta por mais que isto: comeca assim mesmo

  const host = location.hostname.toLowerCase();
  const is = (domain) => host === domain || host.endsWith(`.${domain}`);
  const platform = is('twitch.tv') ? 'twitch' : (is('youtube.com') ? 'youtube' : (is('kick.com') ? 'kick' : ''));

  const report = (type, data) => {
    try {
      ipcRenderer.send('gravador:event', String(type), data === undefined ? null : data);
    } catch { /* processo principal indo embora */ }
  };
  const message = (err) => (err && err.message) || String(err || 'erro desconhecido');

  // ---------------------------------------------------------------- preferencias do player (antes da pagina)
  try {
    if (platform === 'twitch') {
      localStorage.setItem('video-quality', JSON.stringify({ default: 'chunked' })); // "Fonte"
      localStorage.setItem('video-muted', JSON.stringify({ default: false }));
      localStorage.setItem('volume', '1');
    } else if (platform === 'youtube') {
      const now = Date.now();
      localStorage.setItem('yt-player-quality', JSON.stringify({
        data: JSON.stringify({ quality: 1080, previousQuality: 720 }), expiration: now + 30 * 864e5, creation: now }));
      localStorage.setItem('yt-player-volume', JSON.stringify({
        data: JSON.stringify({ volume: 100, muted: false }), expiration: now + 30 * 864e5, creation: now }));
    }
  } catch { /* armazenamento bloqueado: o player usa o padrao dele */ }

  // ---------------------------------------------------------------- o player
  let cur = null; // <video> sendo gravado
  let lastT = -1;
  let lastAdvanceAt = 0;
  let playingSince = 0;
  let decoded = { frames: 0, at: 0 };

  function visible(el) {
    if (!el || !el.isConnected) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const style = getComputedStyle(el);
    return style.visibility !== 'hidden' && style.display !== 'none' && style.opacity !== '0';
  }

  function score(v) {
    if (!v.videoWidth || v.readyState < 2) return 0;
    return (v.paused ? 1 : 10) * v.videoWidth * v.videoHeight;
  }

  function pickVideo() {
    let best = null;
    let bestScore = 0;
    for (const v of document.querySelectorAll('video')) {
      const s = score(v);
      if (s > bestScore) {
        bestScore = s;
        best = v;
      }
    }
    return best;
  }

  function adShowing() {
    if (platform === 'youtube') {
      const p = document.querySelector('#movie_player');
      return !!(p && (p.classList.contains('ad-showing') || p.classList.contains('ad-interrupting')));
    }
    if (platform === 'twitch') {
      return !!document.querySelector('[data-a-target="video-ad-label"], [data-a-target="video-ad-countdown"], '
        + '[data-test-selector="sad-overlay"]');
    }
    return false;
  }

  // Live fora do ar: o player mostra a tela de canal offline (Twitch), a live virou gravacao ou o canal nao tem
  // live agora (YouTube).
  function offlineMessage() {
    if (platform === 'twitch') {
      if (document.querySelector('.offline-embeds, .channel-status-info--offline')) return 'O canal não está ao vivo.';
      return '';
    }
    if (platform === 'youtube') {
      const p = document.querySelector('#movie_player');
      const slate = document.querySelector('.ytp-offline-slate');
      if (slate && visible(slate)) return 'A live ainda não começou ou já terminou.';
      // @canal/live sem live no ar: o YouTube mostra a pagina do canal, sem player
      if (!p && /\/live\/?$/.test(location.pathname) && document.readyState === 'complete'
        && !document.querySelector('video')) return 'O canal não está ao vivo agora.';
      if (cur && cur.ended && !adShowing()) return 'A live terminou.';
      return '';
    }
    if (platform === 'kick') {
      const text = (document.body && document.body.innerText) || '';
      if (!cur && /\boffline\b/i.test(text)) return 'O canal não está ao vivo.';
    }
    return '';
  }

  // O player saiu da live pedida: a Twitch leva o espectador para outra live quando o canal faz raid, e o YouTube
  // pode abrir outro video quando a live acaba. Gravar isso seria gravar outro streamer.
  const twitchChannel = platform === 'twitch'
    ? (new URLSearchParams(location.search).get('channel') || '').toLowerCase() : '';
  let youtubeHome = ''; // endereco da live quando ela comecou a tocar (depois dos redirecionamentos do proprio YouTube)
  const youtubeKey = () => {
    const v = new URLSearchParams(location.search).get('v');
    return location.pathname + (v ? `?v=${v}` : '');
  };

  function awayMessage() {
    if (twitchChannel) {
      const link = document.querySelector('a[href*="tt_content=channel_name"]');
      if (link) {
        try {
          const name = new URL(link.href).pathname.split('/').filter(Boolean)[0] || '';
          if (name && name.toLowerCase() !== twitchChannel) {
            return `O canal saiu do ar e o player foi para a live de ${name.slice(0, 40)} (raid).`;
          }
        } catch { /* link estranho: ignora */ }
      }
    }
    if (platform === 'youtube' && youtubeHome && youtubeKey() !== youtubeHome) return 'O YouTube saiu da live e abriu outro vídeo.';
    return '';
  }

  let away = false; // fora da live pedida: a imagem gravada fica preta e o som, mudo

  function errorMessage() {
    if (platform === 'youtube') {
      const el = document.querySelector('.ytp-error');
      if (el && visible(el)) return (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200) || 'O player mostrou um erro.';
    }
    if (platform === 'twitch') {
      // Aviso de conteudo sem o botao "Comecar a assistir": a Twitch so mostra a live para quem entrou numa conta
      // (visto em 20/11/2026 em lives de GTA VI com "Jogo apenas para adultos" + palavrao). O player assiste sem
      // conta, entao a live nunca toca: diz o motivo em vez de "carregando" ate o tempo acabar.
      const gate = document.querySelector('[data-a-target="content-classification-gate-overlay"]');
      if (gate && visible(gate)
        && !document.querySelector('[data-a-target="content-classification-gate-overlay-start-watching-button"]')
        && /\b(entrar|conta|log ?in|sign ?up|account)\b/i.test(gate.innerText || '')) {
        return 'A Twitch só mostra esta live para quem entrou numa conta (conteúdo para adultos). O Clipador assiste sem conta: escolha outra live ou grave a tela.';
      }
      const el = document.querySelector('[data-a-target="player-overlay-content-gate"], .content-overlay-gate');
      if (el && visible(el)) return (el.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200) || 'O player mostrou um erro.';
    }
    return '';
  }

  // Estado do player agora. "advancing": o tempo do video andou desde a ultima olhada.
  function playerState() {
    const v = cur;
    const now = performance.now();
    let advancing = false;
    if (v && v.readyState >= 2 && !v.paused) {
      if (lastT >= 0 && v.currentTime !== lastT) {
        advancing = true;
        lastAdvanceAt = now;
      } else if (lastAdvanceAt && now - lastAdvanceAt < 1500) {
        advancing = true; // olhadas seguidas no mesmo quadro: so conta parado depois de 1,5 s
      }
      lastT = v.currentTime;
    } else {
      lastT = v ? v.currentTime : -1;
    }
    const leftLive = awayMessage();
    away = !!leftLive;
    if (away) advancing = false; // o principal recarrega a live pedida depois de alguns segundos
    const offline = leftLive || offlineMessage();
    const error = offline ? '' : errorMessage();
    const ad = adShowing();
    let state = 'loading';
    let text = 'Abrindo a live…';
    if (offline && !advancing) {
      state = 'offline';
      text = offline;
    } else if (error && !advancing) {
      state = 'error';
      text = error;
    } else if (ad) {
      state = 'ad';
      text = 'Anúncio na live.';
    } else if (v && advancing) {
      state = 'playing';
      text = '';
    } else if (v && v.paused && v.readyState >= 2) {
      state = 'paused';
      text = 'O player pausou; tentando continuar…';
    } else if (v) {
      state = 'buffering';
      text = 'A live está carregando…';
    }
    if (mix) mix.gain.value = away ? 0 : HEADROOM;
    if (state === 'playing' && !youtubeHome && platform === 'youtube' && !ad) youtubeHome = youtubeKey();
    if (state === 'playing') {
      if (!playingSince) playingSince = now;
    } else {
      playingSince = 0;
    }
    return { platform, state, advancing, ad, width: v ? v.videoWidth : 0, height: v ? v.videoHeight : 0,
      message: text, playingFor: playingSince ? Math.round((now - playingSince) / 100) / 10 : 0 };
  }

  // Centro de um elemento visivel, em pixels da janela (para o clique de verdade do processo principal).
  function center(el) {
    if (!visible(el)) return null;
    const r = el.getBoundingClientRect();
    if (r.right < 0 || r.bottom < 0 || r.left > innerWidth || r.top > innerHeight) return null;
    return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  }

  const BUTTONS = [
    // pular anuncio (YouTube)
    '.ytp-skip-ad-button', '.ytp-ad-skip-button-modern', '.ytp-ad-skip-button',
    // aviso de conteudo / para maiores (Twitch)
    '[data-a-target="content-classification-gate-overlay-start-watching-button"]',
    '[data-a-target="player-overlay-mature-accept"]',
    // "ainda esta assistindo?" (YouTube)
    'yt-confirm-dialog-renderer #confirm-button button', 'tp-yt-paper-dialog #confirm-button',
    // player parado com o botao grande de play (YouTube)
    'button.ytp-large-play-button',
  ];

  // O que um espectador faria para continuar assistindo. Um clique por vez.
  function babysit() {
    const shown = cur || pickVideo();
    const playing = !!shown && !shown.paused;
    for (const selector of BUTTONS) {
      // o botao grande de play com o video tocando pausaria a live
      if (playing && selector === 'button.ytp-large-play-button') continue;
      const el = document.querySelector(selector);
      const point = el && center(el);
      if (point) {
        report('click', { ...point, what: selector.slice(0, 80) });
        break;
      }
    }
    for (const v of document.querySelectorAll('video')) {
      if (v.muted) v.muted = false;
      if (v.volume < 1) v.volume = 1;
    }
    const v = cur || pickVideo();
    if (v && v.paused && !v.ended && v.readyState >= 2) v.play().catch(() => {});
  }

  // ---------------------------------------------------------------- imagem e som
  let cfg = null;
  let canvas = null;
  let g2 = null;
  let actx = null;
  let mix = null;
  let dest = null;
  let analyser = null;
  let stream = null;
  let curSource = null;
  let curStream = null;
  const elementNodes = new WeakMap();
  let audioMode = '';
  let drawTimer = null;
  let pickTimer = null;

  function connectAudio() {
    if (curSource) {
      try {
        curSource.disconnect();
      } catch { /* ja desligado */ }
      curSource = null;
    }
    const v = cur;
    if (!v || !actx) return;
    try {
      let node = elementNodes.get(v);
      if (!node) {
        node = actx.createMediaElementSource(v); // o som do elemento passa a ir so para este grafo
        elementNodes.set(v, node);
      }
      node.connect(mix);
      curSource = node;
      audioMode = 'element';
      return;
    } catch (err) {
      report('log', `som pelo elemento falhou (${message(err)}); usando captureStream`);
    }
    try {
      if (!curStream) {
        curStream = v.captureStream();
        curStream.onaddtrack = () => connectAudio();
      }
      const tracks = curStream.getAudioTracks().filter((t) => t.readyState === 'live');
      if (!tracks.length) return;
      curSource = actx.createMediaStreamSource(new MediaStream(tracks));
      curSource.connect(mix);
      audioMode = 'capture';
    } catch (err) {
      report('log', `som do player indisponível: ${message(err)}`);
    }
  }

  function audioOk() {
    if (!curSource) return false;
    if (audioMode === 'element') return true;
    return !!curStream && curStream.getAudioTracks().some((t) => t.readyState === 'live');
  }

  function attach(v) {
    if (v !== cur) {
      cur = v;
      curStream = null;
      lastT = -1;
      decoded = { frames: 0, at: 0 };
      report('log', `player: vídeo ${v.videoWidth}x${v.videoHeight}`);
    }
    connectAudio();
  }

  function draw() {
    const v = cur;
    g2.fillStyle = '#000';
    if (v && !away && v.readyState >= 2 && v.videoWidth) {
      const W = canvas.width;
      const H = canvas.height;
      const s = Math.min(W / v.videoWidth, H / v.videoHeight);
      const w = Math.round(v.videoWidth * s);
      const h = Math.round(v.videoHeight * s);
      if (w < W || h < H) g2.fillRect(0, 0, W, H);
      try {
        g2.drawImage(v, Math.round((W - w) / 2), Math.round((H - h) / 2), w, h);
      } catch { /* quadro indisponivel neste instante */ }
    } else {
      g2.fillRect(0, 0, canvas.width, canvas.height);
    }
  }

  function setupMedia(c) {
    canvas = document.createElement('canvas'); // nunca entra no DOM: a pagina nao o enxerga
    canvas.width = c.width;
    canvas.height = c.height;
    g2 = canvas.getContext('2d', { alpha: false });
    g2.fillStyle = '#000';
    g2.fillRect(0, 0, c.width, c.height);
    actx = new AudioContext({ sampleRate: 48000 });
    mix = actx.createGain();
    mix.gain.value = HEADROOM;
    dest = actx.createMediaStreamDestination();
    dest.channelCount = 2;
    analyser = actx.createAnalyser();
    analyser.fftSize = 2048;
    mix.connect(dest);
    mix.connect(analyser); // NUNCA em actx.destination: nada vai para o alto-falante
    drawTimer = setInterval(draw, Math.round(1000 / c.fps));
    const [videoTrack] = canvas.captureStream(c.fps).getVideoTracks();
    const [audioTrack] = dest.stream.getAudioTracks();
    stream = new MediaStream([videoTrack, audioTrack]);
  }

  // ---------------------------------------------------------------- saude (como em recorder-page.js)
  const health = {
    ticks: 0, fps: 0, lowFpsFor: 0, audioDb: null, silentFor: 0, frozenFor: 0, blackFor: 0, black: false,
    prevLuma: null, lastDiff: Infinity, timer: null, meterTimer: null, sum: 0, count: 0,
  };
  let small = null;
  let smallCtx = null;
  let thumb = null;
  let thumbCtx = null;

  function sampleCanvas(withPreview) {
    if (!small) {
      small = document.createElement('canvas');
      small.width = 64;
      small.height = 36;
      smallCtx = small.getContext('2d', { willReadFrequently: true });
    }
    smallCtx.drawImage(canvas, 0, 0, 64, 36);
    const px = smallCtx.getImageData(0, 0, 64, 36).data;
    const luma = new Uint8Array(64 * 36);
    let sum = 0;
    let max = 0;
    for (let i = 0, j = 0; i < px.length; i += 4, j += 1) {
      const y = (px[i] * 54 + px[i + 1] * 183 + px[i + 2] * 19) >> 8;
      luma[j] = y;
      sum += y;
      if (y > max) max = y;
    }
    health.black = sum / luma.length < 8 && max < 32;
    let diff = Infinity;
    if (health.prevLuma) {
      let d = 0;
      for (let j = 0; j < luma.length; j += 1) d += Math.abs(luma[j] - health.prevLuma[j]);
      diff = d / luma.length;
    }
    health.prevLuma = luma;
    health.lastDiff = diff;
    if (withPreview) {
      const tw = PREVIEW_WIDTH;
      const th = Math.max(2, Math.round((tw * canvas.height) / canvas.width));
      if (!thumb) {
        thumb = document.createElement('canvas');
        thumbCtx = thumb.getContext('2d');
      }
      thumb.width = tw;
      thumb.height = th;
      thumbCtx.drawImage(canvas, 0, 0, tw, th);
      try {
        report('preview', thumb.toDataURL('image/jpeg', 0.6));
      } catch (err) {
        report('log', `prévia indisponível: ${message(err)}`);
      }
    }
  }

  // Quadros decodificados por segundo do <video> (a imagem nova que chega da plataforma).
  function sourceFps(dt) {
    const v = cur;
    if (!v || typeof v.getVideoPlaybackQuality !== 'function') return 0;
    const total = v.getVideoPlaybackQuality().totalVideoFrames;
    const fresh = decoded.at ? Math.max(0, total - decoded.frames) : 0;
    decoded = { frames: total, at: performance.now() };
    return Math.round((fresh / dt) * 10) / 10;
  }

  function startHealth() {
    health.meterTimer = setInterval(() => {
      const buffer = new Float32Array(analyser.fftSize);
      analyser.getFloatTimeDomainData(buffer);
      let s = 0;
      for (let i = 0; i < buffer.length; i += 1) s += buffer[i] * buffer[i];
      health.sum += s / buffer.length;
      health.count += 1;
    }, 200);
    let lastTick = performance.now();
    health.timer = setInterval(() => {
      const now = performance.now();
      const dt = Math.max(0.2, (now - lastTick) / 1000);
      lastTick = now;
      health.ticks += 1;
      if (actx && actx.state !== 'running') actx.resume().catch(() => {});
      health.fps = sourceFps(dt);
      try {
        sampleCanvas(health.ticks % PREVIEW_EVERY === 1);
      } catch (err) {
        report('log', `amostra da imagem falhou: ${message(err)}`);
      }
      const still = health.fps === 0 || health.lastDiff < 0.4;
      health.frozenFor = still ? health.frozenFor + dt : 0;
      health.lowFpsFor = health.fps < LOW_FPS ? health.lowFpsFor + dt : 0;
      health.blackFor = health.black ? health.blackFor + dt : 0;
      const ms = health.count ? health.sum / health.count : 0;
      health.sum = 0;
      health.count = 0;
      health.audioDb = ms > 0 ? Math.max(-100, Math.round(10 * Math.log10(ms) * 10) / 10) : -100;
      health.silentFor = health.audioDb < SILENT_DB ? health.silentFor + dt : 0;
      report('health', {
        fps: health.fps,
        lowFpsFor: Math.round(health.lowFpsFor),
        audioDb: health.audioDb,
        silentFor: Math.round(health.silentFor),
        frozenFor: Math.round(health.frozenFor),
        blackFor: Math.round(health.blackFor),
        black: health.black,
        sizeChanged: false,
        width: canvas.width,
        height: canvas.height,
        firstWidth: canvas.width,
        firstHeight: canvas.height,
      });
    }, 1000);
  }

  // ---------------------------------------------------------------- divisor em partes (como em recorder-page.js)
  let format = null;
  let bits = 0;
  let startedAt = 0;
  let firstIndex = 0;
  let nextIndex = 0;
  let nextTimer = null;
  let stopping = null; // null | 'stopped' | 'lost'
  let stopReason = '';
  let recording = false;
  const active = new Map();

  function pickFormat() {
    for (const [mime, ext, codec] of FORMATS) {
      if (MediaRecorder.isTypeSupported(mime)) return { mime, ext, codec };
    }
    return null;
  }

  async function detectEncoder(codec, width, height, fps) {
    if (typeof VideoEncoder !== 'function' || !VideoEncoder.isConfigSupported) return 'unknown';
    let name = 'avc1.640033';
    if (codec === 'vp9') name = 'vp09.00.10.08';
    else if (codec === 'vp8') name = 'vp8';
    const base = { codec: name, width, height, bitrate: bits, framerate: fps };
    for (const [prefer, answer] of [['prefer-hardware', 'hardware'], ['prefer-software', 'software']]) {
      try {
        const result = await VideoEncoder.isConfigSupported({ ...base, hardwareAcceleration: prefer });
        if (result && result.supported) return answer;
      } catch { /* configuracao recusada: tenta a seguinte */ }
    }
    return 'unknown';
  }

  async function beginRecording() {
    recording = true;
    format = pickFormat();
    if (!format) {
      report('error', { message: 'Este computador não tem um formato de gravação de vídeo compatível.' });
      return;
    }
    bits = cfg.videoBitsPerSecond;
    const encoder = await detectEncoder(format.codec, cfg.width, cfg.height, cfg.fps);
    if (stopping) return;
    report('started', { mime: format.mime, ext: format.ext, codec: format.codec, encoder, keyframeMs: KEYFRAME_MS,
      audio: true, cropped: false, channels: 2, captureWidth: cfg.width, captureHeight: cfg.height,
      width: cfg.width, height: cfg.height, fps: cfg.fps, bits, audioMode,
      source: { width: cur ? cur.videoWidth : 0, height: cur ? cur.videoHeight : 0 } });
    startedAt = performance.now();
    startHealth();
    openSegment();
  }

  function openSegment() {
    if (stopping || !stream) return;
    const index = nextIndex++;
    let rec;
    try {
      rec = new MediaRecorder(stream, { mimeType: format.mime, videoBitsPerSecond: bits, audioBitsPerSecond: 160_000,
        videoKeyFrameIntervalDuration: KEYFRAME_MS });
    } catch (err) {
      stopAll('lost', `O gravador não abriu um trecho novo: ${message(err)}`);
      return;
    }
    const seg = { index, rec, chain: Promise.resolve(), stopTimer: null };
    rec.ondataavailable = (event) => {
      const blob = event.data;
      if (!blob || !blob.size) return;
      seg.chain = seg.chain
        .then(async () => ipcRenderer.send('gravador:chunk', index, new Uint8Array(await blob.arrayBuffer())))
        .catch((err) => report('chunk-lost', { index, message: message(err) }));
    };
    rec.onstart = () => report('segment-open', { index, ext: format.ext });
    rec.onstop = () => {
      seg.chain.then(() => {
        active.delete(index);
        report('segment-closed', { index });
        if (stopping && active.size === 0) finishStop();
      });
    };
    rec.onerror = (event) => stopAll('lost', `Erro no gravador: ${message(event && event.error)}`);
    try {
      rec.start(1000);
    } catch (err) {
      stopAll('lost', `O gravador não começou o trecho: ${message(err)}`);
      return;
    }
    active.set(index, seg);
    seg.stopTimer = setTimeout(() => closeSegment(seg), (cfg.segmentSeconds + cfg.overlapSeconds) * 1000);
    const due = startedAt + (index - firstIndex + 1) * cfg.segmentSeconds * 1000;
    nextTimer = setTimeout(openSegment, Math.max(1000, due - performance.now()));
  }

  function closeSegment(seg) {
    clearTimeout(seg.stopTimer);
    try {
      if (seg.rec.state !== 'inactive') seg.rec.stop();
    } catch { /* ja parado */ }
  }

  function finishStop() {
    clearInterval(health.timer);
    clearInterval(health.meterTimer);
    clearInterval(drawTimer);
    clearInterval(pickTimer);
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    if (actx) actx.close().catch(() => {});
    report(stopping === 'lost' ? 'lost' : 'stopped', { message: stopReason });
  }

  function stopAll(kind, why) {
    if (stopping) return;
    stopping = kind;
    stopReason = why || '';
    clearTimeout(nextTimer);
    report('stopping', { reason: kind, message: stopReason });
    if (active.size === 0) {
      finishStop();
      return;
    }
    for (const seg of active.values()) closeSegment(seg);
  }

  // ---------------------------------------------------------------- inicio
  function start(c) {
    cfg = c;
    firstIndex = Number.isInteger(c.startIndex) && c.startIndex >= 0 ? c.startIndex : 0;
    nextIndex = firstIndex;
    cur = null; // o <video> visto antes do "start" e ligado de novo (com o som) pelo attach abaixo
    lastT = -1;
    try {
      setupMedia(c);
    } catch (err) {
      report('error', { message: `Não foi possível preparar a gravação do player: ${message(err)}` });
      return;
    }
    pickTimer = setInterval(() => {
      if (stopping) return;
      const v = pickVideo();
      if (v && v !== cur) attach(v);
      else if (cur && cur.readyState >= 2 && !audioOk()) connectAudio();
    }, 500);
  }

  let lastSent = '';
  let lastSentAt = 0;
  // Estado do player a cada 1 s (mudou, ou a cada 5 s) e, antes de gravar, a hora de comecar.
  setInterval(() => {
    if (stopping) return;
    if (!cfg) {
      // sem gravar ainda (o principal manda "start" depois do "ready"): acompanha o <video> mesmo assim
      const v = pickVideo();
      if (v) cur = v;
    }
    const st = playerState();
    const key = `${st.state}|${st.width}x${st.height}|${st.message}`;
    const now = performance.now();
    if (key !== lastSent || now - lastSentAt > 5000) {
      lastSent = key;
      lastSentAt = now;
      report('player', st);
    }
    if (cfg && !recording && st.state === 'playing' && cur && audioOk()) {
      const wantWidth = Math.min(1280, cfg.width);
      if (cur.videoWidth >= wantWidth || st.playingFor >= HIGH_RES_WAIT_S) {
        beginRecording().catch((err) => report('error', { message: `A gravação não começou: ${message(err)}` }));
      }
    }
  }, 1000);
  setInterval(() => {
    if (!stopping) babysit();
  }, 2000);

  ipcRenderer.on('gravador:command', (_event, command) => {
    if (!command || typeof command !== 'object') return;
    if (command.type === 'start' && !cfg && command.config && typeof command.config === 'object') start(command.config);
    else if (command.type === 'stop') {
      if (!recording) {
        // parado antes de comecar a gravar: nada a fechar
        stopping = command.kind === 'lost' ? 'lost' : 'stopped';
        stopReason = command.message || '';
        finishStop();
      } else {
        stopAll(command.kind === 'lost' ? 'lost' : 'stopped', command.message || '');
      }
    }
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => report('ready', { platform }), { once: true });
  } else {
    report('ready', { platform });
  }
})();
