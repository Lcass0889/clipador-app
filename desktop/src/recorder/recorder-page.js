'use strict';
// Pagina do gravador: captura a tela ou janela escolhida + o som do computador e grava em trechos sobrepostos.
//
// O trecho i comeca em i x segmento e para `overlap` segundos depois que o trecho i+1 comeca; por isso ha no
// maximo dois MediaRecorder ao mesmo tempo, os dois sobre a mesma captura. Os pedacos (1 s) vao para o
// processo principal, que escreve no disco; quando um trecho para, o principal avisa o backend.
//
// A area da live (quando escolhida) NAO e recortada aqui: o backend recorta cada parte ao fecha-la
// (clipador/live.py). Gerar uma faixa recortada aqui (MediaStreamTrackGenerator) faz o MediaRecorder do
// Chromium segurar audio e video por ~7 s a cada parte nova. Com area escolhida, a captura e maior e com mais
// bits, para o retangulo recortado manter a qualidade pedida.
//
// Saude da captura (painel e bandeja): a cada 1 s mede quadros por segundo, nivel do som, imagem parada ou
// preta e o tamanho real do quadro; a cada 5 s manda uma miniatura de 320 px da area da live. As regras de
// aviso (quanto tempo conta como problema) ficam no processo principal.
//
// Se a fonte some (janela fechada, tela desconectada) ou o codificador falha, a pagina fecha os trechos e
// avisa "lost": o processo principal reconecta numa janela nova, continuando a numeracao dos trechos.

