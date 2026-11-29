'use strict';
// Gravacao de live pelo programa (backend: clipador/live.py e /api/lives). Contrato: docs/gravacao-contrato-v2.md.
//
// O painel cria a gravacao no backend e chama start(); daqui em diante tudo acontece no processo principal,
// para a gravacao sobreviver a recargas do painel e a janela fechada na bandeja:
// - uma janela oculta (recorder/recorder.html), numa sessao propria sem rede, captura a fonte escolhida + o
//   som do computador e grava trechos sobrepostos;
// - os pedacos chegam aqui e vao para <dados>/lives/<id>/seg-NNNN.mkv;
// - cada trecho aberto ou fechado e avisado ao backend, que remonta os fechados e os poe no pipeline;
// - F8 (global) marca o momento; Shift+F8 e Ctrl+F8 marcam lances curtos e longos; Ctrl+Shift+F8 desfaz;
// - a cada 5 s um sinal de vida vai ao backend, numa fila propria (uma queda do backend nao derruba a sessao);
// - cada marca vai antes para o diario local (marks.jsonl) e depois para o backend, numa fila propria com
//   novas tentativas: nenhuma marca se perde se o backend estiver fora do ar;
// - se a fonte, o gravador ou a placa de video caem, a gravacao entra em "reconectando" e recria a captura,
//   continuando a numeracao dos trechos e o relogio da sessao.
// O relogio da gravacao e este processo (monotonico): o trecho 0 comeca no instante 0.
//
// Modo "Link da live" (sourceUrl em vez de sourceId): em vez de capturar a tela, uma janela oculta propria
// (nunca mostrada, numa sessao em memoria sem permissoes) abre o player da plataforma como um espectador, e o
// preload dela (player-preload.js) grava a imagem e o som do <video> que toca. Nada sai no alto-falante (a janela
// e muda e o som vai direto do elemento para a gravacao) e a janela do Clipador pode ficar minimizada ou na
// bandeja. O resto e o mesmo: trechos, marcas, sinal de vida, saude e bandeja. A "reconexao" do modo link e
// recarregar o player; uma live fora do ar por mais de 3 min encerra a gravacao sozinha.

const {
  app, BrowserWindow, desktopCapturer, globalShortcut, ipcMain, powerMonitor, powerSaveBlocker, session,
} = require('electron');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { execFile } = require('node:child_process');
const log = require('./log');
const { UserError } = require('./errors');
const { parseLiveUrl, isPlatformUrl } = require('./link-source');

const PARTITION = 'clipador-gravador'; // sem "persist:": nada fica gravado no perfil
const PAGE = path.join(__dirname, 'recorder', 'recorder.html');
const PRELOAD = path.join(__dirname, 'recorder-preload.js');
// Modo link: sessao propria do player (sem "persist:": cookies e cache da plataforma somem ao sair)
const PLAYER_PARTITION = 'clipador-player';
const PLAYER_PRELOAD = path.join(__dirname, 'player-preload.js');
const PLAYER_TITLE = 'Player do Clipador'; // fixo: a janela nunca aparece na lista de fontes
const LINK_START_TIMEOUT_MS = 120_000; // abrir a pagina, passar o anuncio inicial e chegar na resolucao alta
const LINK_OFFLINE_FAIL_S = 12; // abrindo o player: fora do ar por este tempo e a tentativa desiste
const LINK_ERROR_FAIL_S = 20; // abrindo o player: erro na tela por este tempo e a tentativa desiste
const MAX_CHUNK_BYTES = 32 * 1024 ** 2; // um pedaco de 1 s nunca chega perto disto (20 Mb/s = 2,5 MB)
const CLICK_EVERY_MS = 1500;
const PLAYER_STATES = new Set(['loading', 'playing', 'ad', 'buffering', 'paused', 'offline', 'error']);
// Atalhos globais (contrato, secao 4). O registrado de verdade aparece no estado; null = outro programa usa.
// F9 e F10 marcam o momento (1 min antes) ja com o rotulo: marcar e rotular de uma vez (playbook GTA 6, 5B item 6).
const SHORTCUTS = Object.freeze({
  mark: 'F8', short: 'Shift+F8', long: 'Ctrl+F8', undo: 'Ctrl+Shift+F8', bug: 'F9', police: 'F10',
});
// Rotulo de cada atalho com rotulo; vai para a marca e chega ao Claude como dica do lance.
const SHORTCUT_LABELS = Object.freeze({ bug: 'Bug', police: 'Polícia' });
const MARK_KEY = SHORTCUTS.mark;
// Quanto antes e depois da tecla entra no recorte de cada tipo de marca.
const PRESETS = Object.freeze({
  mark: { before: 60, after: 20 },
  short: { before: 30, after: 10 },
  long: { before: 180, after: 30 },
});
const QUALITY = {
  '720p30': { width: 1280, height: 720, fps: 30, videoBitsPerSecond: 5_000_000 },
  '1080p30': { width: 1920, height: 1080, fps: 30, videoBitsPerSecond: 8_000_000 },
  '1080p60': { width: 1920, height: 1080, fps: 60, videoBitsPerSecond: 12_000_000 },
};
const AUDIO_BITS = 160_000;
const MIN_FREE_BYTES = 2 * 1024 ** 3; // o mesmo minimo do backend
const START_TIMEOUT_MS = 20_000;
const STOP_TIMEOUT_MS = 20_000;
const ABORT_WAIT_MS = 1_500; // captura cancelada enquanto subia: espera curta pela pagina, que pode nem ter carregado
const LOST_WAIT_MS = 8_000; // quanto esperar a pagina fechar os trechos depois de perder a fonte
const HEARTBEAT_MS = 5_000;
const TICK_MS = 2_000; // estado vivo para o painel e a bandeja
const MARK_WAIT_MS = 4_000; // quanto markMoment espera o backend antes de responder "enviando"
const MARK_RETRY_S = [2, 5, 15, 30];
const RECONNECT_S = [2, 5, 15, 30];
// Janela fora da lista do Windows, com a imagem parada, por este tempo: conta como fechada (ver _tick)
const SOURCE_GONE_S = 12;
const BACKLOG_WARN_BYTES = 256 * 1024 ** 2;
const MIN_SEGMENT_S = 1; // trecho mais curto que isto (aberto e logo cortado) e descartado

// Limites dos avisos de saude e da reconexao (segundos). O teste de fumaca encurta alguns.
const DEFAULT_LIMITS = Object.freeze({
  noChunkS: 5, // sem pedaco de video chegando
  lowFpsS: 10, // menos de 5 quadros por segundo
  silentS: 30, // abaixo de -60 dBFS
  frozenS: 60, // imagem parada
  blackS: 60, // imagem preta
  watchdogS: 20, // sem pedaco nenhum: a captura travou, reconecta
  reconnectGiveUpS: 600, // a fonte nao voltou: encerra
  undoS: 10, // janela para desfazer a ultima marca
  lowHoursLeft: 1,
  playerStallS: 15, // modo link: o tempo do video parado (ou o <video> sumiu) por isto: recarrega o player
  liveOfflineS: 180, // modo link: a live fora do ar por isto: a gravacao termina sozinha
});

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const mono = () => performance.now();

function clock(seconds) {
  const t = Math.max(0, Math.floor(seconds));
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = String(t % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

function duration(seconds) {
  const s = Math.round(seconds);
  return s < 90 ? `${s} s` : `${Math.round(s / 60)} min`;
}

function segmentName(index, ext) {
  return `seg-${String(index).padStart(4, '0')}.${ext}`;
}

// Mensagem de erro do backend (FastAPI: {"detail": "..."}). A rota que nao existe responde "Not Found".
async function readDetail(res) {
  const text = await res.text().catch(() => '');
  try {
    const body = JSON.parse(text);
    if (body && typeof body.detail === 'string') return body.detail;
  } catch { /* nao era JSON */ }
  return text.slice(0, 200);
}

function apiError(message, status, detail) {
  const err = new UserError(message);
  err.status = status;
  // rota ainda nao implementada no backend (o teste de fumaca relata em vez de falhar)
  err.routeMissing = status === 405 || (status === 404 && detail === 'Not Found');
  return err;
}

const EMPTY_SHORTCUTS = Object.freeze({ mark: null, short: null, long: null, undo: null, bug: null, police: null });

// Partida cancelada pelo usuario (botao Cancelar em "Preparando o gravador"): o painel nao mostra como erro.
function cancelledError() {
  const err = new UserError('A gravação foi cancelada antes de começar.');
  err.cancelled = true;
  return err;
}

class LiveRecorder {
  // ctx: { api, getDataDir(), notify({title, body, silent}), onChange(state), flash(), ffprobe }
  constructor(ctx) {
    this.ctx = ctx;
    this.win = null;
    this.status = 'idle'; // idle | starting | recording | reconnecting | stopping
    this.run = null;
    this.last = null; // resumo da ultima gravacao (para o painel depois de parar)
    this.sessionReady = false;
    this.playerSessionReady = false;
    this.limits = { ...DEFAULT_LIMITS };
    ipcMain.on('gravador:event', (event, type, data) => {
      if (this._fromRecorder(event)) this._onEvent(type, data);
    });
    ipcMain.on('gravador:chunk', (event, index, bytes) => {
      if (this._fromRecorder(event)) this._onChunk(index, bytes);
    });
    // Suspensao, bloqueio e desligamento do Windows (C10).
    powerMonitor.on('lock-screen', () => this._onLock(true));
    powerMonitor.on('unlock-screen', () => this._onLock(false));
    powerMonitor.on('suspend', () => this._onSuspend());
    powerMonitor.on('resume', () => this._onResume());
    powerMonitor.on('shutdown', () => this.emergencyStop('desligamento'));
  }

  isActive() {
    return this.status !== 'idle';
  }

  // Avisos nativos durante a gravacao: sem som sempre; com a tela inteira na captura, nenhum balao (entraria no
  // video). O menu da bandeja e os avisos do proprio Windows nao ficam protegidos. No modo link nada do PC entra
  // na gravacao (nem imagem nem som): os avisos ficam normais.
  noticeMode() {
    if (this.status === 'idle' || !this.run) return 'none';
    const kind = this._sourceKind(this.run);
    if (kind === 'link') return 'none';
    return kind === 'screen' ? 'hidden' : 'silent';
  }

  powerBlockId() {
    return this.run && Number.isInteger(this.run.powerBlock) ? this.run.powerBlock : null;
  }

  _sourceKind(run) {
    if (run.source && run.source.kind === 'link') return 'link';
    return run.source && String(run.source.id).startsWith('screen:') ? 'screen' : 'window';
  }

  _isLink(run) {
    return !!run && !!run.source && run.source.kind === 'link';
  }

  // Estado do player para o painel (modo link): { platform, state, width, height, message }.
  _playerState(run) {
    if (!this._isLink(run)) return null;
    const p = run.player;
    if (!p) return { platform: run.source.platform, state: 'loading', width: 0, height: 0, message: 'Abrindo a live…' };
    return { platform: run.source.platform, state: p.state, width: p.width, height: p.height, message: p.message };
  }

  // Relogio da sessao em segundos: deslocamento da retomada + tempo monotonico desde o trecho 0 desta execucao
  // + o tempo em que o computador ficou suspenso.
  _now(run = this.run) {
    if (!run) return 0;
    if (!run.t0) return run.offset;
    return run.offset + (mono() - run.t0) / 1000 + run.skew;
  }

  state() {
    const r = this.run;
    const base = {
      status: this.status,
      shortcut: r ? r.shortcuts.mark : null,
      shortcuts: r ? { ...r.shortcuts } : { ...EMPTY_SHORTCUTS },
      last: this.last,
      health: null,
      disk: null,
      rate: 0,
      preview: '',
      lastMark: null,
      pendingMarks: 0,
      reconnect: null,
      canUndo: false,
      player: null,
    };
    if (!r) return base;
    const health = this._health(r);
    return {
      ...base,
      sessionId: r.sessionId,
      // continuacao de uma sessao que ja existia (o painel nunca apaga uma destas ao cancelar a partida)
      resumed: r.resumed === true,
      title: r.title,
      sourceName: r.sourceName,
      sourceKind: this._sourceKind(r),
      sourceUrl: this._isLink(r) ? r.source.url : null,
      player: this._playerState(r),
      quality: r.quality,
      elapsed: Math.round(this._now(r) * 10) / 10,
      bytes: r.bytes,
      segments: r.files.size,
      marks: r.marks,
      audio: r.info ? r.info.audio : null,
      cropped: r.info ? r.info.cropped : false,
      width: r.info ? r.info.width : 0,
      height: r.info ? r.info.height : 0,
      fps: r.info ? r.info.fps : 0,
      warning: health.warnings[0] || '',
      error: r.error,
      health,
      disk: this._disk(r),
      rate: Math.round(this._rate(r)),
      preview: r.preview,
      lastMark: r.lastMark ? { ...r.lastMark } : null,
      pendingMarks: r.markQueue.length,
      reconnect: r.reconnect ? {
        attempt: r.reconnect.attempt,
        nextInMs: r.reconnect.nextAt ? Math.max(0, Math.round(r.reconnect.nextAt - mono())) : 0,
        reason: r.reconnect.reason,
      } : null,
      canUndo: this._canUndo(r),
    };
  }

  // ------------------------------------------------------------------ fontes
  async listSources() {
    const sources = await desktopCapturer.getSources({
      types: ['screen', 'window'],
      thumbnailSize: { width: 320, height: 180 },
      fetchWindowIcons: false,
    });
    return sources
      // o proprio Clipador e camadas invisiveis (sobreposicoes da NVIDIA, do cursor, do Windows) nao sao fontes
      .filter((s) => s.name && !/^Clipador$|Gravador do Clipador|Player do Clipador|overlay|^Program Manager$/i.test(s.name))
      .map((s) => ({
        id: s.id,
        name: s.name,
        kind: s.id.startsWith('screen:') ? 'screen' : 'window',
        thumbnail: s.thumbnail && !s.thumbnail.isEmpty() ? s.thumbnail.toDataURL() : '',
      }));
  }

  // Miniatura grande de uma fonte, para escolher a area da live.
  async preview(sourceId) {
    const sources = await desktopCapturer.getSources({
      types: ['screen', 'window'],
      thumbnailSize: { width: 1280, height: 720 },
      fetchWindowIcons: false,
    });
    const source = sources.find((s) => s.id === sourceId);
    if (!source) throw new UserError('A tela ou janela escolhida não está mais disponível. Atualize a lista.');
    const size = source.thumbnail.getSize();
    return { image: source.thumbnail.toDataURL(), width: size.width, height: size.height };
  }

  // A fonte da gravacao, de novo: o mesmo id; senao uma janela com o mesmo titulo; numa tela, a mesma tela
  // ou a primeira.
  async _findSource(run) {
    if (this._isLink(run)) return run.source; // o link e sempre o mesmo: a tentativa recarrega o player
    const sources = await desktopCapturer.getSources({ types: ['screen', 'window'], thumbnailSize: { width: 0, height: 0 } });
    const want = run.source;
    const same = sources.find((s) => s.id === want.id);
    if (same) return same;
    if (String(want.id).startsWith('screen:')) {
      return sources.find((s) => s.id.startsWith('screen:') && s.display_id && s.display_id === want.display_id)
        || sources.find((s) => s.id.startsWith('screen:')) || null;
    }
    const byName = sources.filter((s) => s.id.startsWith('window:') && s.name === want.name);
    if (byName.length) return byName[0];
    // titulo que muda um pouco (o navegador poe o nome da aba): mesmo comeco, ate o primeiro " - "
    const head = String(want.name || '').split(/ [-–—|] /)[0].trim();
    if (head.length >= 6) {
      return sources.find((s) => s.id.startsWith('window:') && s.name.startsWith(head)) || null;
    }
    return null;
  }

  // A tela ou janela escolhida no painel (precisa estar na lista do Windows agora).
  async _captureSource(sourceId) {
    const sources = await desktopCapturer.getSources({ types: ['screen', 'window'], thumbnailSize: { width: 0, height: 0 } });
    const source = sources.find((s) => s.id === sourceId);
    if (!source) throw new UserError('A tela ou janela escolhida não está mais disponível. Atualize a lista.');
    return source;
  }

  // Modo link: a "fonte" e o link da live, ja conferido (link-source.js).
  _linkSource(sourceUrl) {
    const link = parseLiveUrl(sourceUrl);
    return { kind: 'link', id: `link:${link.platform}`, name: link.label, ...link };
  }

  // ------------------------------------------------------------------ inicio
  async start(opts) {
    if (this.isActive()) throw new UserError('Já existe uma gravação em andamento. Pare a atual antes.');
    const quality = QUALITY[opts.quality] ? opts.quality : '1080p30';
    const folder = path.join(this.ctx.getDataDir(), 'lives', String(opts.sessionId));
    fs.mkdirSync(folder, { recursive: true });
    const free = await this._checkDisk(folder, true);
    const source = opts.sourceUrl ? this._linkSource(opts.sourceUrl) : await this._captureSource(opts.sourceId);
    const link = source.kind === 'link';

    this.status = 'starting';
    this.last = null;
    this.run = {
      sessionId: opts.sessionId,
      title: opts.title || '',
      sourceName: opts.sourceName || source.name,
      source,
      quality,
      folder,
      segmentSeconds: opts.segmentSeconds,
      overlapSeconds: opts.overlapSeconds,
      // captura o som e silencia a saida de som do PC inteiro: ninguem pede por padrao (nem o teste de fumaca)
      muteLocal: opts.muteLocal === true,
      // area da live dentro da fonte (fracoes 0..1), ou a fonte inteira; no modo link a imagem ja e so o player
      crop: link ? null : (opts.crop || null),
      player: null, // modo link: ultimo estado do player { state, width, height, message, advancing, at }
      lastAdvanceAt: 0, // modo link: ultima vez que o tempo do video andou
      offlineSince: 0, // modo link: desde quando a live esta fora do ar (0 = no ar)
      ad: null, // modo link: anuncio passando { start } (relogio da sessao)
      resumed: opts.resumed === true,
      offset: Number(opts.offset) > 0 ? Number(opts.offset) : 0, // relogio da sessao retomada
      nextIndex: Number.isInteger(opts.startIndex) && opts.startIndex > 0 ? opts.startIndex : 0,
      t0: 0,
      skew: 0,
      bytes: 0,
      marks: 0,
      files: new Map(), // index -> { name, start, stream, written, closed, duration, damaged, sent }
      pending: [], // trechos fechados junto com uma parada ou queda (decididos em _finish ou na reconexao)
      info: null,
      pageHealth: null,
      preview: '',
      diskFree: free,
      rateSamples: [],
      lastChunkAt: 0,
      lostChunks: 0,
      backlog: 0,
      locked: false,
      error: '',
      noAudio: false,
      shortcuts: { ...EMPTY_SHORTCUTS },
      chain: Promise.resolve(),
      markQueue: [],
      markTimer: null,
      markRetry: 0,
      markPump: null,
      markInFlight: null,
      flushing: false,
      lastEntry: null,
      lastMark: null,
      heartbeat: null,
      hbBusy: false,
      reconnect: null,
      reconnectTimer: null,
      suspended: null,
      page: null,
      timers: [],
      powerBlock: null,
      keyframeProbe: 'pending',
      stopReason: 'stopped',
      stopMessage: '',
    };
    const run = this.run;
    this._loadJournal(run); // marcas de uma execucao anterior desta sessao que nao chegaram ao backend
    this._emit();

    try {
      if (link) this._preparePlayerSession();
      else this._prepareSession();
      await this._launch(run, source);
    } catch (err) {
      log.warn('a gravação não começou:', err.message);
      // So mexe no estado se esta partida ainda e a atual (D1): cancelada, o _finish cuida dela; e uma gravacao
      // nova, comecada nesse meio tempo, nao pode perder a janela nem o estado.
      if (this.run === run && this.status === 'starting') {
        this._dropWindow(run.win);
        this.status = 'idle';
        this.run = null;
        this._emit();
      } else if (this.run !== run) {
        this._dropWindow(run.win);
      }
      if (run.cancelled) throw cancelledError();
      throw err.userFacing ? err : new UserError(`A gravação não começou: ${err.message}`);
    }
    if (this.run !== run || this.status !== 'starting') {
      // cancelada enquanto a captura subia: nada de teclas, intervalos nem bloqueio de suspensao (o _finish ja
      // soltou tudo ou vai soltar)
      if (this.run !== run) this._dropWindow(run.win);
      throw cancelledError();
    }

    this.status = 'recording';
    this._registerShortcuts(run);
    // o PC nao entra em suspensao sozinho no meio da live (a tela pode apagar)
    try {
      run.powerBlock = powerSaveBlocker.start('prevent-app-suspension');
    } catch (err) {
      log.warn('não foi possível impedir a suspensão do computador:', err.message);
    }
    run.timers.push(setInterval(() => {
      this._checkDisk(run.folder, false).then((bytes) => {
        if (bytes !== null) run.diskFree = bytes;
      }).catch((err) => this.stop('interrupted', err.message));
    }, 20_000));
    run.timers.push(setInterval(() => this._heartbeat(run), HEARTBEAT_MS));
    run.timers.push(setInterval(() => this._tick(run), TICK_MS));
    this._heartbeat(run);
    if (run.markQueue.length) this._pumpMarks(run);
    if (link) log.info(`gravação ${run.sessionId}: modo link, ${run.source.url} tocando oculto e mudo no player do Clipador`);
    log.info(`gravação ${run.sessionId} ${run.resumed ? 'retomada' : 'começou'}: ${run.sourceName} (${quality}, captura `
      + `${run.info.captureWidth}x${run.info.captureHeight}${run.info.cropped ? ` → área ${run.info.width}x${run.info.height}` : ''}, `
      + `${(run.info.bits / 1e6).toFixed(1)} Mb/s, ${run.info.mime}, codificador ${run.info.encoder} `
      + `(GPU: ${run.info.gpuVideoEncode || '?'}), `
      + `${run.info.audio ? `som com ${run.info.channels || '?'} canal(is)` : 'sem som'}`
      + `${run.resumed ? `, a partir do trecho ${run.nextIndex} em ${clock(run.offset)}` : ''})`);
    this._emit();
    return this.state();
  }

  // Continua uma gravacao interrompida (POST /resume) ou, durante a reconexao, troca a fonte da mesma sessao.
  async resumeRecording(opts) {
    const run = this.run;
    if (run && this.status === 'reconnecting' && opts.sessionId === run.sessionId) {
      // trocar a fonte no meio da reconexao: so dentro do mesmo modo (o motor guardou como a live e capturada)
      if (!!opts.sourceUrl !== this._isLink(run)) {
        throw new UserError(this._isLink(run)
          ? 'Esta gravação é pelo link da live. Para gravar uma tela ou janela, pare e comece outra gravação.'
          : 'Esta gravação é de uma tela ou janela. Para gravar pelo link da live, pare e comece outra gravação.');
      }
      const source = opts.sourceUrl ? this._linkSource(opts.sourceUrl) : await this._captureSource(opts.sourceId);
      run.source = source;
      run.sourceName = opts.sourceName || source.name;
      if (this._isLink(run)) {
        run.offlineSince = 0;
        run.player = null;
      } else if (opts.crop !== undefined) {
        run.crop = opts.crop;
      }
      clearTimeout(run.reconnectTimer);
      await this._tryReconnect(run);
      return this.state();
    }
    if (this.isActive()) throw new UserError('Já existe uma gravação em andamento. Pare a atual antes.');
    let res;
    try {
      res = await this.ctx.api.sendJson('POST', `/api/lives/${opts.sessionId}/resume`, {});
    } catch {
      throw new UserError('O Clipador não respondeu. Tente de novo em alguns segundos.');
    }
    if (!res.ok) {
      const detail = await readDetail(res);
      throw apiError(detail && detail !== 'Not Found' ? detail : 'Não foi possível continuar esta gravação.',
        res.status, detail);
    }
    const body = await res.json().catch(() => ({}));
    try {
      return await this.start({ ...opts, startIndex: Number(body.next_index) || 0, offset: Number(body.offset) || 0,
        resumed: true });
    } catch (err) {
      // o motor reabriu a sessao mas a captura nao comecou: ela volta a ficar interrompida (pode tentar de novo)
      await this.ctx.api.sendJson('POST', `/api/lives/${opts.sessionId}/stop`,
        { status: 'interrupted', elapsed: Number(body.offset) || 0 }).catch(() => {});
      throw err;
    }
  }

  _prepareSession() {
    if (this.sessionReady) return;
    const ses = session.fromPartition(PARTITION);
    const ours = (wc) => !!this.win && !this.win.isDestroyed() && wc === this.win.webContents;
    const CAPTURE = new Set(['media', 'display-capture']);
    ses.setPermissionRequestHandler((wc, permission, callback) => callback(ours(wc) && CAPTURE.has(permission)));
    ses.setPermissionCheckHandler((wc, permission) => ours(wc) && CAPTURE.has(permission));
    ses.setDevicePermissionHandler(() => false);
    // A pagina do gravador e local: nenhuma rede.
    ses.webRequest.onBeforeRequest((details, callback) => callback({ cancel: !details.url.startsWith('file:') }));
    // Sem seletor do sistema: a fonte e a escolhida no painel; o som e o do computador inteiro (loopback).
    ses.setDisplayMediaRequestHandler((request, callback) => {
      const run = this.run;
      // so a pagina do gravador, nesta sessao propria, pede captura
      const fromPage = !!run && ours(this.win && this.win.webContents) && !!request.frame
        && typeof request.frame.url === 'string' && request.frame.url.startsWith('file:')
        && request.frame.url.endsWith('/recorder.html');
      if (!fromPage) {
        callback({});
        return;
      }
      callback({ video: run.source, audio: run.muteLocal ? 'loopbackWithMute' : 'loopback' });
    }, { useSystemPicker: false });
    this.sessionReady = true;
  }

  // Sessao do player (modo link): pagina de terceiros, entao nenhuma permissao, nenhuma captura, nenhum download,
  // nenhum login e a pagina principal so dentro da plataforma do link. User agent de navegador comum.
  _preparePlayerSession() {
    if (this.playerSessionReady) return;
    const ses = session.fromPartition(PLAYER_PARTITION);
    ses.setUserAgent(app.userAgentFallback.replace(/\s(Electron|clipador-desktop|Clipador)\/\S+/gi, ''));
    ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
    ses.setPermissionCheckHandler(() => false);
    ses.setDevicePermissionHandler(() => false);
    ses.setDisplayMediaRequestHandler((_request, callback) => callback({}), { useSystemPicker: false });
    ses.on('will-download', (event) => event.preventDefault());
    ses.webRequest.onBeforeRequest((details, callback) => {
      let url = null;
      try {
        url = new URL(details.url);
      } catch { /* endereco invalido: recusado */ }
      if (!url) {
        callback({ cancel: true });
        return;
      }
      // anuncios e o proprio player usam blob:/data:; o resto so por https/wss
      if (!['https:', 'wss:', 'blob:', 'data:'].includes(url.protocol)) {
        callback({ cancel: true });
        return;
      }
      const host = url.hostname.toLowerCase();
      // Login (Google One Tap, Twitch): a live e assistida deslogada; uma tela de login no lugar do player
      // gravaria "Faca login" em vez da live.
      if (host === 'accounts.google.com' || host === 'passport.twitch.tv' || host === 'id.twitch.tv'
        || (/(^|\.)google\.com$/.test(host) && url.pathname.startsWith('/gsi/'))) {
        callback({ cancel: true });
        return;
      }
      // a pagina principal nunca sai da plataforma do link (redirecionamentos incluidos)
      if (details.resourceType === 'mainFrame') {
        const run = this.run;
        const platform = run && this._isLink(run) ? run.source.platform : null;
        callback({ cancel: !platform || !isPlatformUrl(platform, details.url) });
        return;
      }
      callback({});
    });
    this.playerSessionReady = true;
  }

  // Abre a janela oculta e comeca a captura de `source`, com a numeracao a partir de run.nextIndex.
  async _launch(run, source) {
    if (source.kind === 'link') {
      await this._launchPlayer(run, source);
      return;
    }
    run.source = source;
    const page = { starting: true };
    page.started = new Promise((resolve, reject) => {
      page.resolveStarted = resolve;
      page.rejectStarted = reject;
    });
    page.started.catch(() => {});
    page.ended = new Promise((resolve) => {
      page.resolveEnded = resolve;
    });
    run.page = page;
    const win = this._createWindow(run);
    this.win = win;
    run.win = win;
    await win.loadFile(PAGE);
    if (win.isDestroyed()) throw new UserError('A captura foi encerrada antes de começar.');
    const q = QUALITY[run.quality];
    win.webContents.send('gravador:command', {
      type: 'start',
      config: { ...q, sourceId: source.id, segmentSeconds: run.segmentSeconds, overlapSeconds: run.overlapSeconds,
        crop: run.crop, startIndex: run.nextIndex },
    });
    let timer = null;
    try {
      await Promise.race([
        page.started,
        new Promise((_resolve, reject) => {
          timer = setTimeout(() => reject(new UserError('A captura da tela não começou. Tente outra tela ou janela.')),
            START_TIMEOUT_MS);
        }),
      ]);
    } finally {
      clearTimeout(timer);
      page.starting = false;
    }
  }

  _createWindow(run) {
    const win = new BrowserWindow({
      show: false,
      width: 320,
      height: 200,
      skipTaskbar: true,
      focusable: false,
      title: 'Gravador do Clipador',
      webPreferences: {
        partition: PARTITION,
        preload: PRELOAD,
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        webviewTag: false,
        spellcheck: false,
        backgroundThrottling: false, // os relogios dos trechos nao podem atrasar com a janela oculta
        autoplayPolicy: 'no-user-gesture-required', // o medidor de som (AudioContext) liga sem clique
        devTools: !app.isPackaged,
      },
    });
    win.webContents.on('will-navigate', (event) => event.preventDefault());
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    win.webContents.on('render-process-gone', (_event, details) => {
      if (this.run !== run || win !== this.win) return;
      log.warn('o gravador caiu:', details.reason);
      const page = run.page;
      if (page && page.starting) page.rejectStarted(new UserError('O gravador parou inesperadamente.'));
      if (page) page.resolveEnded();
      if (this.status === 'recording') this._beginReconnect('O gravador parou inesperadamente.');
    });
    return win;
  }

  // Modo link: abre o player da plataforma na janela oculta. O preload avisa "ready" a cada pagina carregada e
  // recebe o "start" (em _onEvent); a gravacao comeca quando a live toca sem anuncio (evento "started").
  async _launchPlayer(run, source) {
    run.source = source;
    run.player = null;
    const page = { starting: true, link: true, offlineSince: 0, errorSince: 0 };
    page.started = new Promise((resolve, reject) => {
      page.resolveStarted = resolve;
      page.rejectStarted = reject;
    });
    page.started.catch(() => {});
    page.ended = new Promise((resolve) => {
      page.resolveEnded = resolve;
    });
    run.page = page;
    const win = this._createPlayerWindow(run);
    this.win = win;
    run.win = win;
    win.loadURL(source.playerUrl).catch((err) => {
      // o YouTube cancela a primeira carga com um redirecionamento proprio (ERR_ABORTED): a pagina segue
      if (!/ERR_ABORTED/.test(err.message)) log.warn(`player: ${source.playerUrl} não carregou: ${err.message}`);
    });
    let timer = null;
    try {
      await Promise.race([
        page.started,
        new Promise((_resolve, reject) => {
          timer = setTimeout(() => {
            const p = run.player;
            let why = `A live não começou a tocar em ${LINK_START_TIMEOUT_MS / 60_000} min. Confira o link.`;
            if (p && p.state === 'ad') why = `O anúncio da live não terminou em ${LINK_START_TIMEOUT_MS / 60_000} min.`;
            else if (p && (p.state === 'offline' || p.state === 'error') && p.message) why = p.message;
            reject(new UserError(why));
          }, LINK_START_TIMEOUT_MS);
        }),
      ]);
    } finally {
      clearTimeout(timer);
      page.starting = false;
    }
  }

  _sendPlayerStart(run) {
    const win = this.win;
    if (!win || win.isDestroyed()) return;
    const q = QUALITY[run.quality];
    win.webContents.send('gravador:command', {
      type: 'start',
      config: { width: q.width, height: q.height, fps: q.fps, videoBitsPerSecond: q.videoBitsPerSecond,
        segmentSeconds: run.segmentSeconds, overlapSeconds: run.overlapSeconds, startIndex: run.nextIndex },
    });
  }

  _createPlayerWindow(run) {
    const q = QUALITY[run.quality] || QUALITY['1080p30'];
    const win = new BrowserWindow({
      show: false, // nunca aparece: minimizar ou esconder o Clipador nao mexe nela
      width: q.width,
      height: q.height,
      useContentSize: true,
      skipTaskbar: true,
      focusable: false,
      title: PLAYER_TITLE,
      backgroundColor: '#000000',
      webPreferences: {
        partition: PLAYER_PARTITION,
        preload: PLAYER_PRELOAD,
        contextIsolation: true,
        sandbox: true,
        nodeIntegration: false,
        nodeIntegrationInSubFrames: false,
        webviewTag: false,
        spellcheck: false,
        disableDialogs: true, // alert/confirm da pagina nao travam o player
        navigateOnDragDrop: false,
        backgroundThrottling: false, // oculta, a pagina continua decodificando e desenhando a 30 qps
        autoplayPolicy: 'no-user-gesture-required',
        devTools: !app.isPackaged,
      },
    });
    const wc = win.webContents;
    // Nenhum som da live sai no PC: a janela fica muda (o som vai do <video> direto para a gravacao).
    wc.setAudioMuted(true);
    win.on('page-title-updated', (event) => event.preventDefault()); // o titulo fixo fica fora da lista de fontes
    wc.setWindowOpenHandler(() => ({ action: 'deny' }));
    wc.on('will-prevent-unload', (event) => event.preventDefault());
    const platform = run.source.platform;
    const guard = (event, url, isMainFrame) => {
      const target = event.url || url;
      const main = typeof event.isMainFrame === 'boolean' ? event.isMainFrame : isMainFrame !== false;
      if (!main || isPlatformUrl(platform, target)) return;
      event.preventDefault();
      log.info(`player: a página tentou sair da plataforma (bloqueado): ${String(target).slice(0, 200)}`);
    };
    wc.on('will-navigate', (event, url) => guard(event, url, true));
    wc.on('will-redirect', (event, url, _inPlace, isMainFrame) => guard(event, url, isMainFrame));
    wc.on('did-fail-load', (_event, code, description, url, isMainFrame) => {
      if (!isMainFrame || code === -3) return; // -3: cancelada por um redirecionamento da propria pagina
      log.warn(`player: a página da live não carregou (${code} ${description}): ${String(url).slice(0, 200)}`);
      const page = run.page;
      if (this.run === run && win === this.win && page && page.starting) {
        page.rejectStarted(new UserError(code <= -100 && code > -200
          ? 'Sem conexão com a plataforma da live. Confira a internet.'
          : `A página da live não carregou (${description}).`));
      }
    });
    wc.on('render-process-gone', (_event, details) => {
      if (this.run !== run || win !== this.win) return;
      log.warn('o player caiu:', details.reason);
      const page = run.page;
      if (page && page.starting) page.rejectStarted(new UserError('O player da live parou inesperadamente.'));
      if (page) page.resolveEnded();
      if (this.status === 'recording') this._beginReconnect('O player da live parou inesperadamente.');
    });
    return win;
  }

  // Modo link: o preload pediu um clique de verdade (botao de pular anuncio, aviso de conteudo). So dentro da
  // janela e no maximo um a cada 1,5 s.
  _playerClick(run, data) {
    const win = this.win;
    if (!win || win.isDestroyed() || !data || typeof data !== 'object') return;
    const now = mono();
    if (now - (run.lastClickAt || 0) < CLICK_EVERY_MS) return;
    const [width, height] = win.getContentSize();
    const x = Math.round(Number(data.x));
    const y = Math.round(Number(data.y));
    if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0 || x > width || y > height) return;
    run.lastClickAt = now;
    const wc = win.webContents;
    wc.sendInputEvent({ type: 'mouseMove', x, y });
    wc.sendInputEvent({ type: 'mouseDown', x, y, button: 'left', clickCount: 1 });
    wc.sendInputEvent({ type: 'mouseUp', x, y, button: 'left', clickCount: 1 });
    log.info(`player: clique em ${String(data.what || '?').slice(0, 80)} (${x}, ${y})`);
  }

  // Modo link: novo estado do player (a cada mudanca e a cada 5 s).
  _onPlayer(run, data) {
    if (!data || typeof data !== 'object') return;
    const state = PLAYER_STATES.has(data.state) ? data.state : 'loading';
    const now = mono();
    const prev = run.player;
    run.player = {
      state,
      advancing: data.advancing === true,
      width: Math.max(0, Math.round(Number(data.width) || 0)),
      height: Math.max(0, Math.round(Number(data.height) || 0)),
      message: typeof data.message === 'string' ? data.message.slice(0, 200) : '',
      at: now,
    };
    if (run.player.advancing) run.lastAdvanceAt = now;
    if (state === 'offline') {
      if (!run.offlineSince) run.offlineSince = now;
    } else if (state === 'playing') {
      run.offlineSince = 0;
    }
    if (!prev || prev.state !== state) {
      log.info(`player: ${state}${run.player.message ? ` (${run.player.message})` : ''}`
        + `${run.player.width ? ` ${run.player.width}x${run.player.height}` : ''}`);
    }
    this._trackAd(run, state === 'ad');
    // abrindo o player: fora do ar ou com erro na tela por um tempo, a tentativa desiste (a reconexao tenta de novo)
    const page = run.page;
    if (page && page.starting) {
      page.offlineSince = state === 'offline' ? (page.offlineSince || now) : 0;
      page.errorSince = state === 'error' ? (page.errorSince || now) : 0;
      if (page.offlineSince && (now - page.offlineSince) / 1000 >= LINK_OFFLINE_FAIL_S) {
        const err = new UserError(`${run.player.message || 'O canal não está ao vivo.'} `
          + (run.t0 ? 'Esperando a live voltar.' : 'Comece a gravar quando a live estiver no ar.'));
        err.offline = true;
        page.rejectStarted(err);
      } else if (page.errorSince && (now - page.errorSince) / 1000 >= LINK_ERROR_FAIL_S) {
        page.rejectStarted(new UserError(`O player da live mostrou um erro: ${run.player.message}`));
      }
    }
    if (!prev || prev.state !== state) this._emit();
  }

  // YouTube: depois de uma conexao lenta o player baixa a qualidade (480p) e nao volta sozinho. Tocando abaixo da
  // qualidade pedida por 30 s, pede de novo a mais alta ate ela (no maximo a cada 60 s). E a API do proprio player,
  // que so existe no mundo da pagina: o codigo e fixo e a resposta e so o nome da qualidade.
  _nudgeQuality(run) {
    const p = run.player;
    const win = this.win;
    if (run.source.platform !== 'youtube' || !p || !win || win.isDestroyed()) return;
    const q = QUALITY[run.quality];
    const now = mono();
    if (p.state !== 'playing' || !p.height || p.height >= q.height * 0.9) {
      run.lowQualitySince = 0;
      return;
    }
    if (!run.lowQualitySince) run.lowQualitySince = now;
    if (now - run.lowQualitySince < 30_000 || now - (run.qualityNudgedAt || 0) < 60_000) return;
    run.qualityNudgedAt = now;
    const want = q.height >= 1080 ? 'hd1080' : 'hd720';
    const code = `(() => { try { const p = document.getElementById('movie_player');
      if (!p || typeof p.getAvailableQualityLevels !== 'function') return '';
      const levels = p.getAvailableQualityLevels();
      const order = ['hd1080', 'hd720', 'large', 'medium'];
      const pick = order.slice(order.indexOf(${JSON.stringify(want)})).find((l) => levels.includes(l));
      if (pick) p.setPlaybackQualityRange(pick, pick);
      return String(pick || ''); } catch (e) { return ''; } })()`;
    Promise.race([win.webContents.executeJavaScript(code, false), delay(3000).then(() => '')])
      .then((pick) => log.info(`player: YouTube em ${p.width}x${p.height}; qualidade pedida de novo: `
        + `${String(pick || 'indisponível').slice(0, 20)}`))
      .catch(() => {});
  }

  // Trechos com anuncio (modo link): ficam em <pasta da live>/ads.jsonl com o inicio e o fim no relogio da sessao.
  _trackAd(run, showing) {
    if (!run.t0) return;
    if (showing && !run.ad) {
      run.ad = { start: Math.round(this._now(run) * 10) / 10 };
    } else if (!showing && run.ad) {
      const entry = { start: run.ad.start, end: Math.round(this._now(run) * 10) / 10 };
      run.ad = null;
      try {
        fs.appendFileSync(path.join(run.folder, 'ads.jsonl'), JSON.stringify(entry) + '\n', 'utf8');
      } catch (err) {
        log.warn('não foi possível anotar o anúncio:', err.message);
      }
      log.info(`gravação ${run.sessionId}: anúncio de ${clock(entry.start)} a ${clock(entry.end)}`);
    }
  }

  _destroyWindow() {
    if (this.win && !this.win.isDestroyed()) this.win.destroy();
    this.win = null;
  }

  // Fecha so a janela de uma gravacao (D1): a janela atual (this.win) pode ja ser de outra gravacao.
  _dropWindow(win) {
    if (!win) return;
    if (!win.isDestroyed()) win.destroy();
    if (this.win === win) this.win = null;
  }

  _fromRecorder(event) {
    return !!this.win && !this.win.isDestroyed() && event.sender === this.win.webContents
      && event.senderFrame === this.win.webContents.mainFrame;
  }

  // ------------------------------------------------------------------ eventos da pagina
  _onEvent(type, data) {
    const run = this.run;
    if (!run) return;
    const page = run.page;
    switch (type) {
      case 'log':
        log.info('gravador:', String(data).slice(0, 500));
        break;
      case 'size':
        if (run.info && data) {
          for (const key of ['captureWidth', 'captureHeight', 'width', 'height']) {
            if (Number(data[key]) > 0) run.info[key] = Number(data[key]);
          }
          log.info(`gravação ${run.sessionId}: captura de verdade ${run.info.captureWidth}x${run.info.captureHeight}`
            + `${run.info.cropped ? ` → área ${run.info.width}x${run.info.height}` : ''}`
            + `${data.changed ? ' (o tamanho mudou)' : ''}`);
          this._emit();
        }
        break;
      case 'health':
        if (data && typeof data === 'object') run.pageHealth = data;
        break;
      case 'preview':
        if (typeof data === 'string' && data.startsWith('data:image/jpeg') && data.length < 400_000) run.preview = data;
        break;
      case 'chunk-lost': {
        run.lostChunks += 1;
        const file = run.files.get(Number(data && data.index));
        if (file) file.damaged = true;
        log.warn(`gravação ${run.sessionId}: pedaço perdido do trecho ${data && data.index}: ${data && data.message}`);
        this._emit();
        break;
      }
      case 'started':
        if (!data || typeof data !== 'object') break;
        run.info = {
          mime: String(data.mime || ''),
          ext: ['mkv', 'webm', 'mp4'].includes(data.ext) ? data.ext : 'webm',
          codec: String(data.codec || ''),
          encoder: ['hardware', 'software'].includes(data.encoder) ? data.encoder : 'unknown',
          keyframeMs: Number(data.keyframeMs) || 0,
          audio: data.audio === true,
          channels: Number(data.channels) || 0,
          cropped: data.cropped === true,
          captureWidth: Number(data.captureWidth) || 0,
          captureHeight: Number(data.captureHeight) || 0,
          bits: Number(data.bits) || 0,
          width: Number(data.width) || 0,
          height: Number(data.height) || 0,
          fps: Number(data.fps) || 0,
        };
        // o Chromium diz se a codificacao de video pela placa esta ligada (desligada: e o processador)
        try {
          const gpu = app.getGPUFeatureStatus().video_encode || '';
          if (run.info.encoder === 'unknown' && /^disabled/.test(gpu)) run.info.encoder = 'software';
          run.info.gpuVideoEncode = gpu;
        } catch { /* sem o estado da GPU: fica o que a pagina mediu */ }
        run.noAudio = !run.info.audio;
        run.pageHealth = null;
        if (this._isLink(run)) {
          const src = data.source && typeof data.source === 'object' ? data.source : {};
          log.info(`gravação ${run.sessionId}: player tocando ${Number(src.width) || '?'}x${Number(src.height) || '?'}, `
            + `som ${data.audioMode === 'element' ? 'direto do vídeo' : String(data.audioMode || '?').slice(0, 20)}; `
            + `janela do player ${this.win && !this.win.isDestroyed() && this.win.isVisible() ? 'VISÍVEL' : 'oculta'} e `
            + `${this.win && !this.win.isDestroyed() && this.win.webContents.isAudioMuted() ? 'muda' : 'COM SOM'}`);
          run.lastAdvanceAt = mono();
        }
        if (page) page.resolveStarted();
        break;
      case 'error':
        run.error = String((data && data.message) || 'Erro no gravador.');
        if (page && page.starting) page.rejectStarted(new UserError(run.error));
        else if (this.status === 'recording') this._beginReconnect(run.error);
        break;
      case 'segment-open':
        this._openSegment(Number(data.index));
        break;
      case 'segment-closed':
        this._closeSegment(Number(data.index));
        break;
      case 'stopping':
        if (data && data.reason === 'lost' && this.status === 'recording') {
          this._beginReconnect(String(data.message || 'A captura parou.'));
        }
        break;
      case 'lost':
      case 'stopped':
        if (page) page.resolveEnded();
        break;
      // ---- so o player (modo link)
      case 'ready':
        // pagina carregada (ou recarregada pela propria plataforma): a pagina nova nao sabe da gravacao
        if (!this._isLink(run) || !page || !page.link) break;
        if (page.starting) {
          this._sendPlayerStart(run);
        } else if (this.status === 'recording') {
          this._beginReconnect('A página da live recarregou.');
        }
        break;
      case 'player':
        if (this._isLink(run)) this._onPlayer(run, data);
        break;
      case 'click':
        if (this._isLink(run)) this._playerClick(run, data);
        break;
      default:
        break;
    }
  }

  _openSegment(index) {
    const run = this.run;
    if (!Number.isInteger(index) || index < 0 || run.files.has(index)) return;
    // gravacao parando: um trecho aberto agora nunca seria fechado (o arquivo ficaria preso, D5)
    if (this.status === 'stopping' || this.status === 'idle') {
      log.warn(`gravação ${run.sessionId}: trecho ${index} aberto depois do fim ignorado`);
      return;
    }
    if (!run.t0) run.t0 = mono(); // instante 0 desta execucao (o deslocamento da retomada vem somado)
    const start = Math.round(this._now(run) * 1000) / 1000;
    run.nextIndex = Math.max(run.nextIndex, index + 1);
    const name = segmentName(index, run.info.ext);
    const stream = fs.createWriteStream(path.join(run.folder, name), { flags: 'w' });
    const file = { index, name, start, stream, written: 0, closed: false, duration: 0, damaged: false, sent: null,
      openedAt: mono() };
    file.done = new Promise((resolve) => stream.once('close', resolve));
    stream.on('error', (err) => {
      log.error(`erro gravando ${name}:`, err);
      this.stop('interrupted', `Não foi possível escrever no disco: ${err.message}`);
    });
    run.files.set(index, file);
    this._postSegment(run, file, 'open');
    this._emit();
  }

  _onChunk(index, bytes) {
    const run = this.run;
    const file = run && run.files.get(Number(index));
    if (!file || file.closed || !bytes) return;
    if (Number(bytes.byteLength) > MAX_CHUNK_BYTES) {
      log.warn(`gravação ${run.sessionId}: pedaço de ${bytes.byteLength} bytes recusado (grande demais)`);
      file.damaged = true;
      return;
    }
    const buffer = Buffer.from(bytes.buffer ? new Uint8Array(bytes.buffer, bytes.byteOffset, bytes.byteLength) : bytes);
    file.stream.write(buffer);
    file.written += buffer.length;
    run.bytes += buffer.length;
    run.lastChunkAt = mono();
    // o disco nao acompanha: os pedacos se acumulam na memoria
    run.backlog = file.stream.writableLength;
  }

  // Fecha o arquivo do trecho. Com a gravacao parando ou reconectando, a decisao (ultimo, descartado) fica
  // para depois; senao o backend ja recebe o trecho fechado.
  _closeFile(run, file) {
    if (file.closed) return;
    file.closed = true;
    file.duration = Math.max(0, this._now(run) - file.start);
    file.stream.end();
    if (this.status === 'stopping' || this.status === 'reconnecting') {
      run.pending.push(file);
      return;
    }
    file.done.then(() => this._postSegment(run, file, 'closed', false));
  }

  _closeSegment(index) {
    const run = this.run;
    const file = run && run.files.get(index);
    if (!file || file.closed) return;
    this._closeFile(run, file);
    this._emit();
  }

  _postSegment(run, file, state, final = false) {
    const sent = { state, final };
    file.sent = sent;
    const body = { index: file.index, file: file.name, start: file.start, state };
    if (state !== 'open') {
      body.duration = Math.round(file.duration * 1000) / 1000;
      if (state === 'closed') body.final = final;
      if (file.damaged) body.damaged = true;
    }
    // O motor nao confirmou (caiu ou ficou lento por ~1 min): o trecho fica marcado e o proximo sinal de vida
    // que der certo reenvia (D3). Sem isso a parte so seria cortada no fim da live.
    return this._post(run, `/api/lives/${run.sessionId}/segments`, body, (ok) => {
      if (file.sent === sent) file.unacked = !ok;
    });
  }

  // Reenvia os trechos que o motor nao confirmou (D3).
  _resendUnacked(run) {
    const files = [...run.files.values()].filter((f) => f.unacked && f.sent).sort((a, b) => a.index - b.index);
    if (!files.length) return;
    log.info(`gravação ${run.sessionId}: o motor respondeu de novo; reenviando ${files.length} trecho(s)`);
    for (const file of files) {
      file.unacked = false;
      this._postSegment(run, file, file.sent.state, file.sent.final);
    }
  }

  // Trechos que pararam juntos: o mais novo, se for so uma sobra menor que metade da sobreposicao, e coberto pelo
  // anterior e e descartado (o backend divide a sobreposicao ao meio). Um trecho de menos de 1 s (aberto e logo
  // cortado por uma queda) tambem: nao tem nem um pedaco inteiro. Devolve quantos foram descartados.
  _decidePending(run, { lastIsFinal }) {
    const pending = run.pending.sort((a, b) => a.index - b.index);
    run.pending = [];
    const discard = new Set(pending.filter((f) => f.duration < MIN_SEGMENT_S));
    const kept = pending.filter((f) => !discard.has(f));
    const newest = kept[kept.length - 1];
    if (newest && kept.length > 1 && newest.duration < run.overlapSeconds / 2) {
      discard.add(newest);
      kept.pop();
    }
    const finalFile = kept[kept.length - 1];
    for (const file of pending) {
      if (discard.has(file)) this._postSegment(run, file, 'discarded');
      else this._postSegment(run, file, 'closed', lastIsFinal && file === finalFile);
    }
    return discard.size;
  }

  // ------------------------------------------------------------------ reconexao (fonte, gravador ou placa caiu)
  async _beginReconnect(reason, { suspend = false } = {}) {
    const run = this.run;
    if (!run || this.status !== 'recording') return;
    this.status = 'reconnecting';
    run.reconnect = { attempt: 0, nextAt: 0, reason, since: mono() };
    log.warn(`gravação ${run.sessionId}: reconectando (${reason})`);
    this._emit();
    const page = run.page;
    if (this.win && !this.win.isDestroyed() && !this.win.webContents.isCrashed()) {
      try {
        this.win.webContents.send('gravador:command', { type: 'stop', kind: 'lost', message: reason });
      } catch { /* a pagina ja foi embora */ }
      if (page) await Promise.race([page.ended, delay(LOST_WAIT_MS)]);
    }
    if (this.run !== run || this.status !== 'reconnecting') return;
    // o que a pagina nao fechou (caiu ou nao respondeu) e fechado aqui
    for (const file of run.files.values()) this._closeFile(run, file);
    this._destroyWindow();
    // modo link: sem player, os numeros de saude da pagina anterior nao valem mais
    if (this._isLink(run)) run.pageHealth = null;
    this._emit();
    if (suspend) {
      run.reconnect.reason = 'O computador entrou em suspensão. A gravação volta quando ele acordar.';
      return; // _onResume agenda a volta
    }
    this._scheduleReconnect(run);
  }

  _scheduleReconnect(run) {
    if (this.run !== run || this.status !== 'reconnecting') return;
    // modo link: a live saiu do ar e nao voltou em 3 min: acabou, a gravacao termina sozinha
    if (this._isLink(run) && run.offlineSince && (mono() - run.offlineSince) / 1000 >= this.limits.liveOfflineS) {
      run.liveEnded = true;
      this.stop('stopped', `A live terminou: ficou fora do ar por mais de ${duration(this.limits.liveOfflineS)}. `
        + 'O que foi gravado continua sendo cortado.');
      return;
    }
    const wait = RECONNECT_S[Math.min(run.reconnect.attempt, RECONNECT_S.length - 1)] * 1000;
    const gone = (mono() - run.reconnect.since) / 1000;
    if (gone + wait / 1000 > this.limits.reconnectGiveUpS) {
      this.stop('interrupted', `A captura não voltou em ${duration(this.limits.reconnectGiveUpS)}. `
        + 'O que foi gravado até aqui continua sendo cortado.');
      return;
    }
    run.reconnect.nextAt = mono() + wait;
    clearTimeout(run.reconnectTimer);
    run.reconnectTimer = setTimeout(() => this._tryReconnect(run), wait);
    this._emit();
  }

  async _tryReconnect(run) {
    if (this.run !== run || this.status !== 'reconnecting' || run.connecting) return;
    run.connecting = true;
    run.reconnect.attempt += 1;
    run.reconnect.nextAt = 0;
    this._emit();
    try {
      const source = await this._findSource(run);
      // encerrada enquanto procurava a fonte: nenhuma captura nova sobe (D5)
      if (this.run !== run || this.status !== 'reconnecting') return;
      if (!source) {
        // cada tentativa sem fonte fica no registro (sem isso, uma reconexao que nunca volta nao deixa rastro)
        log.warn(`gravação ${run.sessionId}: tentativa ${run.reconnect.attempt} de reconectar sem a fonte: `
          + `${run.source.id} "${run.source.name}" não está na lista do Windows (fechada, em outra área de trabalho `
          + 'ou sem responder)');
        run.reconnect.reason = run.source && String(run.source.id).startsWith('window:')
          ? `A janela "${run.source.name}" não está aberta. Abra de novo ou escolha outra.`
          : 'A tela gravada não está disponível.';
        return;
      }
      this._destroyWindow();
      try {
        await this._launch(run, source);
      } catch (err) {
        // modo link: a live continua fora do ar (a contagem de 3 min segue de quando ela saiu)
        if (this.run === run && this._isLink(run) && err.offline && !run.offlineSince) run.offlineSince = mono();
        // so a janela desta tentativa; com a gravacao parando, o _finish cuida dela (D1)
        if (this.run !== run || this.status === 'reconnecting') this._dropWindow(run.win);
        if (this.run === run && run.reconnect) run.reconnect.reason = err.message;
        log.warn(`gravação ${run.sessionId}: a tentativa ${run.reconnect ? run.reconnect.attempt : '?'} de reconectar `
          + `falhou: ${err.message}`);
        return;
      }
      if (this.run !== run || this.status !== 'reconnecting') {
        if (this.run !== run) this._dropWindow(run.win); // a gravacao acabou e o _finish ja passou
        return; // parada no meio: _finish encerra a janela
      }
      // os trechos fechados pela queda seguem agora (nenhum e o ultimo: a live continua)
      this._decidePending(run, { lastIsFinal: false });
      log.info(`gravação ${run.sessionId}: captura de volta (${source.name}) na tentativa ${run.reconnect.attempt}, `
        + `trecho ${run.nextIndex} em ${clock(this._now(run))}`);
      run.reconnect = null;
      run.sourceMissingSince = 0;
      run.lastChunkAt = mono();
      this.status = 'recording';
    } finally {
      run.connecting = false;
      if (this.run === run && this.status === 'reconnecting') this._scheduleReconnect(run);
      this._emit();
    }
  }

  // A placa de video reiniciou (processo GPU caiu): se a captura parou de mandar video, reconecta.
  onGpuGone(details) {
    const run = this.run;
    if (!run || this.status !== 'recording') return;
    log.warn(`o processo da placa de vídeo caiu (${details && details.reason}); conferindo a gravação`);
    setTimeout(() => {
      if (this.run === run && this.status === 'recording' && mono() - run.lastChunkAt > 2500) {
        this._beginReconnect('A placa de vídeo reiniciou.');
      }
    }, 3000);
  }

  // ------------------------------------------------------------------ energia (C10)
  _onLock(locked) {
    const run = this.run;
    if (!run) return;
    run.locked = locked;
    log.info(`gravação ${run.sessionId}: tela ${locked ? 'bloqueada' : 'desbloqueada'}`);
    this._emit();
  }

  _onSuspend() {
    const run = this.run;
    if (!run || this.status === 'idle') return;
    run.suspended = { wall: Date.now(), mono: mono() };
    log.warn(`gravação ${run.sessionId}: o computador vai suspender; fechando os trechos em ${clock(this._now(run))}`);
    if (this.status === 'recording') this._beginReconnect('O computador entrou em suspensão.', { suspend: true });
  }

  _onResume() {
    const run = this.run;
    if (!run || !run.suspended) return;
    // o relogio monotonico pode nao contar o tempo suspenso; a live continuou: o buraco entra no relogio
    const wallGap = Date.now() - run.suspended.wall;
    const monoGap = mono() - run.suspended.mono;
    if (wallGap - monoGap > 1000) run.skew += (wallGap - monoGap) / 1000;
    run.suspended = null;
    log.info(`gravação ${run.sessionId}: o computador acordou depois de ${duration(wallGap / 1000)}; `
      + `buraco na gravação até ${clock(this._now(run))}`);
    if (this.status === 'reconnecting') {
      run.reconnect.since = mono();
      run.reconnect.attempt = 0;
      this._scheduleReconnect(run);
    }
  }

  // Desligar ou sair da sessao do Windows: sem tempo para esperar nada. Fecha os arquivos, grava o estado local
  // (segments.json) e avisa o backend sem esperar a resposta.
  emergencyStop(why = 'desligamento') {
    const run = this.run;
    if (!run || this.status === 'idle') return;
    log.warn(`gravação ${run.sessionId}: parada rápida (${why})`);
    for (const file of run.files.values()) {
      if (!file.closed) {
        file.closed = true;
        file.duration = Math.max(0, this._now(run) - file.start);
        try {
          file.stream.end();
        } catch { /* segue */ }
      }
    }
    const snapshot = {
      sessionId: run.sessionId,
      at: new Date().toISOString(),
      reason: why,
      elapsed: this._now(run),
      segments: [...run.files.values()].map((f) => ({ index: f.index, file: f.name, start: f.start,
        duration: Math.round(f.duration * 1000) / 1000, sent: f.sent, damaged: f.damaged })),
      pendingMarks: run.markQueue.map((e) => e.client_id),
    };
    try {
      fs.writeFileSync(path.join(run.folder, 'segments.json'), JSON.stringify(snapshot, null, 2), 'utf8');
    } catch (err) {
      log.warn('não foi possível gravar segments.json:', err.message);
    }
    this.ctx.api.sendJson('POST', `/api/lives/${run.sessionId}/stop`, { elapsed: snapshot.elapsed, status: 'interrupted' })
      .catch(() => {});
  }

  // ------------------------------------------------------------------ sinal de vida e reenvio (C1)
  async _heartbeat(run) {
    if (this.run !== run || run.hbBusy || this.status === 'idle') return;
    run.hbBusy = true;
    try {
      const res = await this.ctx.api.sendJson('POST', `/api/lives/${run.sessionId}/heartbeat`,
        { elapsed: Math.round(this._now(run) * 10) / 10 });
      if (run.heartbeat && run.heartbeat.status !== res.status) {
        log.info(`gravação ${run.sessionId}: sinal de vida respondeu ${res.status}`);
      }
      run.heartbeat = { status: res.status, at: mono() };
      if (res.ok) {
        const body = await res.json().catch(() => null);
        if (this.run !== run) return;
        this._resendUnacked(run); // o motor responde: o que ele nao confirmou vai de novo (D3)
        // O motor marcou a sessao como interrompida (ex.: reiniciou e o sinal nao chegou a tempo): continua a
        // mesma sessao em vez de gravar em vao (D4).
        const status = body && body.status;
        if (status === 'interrupted' || status === 'orphan') this._reviveSession(run);
        else if (status === 'stopped') this._engineEnded(run, '');
      } else if (res.status === 409) {
        const detail = await readDetail(res);
        if (this.run === run) this._engineEnded(run, detail);
      } else {
        res.arrayBuffer().catch(() => null); // corpo descartado
      }
    } catch {
      run.heartbeat = { status: 0, at: mono() };
    } finally {
      run.hbBusy = false;
    }
  }

  // A sessao foi interrompida pelo motor enquanto o programa gravava: POST /resume na mesma sessao e reenvio de
  // todos os trechos e marcas (D4).
  async _reviveSession(run) {
    if (run.reviving || this.status === 'idle' || this.status === 'stopping') return;
    run.reviving = true;
    try {
      log.warn(`gravação ${run.sessionId}: o motor marcou a sessão como interrompida; continuando a mesma sessão`);
      const res = await this.ctx.api.sendJson('POST', `/api/lives/${run.sessionId}/resume`, {});
      if (this.run !== run) return;
      if (res.ok) {
        await res.json().catch(() => null);
        run.engineEnded = '';
        this.resync();
      } else {
        const detail = await readDetail(res);
        if (res.status === 409) this._engineEnded(run, detail);
        else log.warn(`gravação ${run.sessionId}: não foi possível continuar a sessão (${res.status}): ${detail}`);
      }
    } catch (err) {
      log.warn(`gravação ${run.sessionId}: não foi possível continuar a sessão: ${err.message}`);
    } finally {
      run.reviving = false;
      if (this.run === run) this._emit();
    }
  }

  // O motor encerrou a sessao por conta propria: o que for gravado daqui em diante nao vira corte. Avisa no
  // painel e na bandeja (uma vez) em vez de seguir mostrando "Gravando" como se estivesse tudo certo (D4).
  _engineEnded(run, detail) {
    if (run.engineEnded) return;
    run.engineEnded = 'O Clipador encerrou esta sessão; o que for gravado agora não vira corte. '
      + 'Pare e comece uma nova gravação.';
    log.warn(`gravação ${run.sessionId}: o motor encerrou a sessão${detail ? ` (${detail})` : ''}`);
    this._notice({ title: 'A sessão foi encerrada pelo Clipador', body: run.engineEnded });
    this._emit();
  }

  // O backend voltou depois de uma queda: reenvia o estado de todos os trechos (abertos e fechados) e as marcas
  // que ainda nao foram aceitas. O backend ignora o que ja sabia.
  resync() {
    const run = this.run;
    if (!run || this.status === 'idle') return;
    log.info(`gravação ${run.sessionId}: o backend voltou; reenviando ${run.files.size} trecho(s) e `
      + `${run.markQueue.length} marca(s)`);
    for (const file of [...run.files.values()].sort((a, b) => a.index - b.index)) {
      if (!file.sent) continue;
      if (file.sent.state === 'open' || !file.closed) this._postSegment(run, file, 'open');
      else this._postSegment(run, file, file.sent.state, file.sent.final);
    }
    this._heartbeat(run);
    this._pumpMarks(run, true);
  }

  // ------------------------------------------------------------------ marcas (C2, 1.3)
  _journal(run, line) {
    try {
      fs.appendFileSync(path.join(run.folder, 'marks.jsonl'), JSON.stringify(line) + '\n', 'utf8');
    } catch (err) {
      log.warn('não foi possível gravar o diário de marcas:', err.message);
    }
  }

  // Marcas do diario sem resposta do backend (pendentes) voltam para a fila.
  _loadJournal(run) {
    let text = '';
    try {
      text = fs.readFileSync(path.join(run.folder, 'marks.jsonl'), 'utf8');
    } catch {
      return;
    }
    const byId = new Map();
    for (const line of text.split(/\r?\n/)) {
      if (!line.trim()) continue;
      try {
        const item = JSON.parse(line);
        if (!item || typeof item.client_id !== 'string') continue;
        byId.set(item.client_id, { ...(byId.get(item.client_id) || {}), ...item });
      } catch { /* linha cortada por uma queda: ignorada */ }
    }
    for (const item of byId.values()) {
      if (item.state === 'sent') run.marks += item.merged ? 0 : 1;
      if (item.state !== 'pending' || !Number.isFinite(item.t)) continue;
      run.markQueue.push(this._entry({ ...item, createdAt: -Infinity }));
    }
    if (run.markQueue.length) log.info(`gravação ${run.sessionId}: ${run.markQueue.length} marca(s) do diário a reenviar`);
  }

  _entry(fields) {
    const entry = { state: 'pending', n: null, merged: false, message: 'Marcado no PC, enviando…', ...fields };
    entry.settled = new Promise((resolve) => {
      entry.resolveSettled = resolve;
    });
    return entry;
  }

  _canUndo(run) {
    const entry = run.lastEntry;
    return !!entry && !entry.undone && !entry.merged && entry.state !== 'error'
      && mono() - entry.createdAt <= this.limits.undoS * 1000;
  }

  // opts: { preset?: 'mark'|'short'|'long', label?, before?, after?, source?: 'key'|'panel'|'tray' }
  async markMoment(opts = {}) {
    const run = this.run;
    // Durante a reconexao a marca vale: o relogio da sessao segue e o lance de antes da queda ja esta gravado
    // (o recorte usa o que houver de [t - antes, t + depois]).
    if (!run || !run.t0 || (this.status !== 'recording' && this.status !== 'reconnecting')) {
      throw new UserError('Nenhuma gravação em andamento.');
    }
    const preset = PRESETS[opts.preset] ? opts.preset : 'mark';
    const clamp = (v, lo, hi, dflt) => (Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : dflt);
    const before = clamp(opts.before, 5, 300, PRESETS[preset].before);
    const after = clamp(opts.after, 3, 120, PRESETS[preset].after);
    const label = typeof opts.label === 'string' ? opts.label.trim().slice(0, 80) : '';
    const source = ['key', 'panel', 'tray'].includes(opts.source) ? opts.source : 'panel';
    const t = Math.round(this._now(run) * 100) / 100;
    const entry = this._entry({
      client_id: `${run.sessionId}-${crypto.randomUUID().replace(/-/g, '').slice(0, 16)}`,
      t, before, after, label, source, preset, createdAt: mono(),
    });
    this._journal(run, { client_id: entry.client_id, t, before, after, label, source, state: 'pending',
      at: new Date().toISOString() });
    run.markQueue.push(entry);
    run.lastEntry = entry;
    run.lastMark = { n: null, t, label, merged: false, state: 'pending', message: entry.message };
    this._emit();
    this._pumpMarks(run);
    await Promise.race([entry.settled, delay(MARK_WAIT_MS)]);
    if (entry.state === 'error') throw new UserError(entry.message);
    return { t, n: entry.n, merged: entry.merged, state: entry.state, message: entry.message, label, before, after,
      clientId: entry.client_id };
  }

  // O mesmo que markMoment, pelo atalho global: o erro vira aviso, nao excecao.
  _markFromKey(preset, label = '') {
    this.markMoment({ preset, label, source: 'key' }).catch((err) => {
      log.warn('marcar momento pelo atalho:', err.message);
      this._notice({ title: 'Não foi possível marcar', body: err.message });
    });
  }

  _undoFromKey() {
    this.undoMark().then((result) => {
      this._notice({ title: result.n ? `Momento nº ${result.n} desfeito` : 'Marca desfeita', body: 'A marca foi cancelada.' });
      if (this.ctx.flash) this.ctx.flash();
    }).catch((err) => {
      log.warn('desfazer marca pelo atalho:', err.message);
      this._notice({ title: 'Não foi possível desfazer', body: err.message });
    });
  }

  // Aviso nativo durante a gravacao: o modo (sem som / nenhum) e decidido pelo Notifier com noticeMode().
  _notice(notice) {
    if (this.noticeMode() === 'hidden') return;
    try {
      this.ctx.notify({ ...notice, silent: true });
    } catch (err) {
      log.warn('aviso da gravação falhou:', err.message);
    }
  }

  // Fila das marcas: em ordem, uma por vez, com novas tentativas em segundo plano. Nao espera os trechos.
  _pumpMarks(run, now = false) {
    if (now) {
      clearTimeout(run.markTimer);
      run.markTimer = null;
      run.markRetry = 0;
    }
    if (run.markPump || run.markTimer) return run.markPump || Promise.resolve();
    run.markPump = (async () => {
      while (run.markQueue.length) {
        const entry = run.markQueue[0];
        run.markInFlight = entry;
        const result = await this._sendMark(run, entry);
        run.markInFlight = null;
        if (result === 'retry') {
          if (run.flushing) return;
          const wait = MARK_RETRY_S[Math.min(run.markRetry, MARK_RETRY_S.length - 1)] * 1000;
          run.markRetry += 1;
          run.markTimer = setTimeout(() => {
            run.markTimer = null;
            this._pumpMarks(run);
          }, wait);
          return;
        }
        run.markRetry = 0;
        if (run.markQueue[0] === entry) run.markQueue.shift();
      }
    })().finally(() => {
      run.markPump = null;
      if (this.run === run) this._emit();
    });
    return run.markPump;
  }

  // Ultima chance antes de parar: uma tentativa por marca, sem esperar novas tentativas.
  async _flushMarks(run) {
    clearTimeout(run.markTimer);
    run.markTimer = null;
    run.flushing = true;
    try {
      if (run.markPump) await run.markPump;
      if (run.markQueue.length) await this._pumpMarks(run);
    } finally {
      run.flushing = false;
    }
    if (run.markQueue.length) {
      log.warn(`gravação ${run.sessionId}: ${run.markQueue.length} marca(s) ficaram no diário; `
        + 'são reenviadas quando esta gravação for retomada');
    }
  }

  async _sendMark(run, entry) {
    if (entry.cancelled) {
      this._journal(run, { client_id: entry.client_id, state: 'cancelled' });
      entry.state = 'cancelled';
      entry.resolveSettled();
      return 'done';
    }
    let res;
    try {
      res = await this.ctx.api.sendJson('POST', `/api/lives/${run.sessionId}/marks`, {
        t: entry.t, before: entry.before, after: entry.after, label: entry.label || undefined,
        source: entry.source, client_id: entry.client_id,
      });
    } catch (err) {
      log.warn(`marca ${entry.client_id}: o backend não respondeu (${err.message}); fica no diário`);
      return 'retry';
    }
    if (res.status >= 500 || res.status === 429) return 'retry';
    if (!res.ok) {
      const detail = await readDetail(res);
      entry.state = 'error';
      entry.message = res.status === 409 ? (detail || 'Esta gravação já terminou.')
        : `O Clipador recusou a marca: ${detail || `HTTP ${res.status}`}`;
      this._journal(run, { client_id: entry.client_id, state: 'error', status: res.status, message: entry.message });
      log.warn(`marca ${entry.client_id} recusada (${res.status}): ${detail}`);
      if (run.lastEntry === entry) {
        run.lastMark = { n: null, t: entry.t, label: entry.label, merged: false, state: 'error', message: entry.message };
      }
      if (entry.source !== 'panel') this._notice({ title: 'A marca não foi aceita', body: entry.message });
      entry.resolveSettled();
      return 'done';
    }
    const body = await res.json().catch(() => null);
    // contrato v2: {mark, merged, duplicate}; o backend antigo devolve a propria marca
    const mark = body && body.mark && typeof body.mark === 'object' ? body.mark : body || {};
    entry.n = Number.isInteger(mark.n) ? mark.n : null;
    entry.merged = !!(body && body.merged);
    entry.duplicate = !!(body && body.duplicate);
    entry.markT = Number.isFinite(mark.t) ? mark.t : entry.t;
    entry.mark = mark;
    entry.state = 'sent';
    entry.message = entry.merged
      ? `Juntado ao momento de ${clock(entry.markT)}`
      : `Momento nº ${entry.n || '?'} marcado em ${clock(entry.t)}`;
    if (!entry.merged) run.marks += 1;
    this._journal(run, { client_id: entry.client_id, state: 'sent', n: entry.n, merged: entry.merged });
    if (run.lastEntry === entry) {
      run.lastMark = { n: entry.n, t: entry.t, label: entry.label, merged: entry.merged, state: 'sent',
        message: entry.message };
    }
    entry.resolveSettled();
    if (entry.cancelled) {
      // Desfeita enquanto o envio estava no ar. Juntada a outra marca (ou a resposta e de uma marca criada por
      // outra tecla): apagar levaria junto o momento anterior, que o usuario quer manter (D2). So avisa.
      const foreign = typeof mark.client_id === 'string' && mark.client_id && mark.client_id !== entry.client_id;
      if (entry.merged || foreign) {
        entry.merged = true;
        entry.message = 'A marca foi juntada ao momento anterior; ajuste pelo painel.';
        this._journal(run, { client_id: entry.client_id, state: 'absorbed', n: entry.n });
        if (run.lastEntry === entry) {
          run.lastMark = { n: entry.n, t: entry.t, label: entry.label, merged: true, state: 'sent',
            message: entry.message };
        }
        this._notice({ title: 'Marca não desfeita', body: entry.message });
        return 'done';
      }
      this._deleteMark(run, entry).catch((err) => log.warn('desfazer a marca enviada:', err.message));
      return 'done';
    }
    if (this.ctx.flash) this.ctx.flash(); // a bandeja pisca: confirmacao que a captura de tela nao pega
    if (entry.source !== 'panel') {
      this._notice({ title: entry.message,
        body: 'O recorte começa em ~30 s; o corte fica pronto em alguns minutos.' });
    }
    return 'done';
  }

  async _deleteMark(run, entry) {
    let res;
    try {
      res = await this.ctx.api.request(`/api/lives/${run.sessionId}/marks/${entry.n}`, { method: 'DELETE' });
    } catch {
      throw new UserError('O Clipador não respondeu. Tente desfazer pelo painel.');
    }
    if (!res.ok) {
      const detail = await readDetail(res);
      throw apiError(detail && detail !== 'Not Found' ? detail : 'O Clipador não conseguiu desfazer a marca.',
        res.status, detail);
    }
    entry.undone = true;
    if (!entry.merged) run.marks = Math.max(0, run.marks - 1);
    this._journal(run, { client_id: entry.client_id, state: 'cancelled', n: entry.n });
  }

  // Desfaz a ultima marca, ate 10 s depois dela.
  async undoMark() {
    const run = this.run;
    if (!run || this.status === 'idle') throw new UserError('Nenhuma gravação em andamento.');
    const entry = run.lastEntry;
    if (!entry || entry.undone || entry.cancelled) throw new UserError('Não há marca para desfazer.');
    if (mono() - entry.createdAt > this.limits.undoS * 1000) {
      throw new UserError(`Só dá para desfazer nos ${this.limits.undoS} s seguintes à marca. Use a lista de momentos no painel.`);
    }
    if (entry.state === 'error') throw new UserError('Essa marca não foi aceita; não há o que desfazer.');
    if (entry.merged) throw new UserError('Essa marca foi juntada ao momento anterior. Ajuste o momento pelo painel.');
    if (entry.state === 'pending') {
      entry.cancelled = true;
      entry.undone = true;
      if (run.markInFlight !== entry) {
        run.markQueue = run.markQueue.filter((e) => e !== entry);
        this._journal(run, { client_id: entry.client_id, state: 'cancelled' });
        entry.resolveSettled();
      }
    } else {
      await this._deleteMark(run, entry);
    }
    run.lastMark = { n: entry.n, t: entry.t, label: entry.label, merged: false, state: 'sent',
      message: entry.n ? `Momento nº ${entry.n} desfeito` : 'Marca desfeita', undone: true };
    this._emit();
    return { n: entry.n, t: entry.t, undone: true };
  }

  // ------------------------------------------------------------------ atalhos globais
  _registerShortcuts(run) {
    const actions = {
      mark: () => this._markFromKey('mark'),
      short: () => this._markFromKey('short'),
      long: () => this._markFromKey('long'),
      undo: () => this._undoFromKey(),
      bug: () => this._markFromKey('mark', SHORTCUT_LABELS.bug),
      police: () => this._markFromKey('mark', SHORTCUT_LABELS.police),
    };
    const busy = [];
    for (const [name, accelerator] of Object.entries(SHORTCUTS)) {
      let ok = false;
      try {
        ok = globalShortcut.register(accelerator, actions[name]) && globalShortcut.isRegistered(accelerator);
      } catch (err) {
        log.warn(`atalho ${accelerator}:`, err.message);
      }
      run.shortcuts[name] = ok ? accelerator : null;
      if (!ok) busy.push(accelerator);
    }
    if (busy.length) {
      log.warn(`atalho(s) ${busy.join(', ')} já usados por outro programa; marque pelo painel ou pela bandeja`);
    }
  }

  _unregisterShortcuts(run) {
    for (const name of Object.keys(run.shortcuts)) {
      if (run.shortcuts[name]) {
        try {
          globalShortcut.unregister(run.shortcuts[name]);
        } catch { /* ja solto */ }
      }
    }
  }

  // ------------------------------------------------------------------ estado vivo (C9, 1.2)
  _tick(run) {
    if (this.run !== run) return;
    const now = mono();
    run.rateSamples.push({ at: now, bytes: run.bytes });
    while (run.rateSamples.length > 2 && now - run.rateSamples[0].at > 30_000) run.rateSamples.shift();
    // a captura travou (nem som nem imagem chegam): reconecta
    if (this.status === 'recording' && run.lastChunkAt && (now - run.lastChunkAt) / 1000 > this.limits.watchdogS) {
      this._beginReconnect('A captura parou de mandar vídeo.');
      return;
    }
    // Modo link: o tempo do video parou (travou, saiu do ar, o <video> sumiu): recarrega o player, como um
    // espectador faria. Anuncio que toca conta como andando.
    if (this.status === 'recording' && this._isLink(run)) {
      const p = run.player;
      const stalled = run.lastAdvanceAt ? (now - run.lastAdvanceAt) / 1000 : 0;
      const silentPage = p ? (now - p.at) / 1000 : 0; // o preload parou de dar noticia (pagina travada)
      if (stalled > this.limits.playerStallS || silentPage > this.limits.playerStallS) {
        let why = 'O player da live travou; recarregando.';
        if (p && p.state === 'offline') why = `${p.message || 'A live saiu do ar.'} Tentando de novo.`;
        else if (p && p.state === 'error') why = `O player mostrou um erro (${p.message}); recarregando.`;
        else if (silentPage > this.limits.playerStallS) why = 'A página da live parou de responder; recarregando.';
        this._beginReconnect(why);
        return;
      }
      this._nudgeQuality(run);
    }
    // A janela gravada pode fechar sem a captura avisar (so a imagem para, o som continua): confere se ela existe.
    // Uma ausencia so nao basta: a lista do Windows (WebRTC) deixa de fora a janela que demora mais de 50 ms para
    // responder, e uma live pesada ou o PC ocupado fazem isso de vez em quando. So conta como fechada quando
    // falta em todas as conferencias por SOURCE_GONE_S seguidos, com a imagem parada o tempo todo.
    const h = run.pageHealth;
    if (this.status === 'recording' && this._sourceKind(run) === 'window') {
      if (!h || h.frozenFor < 4) {
        if (run.sourceMissingSince) {
          log.info(`gravação ${run.sessionId}: a imagem da janela "${run.source.name}" voltou a andar; segue gravando`);
        }
        run.sourceMissingSince = 0;
      } else if (!run.checkingSource && now - (run.sourceCheckedAt || 0) > 4000) {
        run.checkingSource = true;
        run.sourceCheckedAt = now;
        desktopCapturer.getSources({ types: ['window'], thumbnailSize: { width: 0, height: 0 } }).then((list) => {
          if (this.run !== run || this.status !== 'recording') return;
          if (list.some((s) => s.id === run.source.id)) {
            if (run.sourceMissingSince) {
              log.info(`gravação ${run.sessionId}: a janela "${run.source.name}" voltou à lista do Windows; segue gravando`);
            }
            run.sourceMissingSince = 0;
            return;
          }
          const sameName = list.filter((s) => s.name === run.source.name).map((s) => s.id);
          if (!run.sourceMissingSince) {
            run.sourceMissingSince = mono();
            log.warn(`gravação ${run.sessionId}: a janela ${run.source.id} "${run.source.name}" sumiu da lista do Windows `
              + `com a imagem parada há ${h.frozenFor} s${sameName.length ? ` (com o mesmo título: ${sameName.join(', ')})` : ''}; `
              + `pode ter fechado ou só estar sem responder. Conferindo de novo por ${SOURCE_GONE_S} s antes de reconectar`);
            return;
          }
          const gone = (mono() - run.sourceMissingSince) / 1000;
          if (gone >= SOURCE_GONE_S) {
            log.warn(`gravação ${run.sessionId}: a janela ${run.source.id} continua fora da lista há ${Math.round(gone)} s`
              + `${sameName.length ? ` (com o mesmo título: ${sameName.join(', ')})` : ''}`);
            run.sourceMissingSince = 0;
            this._beginReconnect('A janela gravada foi fechada ou parou de responder.');
          }
        }).catch((err) => {
          log.warn(`gravação ${run.sessionId}: não foi possível conferir se a janela gravada existe: ${err.message}`);
        }).finally(() => {
          run.checkingSource = false;
        });
      }
    }
    this._probeKeyframes(run);
    this._emit();
  }

  // Bytes por minuto, nos ultimos ~30 s.
  _rate(run) {
    const samples = run.rateSamples;
    if (samples.length < 2) return 0;
    const first = samples[0];
    const last = samples[samples.length - 1];
    const minutes = (last.at - first.at) / 60_000;
    return minutes > 0 ? Math.max(0, (last.bytes - first.bytes) / minutes) : 0;
  }

  _disk(run) {
    if (!Number.isFinite(run.diskFree)) return { free: null, hoursLeft: null };
    let perMinute = this._rate(run);
    const measuredFor = run.rateSamples.length > 1
      ? (run.rateSamples[run.rateSamples.length - 1].at - run.rateSamples[0].at) / 1000 : 0;
    if (measuredFor < 10 || perMinute <= 0) {
      // estimativa pela qualidade: dois gravadores ao mesmo tempo durante a sobreposicao
      const bits = (run.info ? run.info.bits : QUALITY[run.quality].videoBitsPerSecond) + AUDIO_BITS;
      const overlap = run.segmentSeconds ? 1 + run.overlapSeconds / run.segmentSeconds : 1;
      perMinute = (bits / 8) * 60 * overlap;
    }
    const usable = Math.max(0, run.diskFree - MIN_FREE_BYTES);
    return { free: run.diskFree, hoursLeft: Math.round((usable / perMinute / 60) * 10) / 10 };
  }

  _health(run) {
    const L = this.limits;
    const h = run.pageHealth || {};
    const info = run.info || {};
    const lastChunkAgo = run.lastChunkAt ? Math.round((mono() - run.lastChunkAt) / 100) / 10 : null;
    const warnings = [];
    if (run.engineEnded) warnings.push(run.engineEnded);
    if (this.status === 'reconnecting' && run.reconnect) {
      warnings.push(this._isLink(run) ? `Reabrindo a live: ${run.reconnect.reason}`
        : `Reconectando a captura: ${run.reconnect.reason}`);
    }
    const link = this._isLink(run);
    if (this.status === 'recording' && link) {
      // modo link: o que vale e o player da live, nao a janela ou o som do PC
      const p = run.player || {};
      if (lastChunkAgo !== null && lastChunkAgo > L.noChunkS) {
        warnings.push(`Nenhum vídeo chega há ${Math.round(lastChunkAgo)} s.`);
      }
      if (p.state === 'offline') warnings.push(`${p.message || 'A live saiu do ar.'} Se não voltar em `
        + `${duration(L.liveOfflineS)}, a gravação termina sozinha.`);
      else if (p.state === 'buffering' || p.state === 'paused') warnings.push(p.message || 'A live está carregando…');
      else if (p.state === 'error') warnings.push(`O player da live mostrou um erro: ${p.message}`);
      if (run.ad && this._now(run) - run.ad.start > 180) {
        warnings.push(`Anúncio na live há ${duration(this._now(run) - run.ad.start)}.`);
      }
      if (h.frozenFor > L.frozenS) warnings.push(`A imagem da live está parada há ${duration(h.frozenFor)}.`);
      if (h.blackFor > L.blackS) warnings.push(`A imagem da live está preta há ${duration(h.blackFor)}.`);
      if (h.silentFor > L.silentS) {
        warnings.push(`A live está sem som há ${duration(h.silentFor)}. O streamer pode estar no mudo.`);
      }
    } else if (this.status === 'recording') {
      if (lastChunkAgo !== null && lastChunkAgo > L.noChunkS) {
        warnings.push(`Nenhum vídeo chega há ${Math.round(lastChunkAgo)} s.`);
      }
      if (h.frozenFor > L.frozenS) {
        warnings.push(`A imagem está parada há ${duration(h.frozenFor)}. A live travou ou a janela foi minimizada?`);
      } else if (h.lowFpsFor > L.lowFpsS) {
        warnings.push(`A imagem chega a só ${h.fps} quadros por segundo. A janela está minimizada ou coberta?`);
      }
      if (h.blackFor > L.blackS) warnings.push(`A imagem está preta há ${duration(h.blackFor)}.`);
      if (h.silentFor > L.silentS) {
        warnings.push(`Sem som há ${duration(h.silentFor)}. A live está muda ou o som do PC está desligado?`);
      }
      if (h.sizeChanged) {
        warnings.push(`A janela mudou de tamanho (${h.firstWidth}x${h.firstHeight} → ${h.width}x${h.height}). `
          + 'Confira se a área da live continua certa.');
      }
    }
    if (run.noAudio) {
      warnings.push(link ? 'Sem som: não foi possível ligar o som do player da live.'
        : 'Sem som: o Windows não liberou o áudio do computador para a gravação.');
    }
    if (run.locked && !link) {
      warnings.push(this._sourceKind(run) === 'screen'
        ? 'Tela bloqueada: a captura da tela inteira está gravando a tela de bloqueio.'
        : 'Tela bloqueada: a janela gravada pode parar de atualizar até você desbloquear.');
    }
    // Gravar pelo processador e o normal no Electron em muitos PCs: so vira aviso (e bandeja amarela) quando ele
    // nao da conta e os quadros caem; senao o painel so mostra o codificador no bloco Saude.
    const targetFps = (QUALITY[run.quality] || {}).fps || 30;
    // (no modo link o fps medido e o da live que chega, nao o do codificador)
    if (!link && info.encoder === 'software' && this.status === 'recording' && h.fps > 0 && h.fps < targetFps * 0.8) {
      warnings.push(`Gravando pelo processador e ele não está dando conta (${h.fps} de ${targetFps} quadros por segundo). `
        + 'Feche programas pesados ou grave em 720p.');
    }
    if (/^vp[89]/.test(info.codec || '')) {
      warnings.push('Este PC não grava em H.264: os arquivos ficam maiores e os cortes demoram mais.');
    }
    if (run.backlog > BACKLOG_WARN_BYTES) {
      warnings.push(`O disco não está dando conta: ${Math.round(run.backlog / 1024 ** 2)} MB esperando para gravar.`);
    }
    if (run.lostChunks) warnings.push(`${run.lostChunks} pedaço(s) de vídeo se perderam; o trecho pode ter um salto.`);
    const disk = this._disk(run);
    if (disk.hoursLeft !== null && disk.hoursLeft < L.lowHoursLeft) {
      warnings.push(`O disco tem espaço para menos de ${L.lowHoursLeft} h de gravação.`);
    }
    return {
      fps: h.fps === undefined ? null : h.fps,
      audioDb: h.audioDb === undefined ? null : h.audioDb,
      silentFor: h.silentFor || 0,
      frozenFor: h.frozenFor || 0,
      black: h.black === true,
      lastChunkAgo,
      sizeChanged: h.sizeChanged === true,
      encoder: info.encoder || 'unknown',
      codec: info.codec || '',
      keyframeSec: Number.isFinite(run.keyframeSec) ? run.keyframeSec
        : (info.keyframeMs ? info.keyframeMs / 1000 : null),
      keyframeMeasured: Number.isFinite(run.keyframeSec),
      warnings,
    };
  }

  // Diagnostico: mede de verdade o intervalo entre quadros-chave no primeiro trecho (ffprobe), uma vez.
  _probeKeyframes(run) {
    if (run.keyframeProbe !== 'pending' || !this.ctx.ffprobe) return;
    const file = [...run.files.values()].find((f) => !f.closed && mono() - f.openedAt > 14_000);
    if (!file) return;
    run.keyframeProbe = 'running';
    execFile(this.ctx.ffprobe, ['-v', 'error', '-select_streams', 'v:0', '-skip_frame', 'nokey',
      '-show_entries', 'frame=pts_time', '-of', 'csv=p=0', path.join(run.folder, file.name)],
    { timeout: 15_000, windowsHide: true, maxBuffer: 1024 * 1024 }, (err, stdout) => {
      run.keyframeProbe = 'done';
      const times = String(stdout || '').split(/\r?\n/).filter((l) => l.trim()).map(Number).filter(Number.isFinite);
      if (times.length < 2) {
        log.info(`gravação ${run.sessionId}: não foi possível medir os quadros-chave (${err ? err.message : 'poucos quadros'})`);
        return;
      }
      let gap = 0;
      for (let i = 1; i < times.length; i += 1) gap = Math.max(gap, times[i] - times[i - 1]);
      run.keyframeSec = Math.round(gap * 100) / 100;
      log.info(`gravação ${run.sessionId}: quadro-chave a cada ${run.keyframeSec} s no máximo (${times.length} no trecho)`);
    });
  }

  // ------------------------------------------------------------------ parar
  async stop(reason = 'stopped', message = '') {
    const run = this.run;
    if (!run || this.status === 'idle') return this.state();
    if (this.status === 'stopping') {
      await run.finished;
      return this.state();
    }
    const wasStarting = this.status === 'starting';
    this.status = 'stopping';
    // partida cancelada: a sessao fica "interrompida" no motor, nunca "encerrada" (uma continuacao cancelada
    // ainda pode ser continuada depois)
    run.stopReason = wasStarting ? 'interrupted' : reason;
    run.stopMessage = wasStarting && !message ? 'A gravação foi cancelada antes de começar.' : message;
    // captura ainda subindo (partida ou reconexao): quem espera por ela desiste ja, sem os 20 s do limite (D1)
    if (run.page && run.page.starting) {
      if (wasStarting) run.cancelled = true;
      run.abortLaunch = true; // a pagina pode nem ter carregado: o _finish nao espera os 20 s pelo "stopped"
      run.page.rejectStarted(new UserError('A gravação foi encerrada antes de a captura começar.'));
    }
    this._emit();
    run.finished = this._finish(run);
    await run.finished;
    return this.state();
  }

  async _finish(run) {
    this._unregisterShortcuts(run);
    for (const timer of run.timers) clearInterval(timer);
    clearTimeout(run.reconnectTimer);
    if (this.win && !this.win.isDestroyed() && !this.win.webContents.isCrashed()) {
      try {
        this.win.webContents.send('gravador:command', { type: 'stop' });
        if (run.page) await Promise.race([run.page.ended, delay(run.abortLaunch ? ABORT_WAIT_MS : STOP_TIMEOUT_MS)]);
      } catch { /* a pagina ja foi embora */ }
    }
    // o que a pagina nao fechou (caiu ou nao respondeu) e fechado aqui
    for (const file of run.files.values()) this._closeFile(run, file);
    await Promise.all([...run.files.values()].map((f) => f.done));
    const elapsed = this._now(run);

    this._trackAd(run, false); // anuncio passando na hora de parar: fecha o intervalo
    // Os trechos que pararam juntos: o mais novo e o ultimo da live (a sobra curta e descartada).
    const discarded = this._decidePending(run, { lastIsFinal: true });
    await this._flushMarks(run);
    const status = run.stopReason === 'stopped' ? 'stopped' : 'interrupted';
    await this._post(run, `/api/lives/${run.sessionId}/stop`, { elapsed, status });
    await run.chain;
    this._destroyWindow();
    if (Number.isInteger(run.powerBlock) && powerSaveBlocker.isStarted(run.powerBlock)) {
      powerSaveBlocker.stop(run.powerBlock);
    }
    this.last = {
      sessionId: run.sessionId,
      status,
      elapsed,
      bytes: run.bytes,
      segments: run.files.size - discarded,
      marks: run.marks,
      pendingMarks: run.markQueue.length,
      message: run.stopMessage,
    };
    log.info(`gravação ${run.sessionId} terminou (${status}): ${clock(elapsed)}, `
      + `${(run.bytes / 1024 ** 2).toFixed(0)} MB${run.stopMessage ? ` · ${run.stopMessage}` : ''}`);
    this.status = 'idle';
    this.run = null;
    this._emit();
    this.ctx.notify(status === 'stopped'
      ? { title: run.liveEnded ? 'A live terminou' : 'Gravação encerrada',
        body: run.liveEnded ? `${clock(elapsed)} gravados. ${run.stopMessage}`
          : `${clock(elapsed)} gravados. Os cortes saem na biblioteca do projeto.` }
      : { title: 'A gravação parou', body: run.stopMessage || 'O que foi gravado até aqui continua sendo cortado.' });
  }

  // ------------------------------------------------------------------ apoio
  // Devolve os bytes livres (null se nao deu para medir).
  async _checkDisk(folder, starting) {
    let stats;
    try {
      stats = await fs.promises.statfs(folder);
    } catch {
      return null;
    }
    const free = Number(stats.bavail) * Number(stats.bsize);
    if (free < MIN_FREE_BYTES) {
      throw new UserError(starting
        ? 'O disco da pasta de dados tem menos de 2 GB livres. Libere espaço antes de gravar.'
        : 'O disco ficou com menos de 2 GB livres; a gravação parou para não travar o computador.');
    }
    return free;
  }

  // Avisos de trecho ao backend em ordem (aberto antes de fechado), com novas tentativas. Uma falha nao para a
  // gravacao: quando o backend volta, resync() reenvia tudo; e o backend fecha os trechos que ficaram abertos.
  // `settled(ok)`: chamado com true quando o motor respondeu (aceitou ou recusou de vez) e com false quando as
  // tentativas acabaram sem resposta.
  _post(run, pathname, body, settled = null) {
    const done = (ok) => {
      if (settled) {
        try {
          settled(ok);
        } catch { /* so anota */ }
      }
    };
    const send = async () => {
      for (let attempt = 0; attempt < 4; attempt += 1) {
        try {
          const res = await this.ctx.api.sendJson('POST', pathname, body);
          if (res.ok) {
            done(true);
            return await res.json().catch(() => null);
          }
          if (res.status < 500) {
            log.warn(`gravação: ${pathname} recusado (${res.status}): ${(await res.text()).slice(0, 200)}`);
            done(true);
            return null;
          }
        } catch (err) {
          log.warn(`gravação: ${pathname} falhou: ${err.message}`);
        }
        await delay(1500 * (attempt + 1));
      }
      done(false);
      return null;
    };
    const next = run.chain.then(send);
    run.chain = next.catch(() => null);
    return next;
  }

  _emit() {
    try {
      this.ctx.onChange(this.state());
    } catch (err) {
      log.warn('aviso de estado da gravação falhou:', err.message);
    }
  }
}

module.exports = { LiveRecorder, QUALITY, MARK_KEY, SHORTCUTS, SHORTCUT_LABELS, PRESETS, DEFAULT_LIMITS };