(() => {
  const g = window.gravador;
  // H.264 primeiro: o Chromium usa o codificador de video da placa quando existe, e o arquivo e Matroska,
  // legivel enquanto ainda esta sendo escrito (o recorte de um momento marcado le o trecho aberto).
  // Perfil High (avc1.640033) quando o Chromium aceita; senao o H.264 padrao dele.
  const FORMATS = [
    ['video/x-matroska;codecs=avc1.640033,opus', 'mkv', 'avc1.640033'],
    ['video/x-matroska;codecs=avc1,opus', 'mkv', 'avc1'],
    ['video/webm;codecs=h264,opus', 'webm', 'h264'],
    ['video/webm;codecs=vp9,opus', 'webm', 'vp9'],
    ['video/webm;codecs=vp8,opus', 'webm', 'vp8'],
  ];
  const MAX_BITS = 20_000_000; // ~9 GB por hora no pior caso (imagem sempre em movimento)
  const KEYFRAME_MS = 2000; // quadro-chave a cada 2 s: base do corte rapido sem recodificar
  const SILENT_DB = -60;
  const LOW_FPS = 5;
  const PREVIEW_WIDTH = 320;
  const PREVIEW_EVERY = 5; // segundos

  let cfg = null;
  let stream = null;
  let format = null;
  let bits = 0;
  let startedAt = 0;
  let firstIndex = 0;
  let nextIndex = 0;
  let nextTimer = null;
  let stopping = null; // null | 'stopped' | 'lost'
  const active = new Map();

  const report = (type, data) => g.event(type, data);
  const message = (err) => (err && err.message) || String(err || 'erro desconhecido');
  const even = (n) => Math.max(2, Math.floor(n / 2) * 2);

  function pickFormat(hasAudio) {
    for (const [mime, ext, codec] of FORMATS) {
      const type = hasAudio ? mime : mime.replace(/,opus$/, '');
      if (MediaRecorder.isTypeSupported(type)) return { mime: type, ext, codec };
    }
    return null;
  }

  // Fracao da imagem que sobra depois do recorte (1 sem area escolhida).
  const kept = (c) => (c.crop ? c.crop.w * c.crop.h : 1);

  // Com area escolhida, captura grande o bastante para o recorte ficar perto da qualidade pedida (ate 4K).
  function captureSize(c) {
    if (!c.crop) return { width: c.width, height: c.height };
    return {
      width: Math.min(3840, Math.ceil(c.width / c.crop.w)),
      height: Math.min(2160, Math.ceil(c.height / c.crop.h)),
    };
  }

  async function capture(c) {
    const size = captureSize(c);
    // cursor 'never' e o pedido da especificacao para tirar o ponteiro do mouse da imagem. O Chromium do Electron 45
    // ainda o ignora (getSettings().cursor volta 'always' e o ponteiro aparece sobre a janela gravada); fica pedido
    // para valer quando o Chromium passar a aceitar, e o valor efetivo vai para o registro em start().
    const video = { width: { max: size.width }, height: { max: size.height }, frameRate: { max: c.fps },
      cursor: 'never' };
    // som da live como ele e: em estereo e sem os filtros de chamada de voz (ruido, eco, ganho automatico)
    const audio = { channelCount: { ideal: 2 }, echoCancellation: false, noiseSuppression: false,
      autoGainControl: false };
    try {
      // O processo principal responde com a fonte escolhida e o som do computador (loopback).
      return await navigator.mediaDevices.getDisplayMedia({ video, audio });
    } catch (err) {
      // Caminho antigo do Chromium para capturar uma fonte conhecida, sem seletor.
      report('log', `getDisplayMedia falhou (${message(err)}); tentando a captura direta`);
      const mandatory = { chromeMediaSource: 'desktop', chromeMediaSourceId: c.sourceId, maxWidth: size.width,
        maxHeight: size.height, maxFrameRate: c.fps };
      try {
        return await navigator.mediaDevices.getUserMedia({ video: { mandatory },
          audio: { mandatory: { chromeMediaSource: 'desktop' } } });
      } catch {
        return navigator.mediaDevices.getUserMedia({ video: { mandatory }, audio: false });
      }
    }
  }

  // Quem codifica o video: a placa (rapido, leve) ou o processador (pesa no PC numa live longa).
  // E uma estimativa: o MediaRecorder usa o mesmo caminho de codificacao que o VideoEncoder.
  async function detectEncoder(codec, width, height, fps) {
    if (typeof VideoEncoder !== 'function' || !VideoEncoder.isConfigSupported) return 'unknown';
    let name = 'avc1.640033';
    if (codec === 'vp9') name = 'vp09.00.10.08';
    else if (codec === 'vp8') name = 'vp8';
    const base = { codec: name, width: even(width || 1920), height: even(height || 1080), bitrate: bits,
      framerate: fps || 30 };
    for (const [prefer, answer] of [['prefer-hardware', 'hardware'], ['prefer-software', 'software']]) {
      try {
        const result = await VideoEncoder.isConfigSupported({ ...base, hardwareAcceleration: prefer });
        if (result && result.supported) return answer;
      } catch { /* configuracao recusada: tenta a seguinte */ }
    }
    return 'unknown';
  }

  // ---------------------------------------------------------------- saude da captura
  const health = {
    frames: 0, lastFrames: 0, lastTick: 0, ticks: 0,
    fps: 0, lowFpsFor: 0,
    audioDb: null, silentFor: 0,
    frozenFor: 0, blackFor: 0, black: false,
    width: 0, height: 0, firstWidth: 0, firstHeight: 0, sizeChanged: false,
    prevLuma: null, sampled: false,
    wantSample: false, wantPreview: false,
    timer: null, clone: null, audioStop: null, meter: null,
  };
  let small = null;
  let smallCtx = null;
  let thumb = null;
  let thumbCtx = null;

  function canvas(w, h) {
    if (typeof OffscreenCanvas === 'function') return new OffscreenCanvas(w, h);
    const el = document.createElement('canvas');
    el.width = w;
    el.height = h;
    return el;
  }

  // Retangulo da area da live dentro do quadro (o quadro inteiro sem area).
  function region(w, h) {
    const c = cfg.crop;
    if (!c) return { sx: 0, sy: 0, sw: w, sh: h };
    return { sx: Math.round(w * c.x), sy: Math.round(h * c.y), sw: Math.max(2, Math.round(w * c.w)),
      sh: Math.max(2, Math.round(h * c.h)) };
  }

  async function toDataUrl(cnv) {
    if (cnv.convertToBlob) {
      const blob = await cnv.convertToBlob({ type: 'image/jpeg', quality: 0.6 });
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(blob);
      });
    }
    return cnv.toDataURL('image/jpeg', 0.6);
  }

  // Um quadro (VideoFrame ou ImageBitmap): tamanho real, luminancia media, diferenca para o anterior e,
  // quando pedido, a miniatura da area da live.
  async function sampleFrame(frame, withPreview) {
    const w = frame.displayWidth || frame.width || 0;
    const h = frame.displayHeight || frame.height || 0;
    if (!w || !h) return;
    if (!health.firstWidth) {
      health.firstWidth = w;
      health.firstHeight = h;
    }
    if (w !== health.width || h !== health.height) {
      // diferente do tamanho do comeco da gravacao (a area da live, em fracoes, pode ter deixado de servir)
      const changed = Math.abs(w - health.firstWidth) > 2 || Math.abs(h - health.firstHeight) > 2;
      health.width = w;
      health.height = h;
      health.sizeChanged = changed;
      report('size', { captureWidth: w, captureHeight: h,
        width: cfg.crop ? Math.floor((w * cfg.crop.w) / 2) * 2 : w,
        height: cfg.crop ? Math.floor((h * cfg.crop.h) / 2) * 2 : h,
        changed, firstWidth: health.firstWidth, firstHeight: health.firstHeight });
    }
    const r = region(w, h);
    if (!small) {
      small = canvas(64, 36);
      smallCtx = small.getContext('2d', { willReadFrequently: true });
    }
    smallCtx.drawImage(frame, r.sx, r.sy, r.sw, r.sh, 0, 0, 64, 36);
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
    const mean = sum / luma.length;
    health.black = mean < 8 && max < 32;
    let diff = Infinity;
    if (health.prevLuma) {
      let d = 0;
      for (let j = 0; j < luma.length; j += 1) d += Math.abs(luma[j] - health.prevLuma[j]);
      diff = d / luma.length;
    }
    health.prevLuma = luma;
    health.sampled = true;
    health.lastDiff = diff;
    if (withPreview) {
      const tw = PREVIEW_WIDTH;
      const th = Math.max(2, Math.round((tw * r.sh) / r.sw));
      if (!thumb || thumb.width !== tw || thumb.height !== th) {
        thumb = canvas(tw, th);
        thumbCtx = thumb.getContext('2d');
      }
      thumbCtx.drawImage(frame, r.sx, r.sy, r.sw, r.sh, 0, 0, tw, th);
      toDataUrl(thumb).then((url) => report('preview', url)).catch(() => {});
    }
  }

  // Le os quadros de uma copia da faixa (sem interferir no gravador): conta os quadros e amostra um por segundo.
  function watchVideo(track) {
    if (typeof MediaStreamTrackProcessor !== 'function') return false;
    let reader;
    try {
      health.clone = track.clone();
      reader = new MediaStreamTrackProcessor({ track: health.clone, maxBufferSize: 2 }).readable.getReader();
    } catch (err) {
      report('log', `medidor de quadros indisponível: ${message(err)}`);
      if (health.clone) health.clone.stop();
      health.clone = null;
      return false;
    }
    (async () => {
      for (;;) {
        let result;
        try {
          result = await reader.read();
        } catch {
          break;
        }
        if (result.done) break;
        const frame = result.value;
        health.frames += 1;
        if (health.wantSample) {
          const withPreview = health.wantPreview;
          health.wantSample = false;
          health.wantPreview = false;
          try {
            await sampleFrame(frame, withPreview);
          } catch (err) {
            report('log', `amostra de quadro falhou: ${message(err)}`);
          }
        }
        frame.close();
      }
    })();
    return true;
  }

  // Nivel do som (RMS em dBFS) do que esta sendo gravado.
  function watchAudio(track) {
    try {
      const ctx = new AudioContext();
      const source = ctx.createMediaStreamSource(new MediaStream([track]));
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 2048;
      source.connect(analyser); // o analisador e lido mesmo sem saida: nada toca nos alto-falantes
      if (ctx.state === 'suspended') ctx.resume().catch(() => {});
      const buffer = new Float32Array(analyser.fftSize);
      let sum = 0;
      let count = 0;
      const timer = setInterval(() => {
        analyser.getFloatTimeDomainData(buffer);
        let s = 0;
        for (let i = 0; i < buffer.length; i += 1) s += buffer[i] * buffer[i];
        sum += s / buffer.length;
        count += 1;
      }, 200);
      health.meter = () => {
        const ms = count ? sum / count : 0;
        sum = 0;
        count = 0;
        return ms > 0 ? Math.max(-100, Math.round(10 * Math.log10(ms) * 10) / 10) : -100;
      };
      health.audioStop = () => {
        clearInterval(timer);
        ctx.close().catch(() => {});
      };
    } catch (err) {
      report('log', `medidor de som indisponível: ${message(err)}`);
    }
  }

  function startHealth(track, audioTrack) {
    const processor = watchVideo(track);
    if (audioTrack) watchAudio(audioTrack);
    let fallbackBusy = false;
    const fallbackCapture = !processor && typeof ImageCapture === 'function' ? new ImageCapture(track) : null;
    let lastStats = null;
    health.lastTick = performance.now();
    health.timer = setInterval(() => {
      const now = performance.now();
      const dt = Math.max(0.2, (now - health.lastTick) / 1000);
      health.lastTick = now;
      health.ticks += 1;
      const withPreview = health.ticks % PREVIEW_EVERY === 1;
      let fresh = 0; // quadros novos neste segundo (null = nao da para medir)
      if (processor) {
        fresh = health.frames - health.lastFrames;
        health.lastFrames = health.frames;
        health.fps = Math.round((fresh / dt) * 10) / 10;
        health.wantSample = true;
        if (withPreview) health.wantPreview = true;
      } else {
        const stats = track.stats; // Chromium recente: contagem de quadros entregues
        if (stats && typeof stats.deliveredFrames === 'number') {
          const total = stats.deliveredFrames + (stats.discardedFrames || 0);
          fresh = lastStats === null ? 0 : total - lastStats;
          lastStats = total;
          health.fps = Math.round((fresh / dt) * 10) / 10;
        } else {
          fresh = null;
          health.fps = null;
        }
        if (fallbackCapture && !fallbackBusy) {
          fallbackBusy = true;
          fallbackCapture.grabFrame()
            .then((bitmap) => sampleFrame(bitmap, withPreview).finally(() => bitmap.close()))
            .catch(() => {})
            .finally(() => {
              fallbackBusy = false;
            });
        }
      }
      // Parada: nenhum quadro novo, ou quadros iguais ao anterior (a fonte so repete a mesma imagem)
      const still = fresh === 0 || (health.sampled && health.lastDiff < 0.4);
      health.frozenFor = still ? health.frozenFor + dt : 0;
      health.lowFpsFor = health.fps !== null && health.fps < LOW_FPS ? health.lowFpsFor + dt : 0;
      health.blackFor = health.black ? health.blackFor + dt : 0;
      if (health.meter) {
        health.audioDb = health.meter();
        health.silentFor = health.audioDb < SILENT_DB ? health.silentFor + dt : 0;
      }
      report('health', {
        fps: health.fps,
        lowFpsFor: Math.round(health.lowFpsFor),
        audioDb: health.audioDb,
        silentFor: Math.round(health.silentFor),
        frozenFor: Math.round(health.frozenFor),
        blackFor: Math.round(health.blackFor),
        black: health.black,
        sizeChanged: health.sizeChanged,
        width: health.width,
        height: health.height,
        firstWidth: health.firstWidth,
        firstHeight: health.firstHeight,
      });
    }, 1000);
  }

  function stopHealth() {
    clearInterval(health.timer);
    health.timer = null;
    if (health.clone) health.clone.stop();
    health.clone = null;
    if (health.audioStop) health.audioStop();
    health.audioStop = null;
    health.meter = null;
  }

  // ---------------------------------------------------------------- gravacao
  async function start(c) {
    cfg = c;
    firstIndex = Number.isInteger(c.startIndex) && c.startIndex >= 0 ? c.startIndex : 0;
    nextIndex = firstIndex;
    try {
      stream = await capture(c);
    } catch (err) {
      report('error', { message: `Não foi possível capturar a tela: ${message(err)}` });
      return;
    }
    const [track] = stream.getVideoTracks();
    const [audioTrack] = stream.getAudioTracks();
    format = pickFormat(!!audioTrack);
    if (!track || !format) {
      stream.getTracks().forEach((t) => t.stop());
      report('error', { message: 'Este computador não tem um formato de gravação de vídeo compatível.' });
      return;
    }
    // A janela gravada foi fechada (ou a tela desconectada): o principal tenta reconectar.
    track.addEventListener('ended', () => stopAll('lost', 'A tela ou janela gravada deixou de existir.'));
    track.addEventListener('mute', () => report('log', 'a faixa de vídeo ficou muda (sem quadros novos)'));
    if (audioTrack) audioTrack.addEventListener('ended', () => report('log', 'a faixa de som terminou'));
    // mais bits quando so uma parte da imagem vai ficar (o recorte tem de manter a qualidade pedida)
    bits = Math.min(MAX_BITS, Math.round(c.videoBitsPerSecond / kept(c)));
    const settings = track.getSettings();
    if (settings.cursor && settings.cursor !== 'never') {
      report('log', `o ponteiro do mouse entra na imagem quando passa sobre a fonte (cursor "${settings.cursor}": `
        + 'esta versão do Chromium não aceita escondê-lo)');
    }
    const width = settings.width || 0;
    const height = settings.height || 0;
    const fps = Math.round(settings.frameRate || 0);
    const encoder = await detectEncoder(format.codec, width, height, fps || c.fps);
    if (stopping) return; // parado enquanto testava o codificador
    report('started', { mime: format.mime, ext: format.ext, codec: format.codec, encoder, keyframeMs: KEYFRAME_MS,
      audio: !!audioTrack, cropped: !!c.crop,
      channels: audioTrack ? audioTrack.getSettings().channelCount || 0 : 0,
      captureWidth: width, captureHeight: height,
      width: c.crop ? Math.floor((width * c.crop.w) / 2) * 2 : width,
      height: c.crop ? Math.floor((height * c.crop.h) / 2) * 2 : height,
      fps, bits });
    startedAt = performance.now();
    startHealth(track, audioTrack);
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
      // em ordem: o pedaco seguinte so sai depois do anterior
      seg.chain = seg.chain
        .then(async () => g.chunk(index, new Uint8Array(await blob.arrayBuffer())))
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
    // Erro do codificador (a placa de video reiniciou, por exemplo): o principal reconecta.
    rec.onerror = (event) => stopAll('lost', `Erro no gravador: ${message(event && event.error)}`);
    try {
      rec.start(1000);
    } catch (err) {
      stopAll('lost', `O gravador não começou o trecho: ${message(err)}`);
      return;
    }
    active.set(index, seg);
    seg.stopTimer = setTimeout(() => closeSegment(seg), (cfg.segmentSeconds + cfg.overlapSeconds) * 1000);
    // o proximo trecho e marcado pelo relogio da gravacao, sem acumular atraso
    const due = startedAt + (index - firstIndex + 1) * cfg.segmentSeconds * 1000;
    nextTimer = setTimeout(openSegment, Math.max(1000, due - performance.now()));
  }

  function closeSegment(seg) {
    clearTimeout(seg.stopTimer);
    try {
      if (seg.rec.state !== 'inactive') seg.rec.stop();
    } catch { /* ja parado */ }
  }

  let stopReason = '';
  function finishStop() {
    stopHealth();
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    report(stopping === 'lost' ? 'lost' : 'stopped', { message: stopReason });
  }

  // kind: 'stopped' (pedido do usuario) ou 'lost' (a fonte ou o gravador falharam; o principal reconecta)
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

  g.onCommand((command) => {
    if (command.type === 'start' && !cfg) start(command.config);
    else if (command.type === 'stop') stopAll(command.kind === 'lost' ? 'lost' : 'stopped', command.message || '');
  });
  report('ready', null);
})();
