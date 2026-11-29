'use strict';
// Verificacoes do teste de fumaca (npm run smoke). Roda com o backend ja no ar e o painel carregado
// numa janela oculta, sobre uma pasta de dados temporaria. Lanca Error com o motivo quando algo falha.

const crypto = require('node:crypto');
const path = require('node:path');

const API_METHODS = [
  'getState', 'setAutoStart', 'setCloseToTray', 'chooseDataDir', 'setPort', 'openPath', 'openExternal',
  'pickVideoFiles', 'getPathForFile', 'restartBackend', 'installGpuPack', 'onGpuProgress', 'onNavigate',
  'listCaptureSources', 'capturePreview', 'startRecording', 'resumeRecording', 'stopRecording', 'markMoment', 'undoMark',
  'getRecording', 'onRecording',
];

const NAVIGATE_CHANNEL = 'clipador:navigate'; // o mesmo canal de main.js (navigate) e preload.js (onNavigate)

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function check(condition, message) {
  if (!condition) throw new Error(message);
}

function samePath(a, b) {
  return path.normalize(String(a)).toLowerCase() === path.normalize(String(b)).toLowerCase();
}

// Captura da janela para as telas do teste. A janela aparece com showInactive (sem foco) e o compositor do
// Chromium as vezes nao entrega o quadro: capturePage rejeita com "UnknownVizError" ou devolve imagem vazia. Pede
// um quadro novo (invalidate) e tenta de novo; cada falha e relatada por onRetry, e a ultima e o motivo da falha.
async function capturePageRetrying(wc, onRetry, attempts = 5) {
  let last = null;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    try {
      const image = await wc.capturePage();
      if (!image.isEmpty()) return image;
      last = new Error('o compositor devolveu uma imagem vazia');
    } catch (err) {
      last = err;
    }
    if (attempt < attempts) {
      onRetry(last, attempt);
      wc.invalidate();
      await delay(500 * attempt);
    }
  }
  throw new Error(`a captura da tela falhou ${attempts} vezes: ${last.message}`);
}

// Espera uma expressao da pagina ficar verdadeira. A pagina pode estar recarregando no meio do caminho:
// uma consulta que falha ou nao responde conta como "ainda nao".
async function waitForPage(wc, expression, what, timeoutMs = 25_000) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = await Promise.race([
      wc.executeJavaScript(expression, true).catch(() => null),
      delay(3000).then(() => null),
    ]);
    if (value) return value;
    if (Date.now() > deadline) throw new Error(`tempo esgotado esperando ${what}`);
    await delay(200);
  }
}

// O que o backend recebeu do Electron (contrato, secao 3) e como responde no modo desktop (secao 4),
// lido pela propria pagina, com o cookie de login.
const BACKEND_PROBE = `(async () => {
  const json = async (url) => {
    const res = await fetch(url, { cache: 'no-store' });
    return { status: res.status, body: await res.json().catch(() => null) };
  };
  const callback = await fetch('/api/oauth/youtube/callback?error=access_denied', { redirect: 'manual', cache: 'no-store' });
  return {
    settings: await json('/api/settings'),
    integrations: await json('/api/settings/integrations'),
    callback: { status: callback.status, contentType: callback.headers.get('content-type') || '' },
  };
})()`;

// Barra de titulo do painel logado (contrato, secao 6).
const TITLEBAR_PROBE = `(() => {
  const bar = document.querySelector('.app > .titlebar');
  if (!bar) return null;
  const style = getComputedStyle(bar);
  return {
    height: bar.getBoundingClientRect().height,
    region: style.getPropertyValue('-webkit-app-region') || style.getPropertyValue('app-region'),
  };
})()`;

// Codigo executado na pagina: confere window.clipador e exercita o IPC sem efeitos colaterais.
const PAGE_PROBE = `(async () => {
  const c = window.clipador;
  if (!c) return { present: false };
  const rejects = async (fn) => { try { await fn(); return null; } catch (e) { return String(e && e.message); } };
  const unsubscribe = c.onNavigate(() => {});
  const out = {
    present: true,
    isDesktop: c.isDesktop,
    version: c.version,
    keys: Object.keys(c),
    htmlClass: document.documentElement.classList.contains('is-desktop'),
    title: document.title,
    state: await c.getState(),
    memoryFilePath: c.getPathForFile(new File(['x'], 'teste.txt')),
    unsubscribeType: typeof unsubscribe,
    badPort: await rejects(() => c.setPort(80)),
    badUrl: await rejects(() => c.openExternal('file:///C:/Windows/win.ini')),
    badKind: await rejects(() => c.openPath('../segredo')),
    badFlag: await rejects(() => c.setCloseToTray('sim')),
  };
  if (typeof unsubscribe === 'function') unsubscribe();
  return out;
})()`;

// Centro de um link da coluna lateral (null se ele nao estiver visivel), para clicar nele de verdade.
const SIDEBAR_LINK_PROBE = (href) => `(() => {
  const link = document.querySelector('.sidebar a[href=${JSON.stringify(href)}]');
  if (!link) return null;
  const box = link.getBoundingClientRect();
  const point = { x: Math.round(box.left + box.width / 2), y: Math.round(box.top + box.height / 2) };
  const hit = document.elementFromPoint(point.x, point.y);
  return hit && link.contains(hit) ? point : null;
})()`;

// Ctrl+clique com o botao esquerdo, como eventos de entrada de verdade (o mesmo caminho do mouse do usuario).
function ctrlClick(wc, point) {
  const event = { x: point.x, y: point.y, button: 'left', clickCount: 1, modifiers: ['control'] };
  wc.sendInputEvent({ type: 'mouseMove', x: point.x, y: point.y });
  wc.sendInputEvent({ ...event, type: 'mouseDown' });
  wc.sendInputEvent({ ...event, type: 'mouseUp' });
}

// ctx: { win, origin, port, dataDir, version, notifier, api, tray, recorder, backend, openTestPattern,
//        isContentProtected, openInViewer, viewerWindow, isOAuthHost, openSplash, closeSplash }
//
// Gravacao de live (recorder.js + clipador/live.py), de verdade, em duas partes:
// 1. a primeira tela por ~13 s, com area da live, trechos de 6 s e 4 s de sobreposicao: troca de trecho, descarte
//    da sobra curta do fim, F8 sem balao (a tela inteira esta na captura) e o painel fora da captura;
// 2. a janela "Clipador · padrao de teste" (fonte sintetica, roteiro 2.0) por ~2 min, com trechos de 20 s: estado
//    vivo, saude (som, imagem parada, preta, tamanho), quadros-chave, marcas com tipo e desfazer, bloqueio e
//    suspensao, reconexao (janela fechada, gravador derrubado), queda do backend e retomada.
// O que aparece na tela fica so na pasta temporaria do teste, apagada no fim; os videos sao excluidos assim que
// aparecem, antes do pipeline carregar o modelo de fala.
// Rotas do backend que ainda nao existem (contrato v2 em andamento) viram uma linha "(motor)" em vez de falha.

function waitFor(fn, what, timeoutMs = 10_000, everyMs = 250) {
  const deadline = Date.now() + timeoutMs;
  return (async () => {
    for (;;) {
      let value = null;
      try {
        value = await fn();
      } catch { /* conta como "ainda nao" */ }
      if (value) return value;
      if (Date.now() > deadline) throw new Error(`tempo esgotado esperando ${what}`);
      await delay(everyMs);
    }
  })();
}

const jsonOf = async (res) => ({ status: res.status, body: await res.json().catch(() => null) });

function ffTool(name) {
  const runtime = require('./paths').resolveRuntime();
  return (name === 'ffprobe' ? runtime.ffprobe : runtime.ffmpeg) || name;
}

function probeSize(file) {
  const { spawnSync } = require('node:child_process');
  const probe = spawnSync(ffTool('ffprobe'), ['-v', 'error', '-select_streams', 'v:0', '-show_entries',
    'stream=width,height', '-of', 'csv=p=0', file], { encoding: 'utf8', windowsHide: true });
  const [w, h] = String(probe.stdout || '').trim().split(',').map(Number);
  return w > 0 && h > 0 ? { w, h } : null;
}

// Tira do pipeline os videos das gravacoes de teste assim que aparecem (o modelo de fala nao chega a carregar).
// As partes sao so canceladas: o arquivo remontado mora na pasta do video e e dele que sai o recorte de um momento
// marcado. Os videos dos momentos sao excluidos. Numa sessao marcada com `dims`, anota o tamanho de cada parte.
function startSweeper(ctx) {
  const fs = require('node:fs');
  const sessions = new Map(); // sid -> { dims: bool }
  const deleted = new Set();
  const partDims = new Map(); // `${sid}:${index}` -> {w, h}
  let stopped = false;
  const loop = (async () => {
    while (!stopped) {
      for (const [sid, opts] of sessions) {
        const res = await ctx.api.request(`/api/lives/${sid}`).catch(() => null);
        if (!res || !res.ok) continue;
        const live = await res.json().catch(() => null);
        for (const v of (live && live.videos) || []) {
          // o SQLite reaproveita o numero de um video excluido: a chave inclui o titulo
          const key = `${v.id}|${v.title}`;
          if (deleted.has(key)) continue;
          if (opts.dims && v.kind === 'segment' && Number.isInteger(v.index)) {
            const name = `parte-${String(v.index + 1).padStart(4, '0')}.mkv`;
            const places = [path.join(ctx.dataDir, 'videos', String(v.id), name),
              path.join(ctx.dataDir, 'lives', String(sid), name)];
            const file = places.find((p) => fs.existsSync(p));
            const size = file ? probeSize(file) : null;
            if (size) partDims.set(`${sid}:${v.index}`, size);
          }
          deleted.add(key);
          if (v.kind === 'segment') {
            await ctx.api.request(`/api/videos/${v.id}/cancel`, { method: 'POST' }).catch(() => null);
          } else {
            await ctx.api.request(`/api/videos/${v.id}`, { method: 'DELETE' }).catch(() => null);
          }
        }
      }
      await delay(800);
    }
  })();
  return {
    add: (sid, opts = {}) => sessions.set(sid, opts),
    deleted,
    partDims,
    stop: async () => {
      stopped = true;
      await loop;
    },
  };
}

function readJournal(folder) {
  const fs = require('node:fs');
  try {
    return fs.readFileSync(path.join(folder, 'marks.jsonl'), 'utf8').split(/\r?\n/).filter(Boolean)
      .map((line) => JSON.parse(line));
  } catch {
    return [];
  }
}

// Cinza medio de um quadrado no quadro do instante `at` (s) do arquivo: o digito do segundo do padrao de teste.
function grayAt(file, at, x, y) {
  const { spawnSync } = require('node:child_process');
  const run = spawnSync(ffTool('ffmpeg'), ['-v', 'error', '-i', file, '-ss', at.toFixed(2), '-frames:v', '1',
    '-vf', `crop=16:16:${x}:${y},scale=1:1:flags=area`, '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
  { windowsHide: true, timeout: 20_000 });
  return run.stdout && run.stdout.length ? run.stdout[0] : null;
}

async function liveOf(ctx, sid) {
  return ctx.api.request(`/api/lives/${sid}`).then(jsonOf).then((r) => r.body);
}

// ---------------------------------------------------------------- 1. tela inteira
async function checkScreenRecording(ctx, wc, project, screen, sweeper) {
  const out = [];
  // so a metade central da tela e "a live": a captura e maior e o backend recorta cada parte ao fecha-la
  const crop = process.env.CLIPADOR_SMOKE_NO_CROP === '1' ? null : { x: 0.25, y: 0.25, w: 0.5, h: 0.5 };
  const created = await jsonOf(await ctx.api.sendJson('POST', '/api/lives', {
    project_id: project.id, title: 'Live do teste', source_label: screen.name, segment_seconds: 600,
    capture: { crop, fps: 30 }, rights_confirmed: true,
  }));
  check(created.status === 200, `criar a gravação respondeu ${created.status}`);
  const sid = created.body.id;
  sweeper.add(sid, { dims: true });
  await wc.executeJavaScript(`window.__rec = []; window.__last = null;
    window.clipador.onRecording((s) => { window.__last = s; if (window.__rec[window.__rec.length - 1] !== s.status) window.__rec.push(s.status); });
    true`, true);

  const notices = [];
  const notify = ctx.recorder.ctx.notify;
  ctx.recorder.ctx.notify = (notice) => {
    notices.push(notice);
    return notify(notice);
  };
  let flashes = 0;
  const flash = ctx.tray.flash;
  ctx.tray.flash = () => {
    flashes += 1;
    return flash();
  };
  let mid;
  let marked;
  let done;
  try {
    const started = await ctx.recorder.start({ sessionId: sid, sourceId: screen.id, sourceName: screen.name,
      title: 'Live do teste', segmentSeconds: 6, overlapSeconds: 4, quality: '1080p30', crop });
    check(started.status === 'recording', `o gravador ficou em "${started.status}"`);
    check(ctx.isContentProtected() === true, 'gravando a tela inteira, a janela do Clipador não ficou fora da captura');
    check(ctx.recorder.noticeMode() === 'hidden', `modo dos avisos gravando a tela: ${ctx.recorder.noticeMode()}`);
    await waitFor(() => ctx.recorder.state().elapsed > 2, 'a gravação da tela andar', 8000);
    // F8 pelo atalho: com a tela inteira na captura, nenhum aviso; a bandeja pisca
    const before = notices.length;
    marked = await ctx.recorder.markMoment({ preset: 'mark', source: 'key' });
    check(marked.state === 'sent' && marked.n >= 1, `marcar momento devolveu ${JSON.stringify(marked)}`);
    check(notices.length === before, `gravando a tela, a marca gerou aviso nativo: ${JSON.stringify(notices.slice(before))}`);
    check(flashes >= 1, 'a bandeja não piscou ao aceitar a marca');
    // para logo depois do 3º trecho abrir: a sobra (< metade da sobreposicao) e descartada
    await waitFor(() => ctx.recorder.state().segments >= 3, 'o 3º trecho abrir', 20_000, 100);
    mid = ctx.recorder.state();
    check(mid.bytes > 100_000, `quase nada foi gravado (${mid.bytes} bytes)`);
    if (crop) check(mid.cropped === true, 'o gravador não recebeu a área da live');
    done = await ctx.recorder.stop('stopped');
  } finally {
    ctx.recorder.ctx.notify = notify;
    ctx.tray.flash = flash;
  }
  check(done.status === 'idle' && done.last && done.last.status === 'stopped', 'a gravação não terminou direito');
  check(ctx.isContentProtected() === false, 'a janela continuou fora da captura depois de parar');
  const events = await wc.executeJavaScript('window.__rec', true);
  check(events.includes('recording') && events.includes('idle'), `o painel não recebeu o estado da gravação: ${events}`);
  out.push(`gravação da tela: painel fora da captura enquanto grava; F8 aceito (nº ${marked.n}) sem aviso nativo, `
    + `bandeja piscou ${flashes}x; ${(done.last.bytes / 1024 ** 2).toFixed(1)} MB em ${done.last.elapsed.toFixed(1)} s`);
  return { out, sid, crop, mid, marked };
}

// ---------------------------------------------------------------- 2. padrao de teste
async function checkPatternRecording(ctx, wc, project, sweeper) {
  const out = [];
  const fs = require('node:fs');
  const { powerMonitor, powerSaveBlocker, globalShortcut } = require('electron');
  const { TITLE } = require('./test-pattern');
  const { iconVariant } = require('./icons');
  const rec = ctx.recorder;
  let pattern = ctx.openTestPattern();
  await pattern.ready;
  const source = await waitFor(async () => (await rec.listSources()).find((s) => s.name === TITLE),
    'a janela de padrão de teste aparecer na lista de fontes', 10_000, 300);
  const created = await jsonOf(await ctx.api.sendJson('POST', '/api/lives', {
    project_id: project.id, title: 'Padrão de teste', source_label: TITLE, segment_seconds: 600,
    capture: { crop: null, fps: 30 }, rights_confirmed: true,
  }));
  check(created.status === 200, `criar a gravação do padrão respondeu ${created.status}`);
  const sid = created.body.id;
  sweeper.add(sid);
  const folder = path.join(ctx.dataDir, 'lives', String(sid));
  const savedLimits = { ...rec.limits };
  // avisos de saude em segundos (o padrao e 30 a 60 s): o teste nao pode esperar tanto
  Object.assign(rec.limits, { silentS: 3, frozenS: 3, blackS: 3, lowFpsS: 3 });
  const opts = { sessionId: sid, sourceId: source.id, sourceName: TITLE, title: 'Padrão de teste', segmentSeconds: 20,
    overlapSeconds: 6, quality: '720p30', muteLocal: false, crop: null };
  const warned = (re) => rec.state().health.warnings.some((w) => re.test(w));
  const notes = [];
  const notices = [];
  const notify = rec.ctx.notify;
  rec.ctx.notify = (notice) => {
    notices.push(notice);
    return notify(notice);
  };
  try {
    await wc.executeJavaScript('window.__last = null; true', true);
    const t0 = Date.now();
    const started = await rec.start(opts);
    check(started.status === 'recording', `o gravador do padrão ficou em "${started.status}"`);
    check(rec.noticeMode() === 'silent', `gravando uma janela, os avisos deveriam ser só sem som (${rec.noticeMode()})`);

    // C9: em 5 s o painel ja recebe bytes > 0; bandeja com icone e dica de gravacao
    await waitFor(() => wc.executeJavaScript('!!(window.__last && window.__last.bytes > 0)', true),
      'o painel receber o estado com bytes > 0', Math.max(500, 6500 - (Date.now() - t0)), 200);
    const firstBytesAfter = (Date.now() - t0) / 1000;
    // vermelho, ou amarelo quando ja ha aviso de saude
    const expectIcon = () => iconVariant(rec.state());
    await waitFor(() => ctx.tray.iconState() === expectIcon(), `ícone da bandeja ${expectIcon()} (está ${ctx.tray.iconState()})`, 5000);
    check(/Gravando Padrão de teste · \d+:\d\d · \d+ momentos?/.test(ctx.tray.tooltip()), `dica da bandeja: ${ctx.tray.tooltip()}`);
    const items = ctx.tray.buildMenu().items.filter((i) => i.type !== 'separator').map((i) => i.label);
    check(items.some((l) => l.startsWith('Marcar momento')) && items.includes('Parar gravação…'),
      `menu da bandeja gravando: ${items.join(' | ')}`);
    out.push(`estado vivo: painel com bytes > 0 em ${firstBytesAfter.toFixed(1)} s; ícone da bandeja ${ctx.tray.iconState()}, dica `
      + `"${ctx.tray.tooltip()}"; menu: ${items.slice(0, 7).join(' · ')}`);

    // 1.2 / 1.1: saude, miniatura, codificador, disco
    const h0 = await waitFor(() => {
      const s = rec.state();
      return s.health && s.health.fps > 5 && s.health.audioDb !== null && s.preview.startsWith('data:image/jpeg')
        && s.rate > 0 ? s : null;
    }, 'fps, nível do som, miniatura e taxa no estado', 12_000);
    check(h0.health.audioDb > -40, `o tom do padrão (19 kHz) não aparece no nível do som (${h0.health.audioDb} dBFS)`);
    check(['hardware', 'software', 'unknown'].includes(h0.health.encoder) && h0.health.codec, 'codificador sem diagnóstico');
    check(h0.disk && h0.disk.free > 0 && h0.disk.hoursLeft > 0, `disco sem estimativa: ${JSON.stringify(h0.disk)}`);
    const keys = h0.shortcuts;
    for (const [name, accel] of Object.entries(keys)) {
      check(accel === null || globalShortcut.isRegistered(accel), `atalho ${name} no estado (${accel}) não está registrado`);
    }
    out.push(`saúde: ${h0.health.fps} fps, som ${h0.health.audioDb} dBFS, codec ${h0.health.codec} (${h0.health.encoder}), `
      + `${(h0.rate / 1024 ** 2).toFixed(1)} MB/min, disco livre ${(h0.disk.free / 1024 ** 3).toFixed(0)} GB ≈ ${h0.disk.hoursLeft} h, `
      + `miniatura ${Math.round(h0.preview.length / 1024)} KB; atalhos ${Object.entries(keys).map(([k, v]) => `${k}=${v || 'ocupado'}`).join(', ')}`);

    // C2 + 1.3: marca pelo atalho (aviso sem som), diario antes do envio, desfazer, lance curto
    const m1 = await rec.markMoment({ preset: 'mark', source: 'key', label: 'teste de desfazer' });
    check(m1.state === 'sent' && m1.n >= 1, `marca pelo atalho: ${JSON.stringify(m1)}`);
    const silentNotice = notices.find((n) => n.title === m1.message);
    check(silentNotice && silentNotice.silent === true, `o aviso da marca não saiu sem som: ${JSON.stringify(notices)}`);
    const journal1 = readJournal(folder).filter((l) => l.client_id === m1.clientId).map((l) => l.state);
    check(journal1.join(',') === 'pending,sent', `diário da marca: ${journal1.join(',')}`);
    let undone = null;
    try {
      undone = await rec.undoMark();
    } catch (err) {
      if (!err.routeMissing) throw new Error(`desfazer a marca falhou: ${err.message}`);
      notes.push(`(motor) DELETE /marks/{n} ainda não existe (${err.status}): desfazer não conferido no backend`);
    }
    if (undone) {
      const after = await liveOf(ctx, sid);
      const mark = after.marks.find((m) => m.n === m1.n);
      check(mark && mark.status === 'cancelled', `a marca desfeita ficou ${JSON.stringify(mark)}`);
      check(readJournal(folder).some((l) => l.client_id === m1.clientId && l.state === 'cancelled'), 'o diário não registrou o desfazer');
      let late = null;
      try {
        await rec.undoMark();
      } catch (err) {
        late = err.message;
      }
      check(late, 'desfazer duas vezes a mesma marca foi aceito');
    }
    const m2 = await rec.markMoment({ preset: 'short', label: 'lance curto' });
    check(m2.state === 'sent' && m2.before === 30 && m2.after === 10, `lance curto: ${JSON.stringify(m2)}`);
    const live2 = await liveOf(ctx, sid);
    const mark2 = live2.marks.find((m) => m.n === m2.n);
    if (mark2 && mark2.before !== undefined) {
      check(mark2.before === 30 && mark2.after === 10, `o backend gravou o lance curto como ${JSON.stringify(mark2)}`);
      check(mark2.label === 'lance curto', `rótulo da marca no backend: ${mark2.label}`);
    } else {
      notes.push('(motor) a marca ainda não guarda before/after/label: recorte de 30/10 s não conferido no backend');
    }
    out.push(`marcas: atalho nº ${m1.n} (aviso sem som, diário pending→sent)`
      + `${undone ? ', desfeita em seguida (cancelled no backend)' : ''}; lance curto nº ${m2.n} com 30/10 s`
      + `${m2.merged ? ' (juntado)' : ''}`);

    // Integracao: o painel de verdade (/gravar) monta a tela da gravacao com o estado do gravador e os dados do
    // motor: bloco de saude com fps e som, a marca com rotulo e o contador de momentos. Uma quebra do React
    // desmontaria o painel inteiro (some a barra de titulo).
    wc.send(NAVIGATE_CHANNEL, '/gravar');
    const panel = await waitForPage(wc, `(() => {
      if (location.pathname !== '/gravar' || !document.querySelector('.app > .titlebar')) return null;
      const health = document.querySelector('.rec-live .rec-health');
      const text = document.body.innerText;
      // o rotulo na lista de momentos vem do motor (GET /api/lives/{id}), nao do estado do gravador
      const fromEngine = [...document.querySelectorAll('.rec-live .rec-mark-label')].some((b) => b.innerText.trim() === 'lance curto');
      if (!health || !/Quadros por segundo/.test(health.innerText) || !fromEngine || !text.includes('Momentos')) return null;
      return { health: health.innerText.replace(/\\s+/g, ' ').slice(0, 400), title: document.querySelector('.app > .titlebar').innerText };
    })()`, 'o painel /gravar mostrar a gravação (saúde e o momento "lance curto")', 25_000);
    check(/Gravando/.test(panel.title), `a barra de título do painel não mostra a gravação: ${panel.title}`);
    out.push(`painel /gravar durante a gravação: bloco Saúde ("${panel.health.slice(0, 140)}…"), momento "lance curto" na lista, `
      + 'barra de título "Gravando"');

    // C1: trocar porta ou pasta, instalar o pacote da GPU e reiniciar o motor ficam bloqueados durante a gravacao
    const blocked = await wc.executeJavaScript(`Promise.all([
      window.clipador.setPort(${ctx.port + 1}), window.clipador.chooseDataDir(),
      window.clipador.installGpuPack(), window.clipador.restartBackend(),
    ].map((p) => p.then(() => 'aceito', (e) => e.message)))`, true);
    check(blocked.every((m) => /^Pare a gravação antes/.test(m)), `ações perigosas durante a gravação: ${blocked.join(' | ')}`);
    // C10: tela bloqueada (a imagem do padrao nao muda)
    powerMonitor.emit('lock-screen');
    await waitFor(() => warned(/Tela bloqueada/), 'o aviso de tela bloqueada', 4000);
    powerMonitor.emit('unlock-screen');
    check(!warned(/Tela bloqueada/), 'o aviso de tela bloqueada não sumiu ao desbloquear');
    out.push('durante a gravação: trocar porta e pasta, instalar a aceleração e reiniciar o motor recusados '
      + '("Pare a gravação antes…"); aviso de tela bloqueada aparece e some');

    // 1.1: quadros-chave a cada 2 s e relogio do padrao, no trecho 0 ainda aberto (o bruto que o recorte le)
    await waitFor(() => rec.state().elapsed >= 16, 'o trecho 0 ter 16 s', 30_000);
    const seg0 = path.join(folder, [...rec.run.files.values()].find((f) => f.index === 0).name);
    const { spawnSync } = require('node:child_process');
    const kf = spawnSync(ffTool('ffprobe'), ['-v', 'error', '-select_streams', 'v:0', '-skip_frame', 'nokey',
      '-show_entries', 'frame=pts_time', '-of', 'csv=p=0', seg0], { encoding: 'utf8', windowsHide: true, timeout: 20_000 });
    const times = String(kf.stdout || '').split(/\r?\n/).filter((l) => l.trim()).map(Number).filter(Number.isFinite);
    check(times.length >= 3, `poucos quadros-chave no trecho 0 (${times.length}): ${kf.stderr || ''}`);
    const gaps = times.slice(1).map((t, i) => t - times[i]);
    const maxGap = Math.max(...gaps);
    check(maxGap <= 2.5, `quadro-chave a cada ${maxGap.toFixed(2)} s no máximo (esperado ≤ 2,5 s): ${times.map((t) => t.toFixed(1)).join(' ')}`);
    const reading = [3.5, 8.5, 13.5].map((at) => grayAt(seg0, at, 72, 172));
    const digits = reading.map((v) => (v === null ? null : Math.round((v - 12) / 25)));
    const step = (a, b) => (b - a + 10) % 10;
    check(digits.every((d) => d !== null), `não foi possível ler o relógio do padrão no trecho 0: ${reading}`);
    check([4, 5, 6].includes(step(digits[0], digits[1])) && [4, 5, 6].includes(step(digits[1], digits[2])),
      `o relógio gravado não anda 5 s a cada 5 s: cinzas ${reading.join(', ')} → dígitos ${digits.join(', ')}`);
    const measured = await waitFor(() => rec.state().health.keyframeMeasured && rec.state().health, 'o diagnóstico de quadros-chave', 10_000);
    out.push(`quadros-chave (ffprobe no trecho bruto): ${times.length} em ${times[times.length - 1].toFixed(1)} s, `
      + `intervalo máximo ${maxGap.toFixed(2)} s; diagnóstico do gravador ${measured.keyframeSec} s; relógio do `
      + `padrão no arquivo: dígitos ${digits.join(' → ')} em 3,5/8,5/13,5 s`);

    // 1.2: avisos de som mudo, imagem parada, preta e tamanho da janela
    await pattern.webContents.executeJavaScript('pattern.setSilent(true) && pattern.freeze(true)', true);
    const healthNote = () => {
      // o que a pagina do gravador mediu: diz qual dos dois avisos nao veio e por que
      const h = rec.run && rec.run.pageHealth;
      return ` (saúde: ${JSON.stringify(h && { fps: h.fps, frozenFor: h.frozenFor, silentFor: h.silentFor, audioDb: h.audioDb })}; `
        + `avisos: ${rec.state().health.warnings.join(' | ') || 'nenhum'})`;
    };
    await waitFor(() => warned(/imagem está parada/), 'o aviso de imagem parada', 15_000)
      .catch((err) => { err.message += healthNote(); throw err; });
    let silenceChecked = true;
    await waitFor(() => warned(/^Sem som/), 'o aviso de sem som', 15_000).catch((err) => {
      // o gravador capta o som do computador inteiro: com outro programa tocando (musica, jogo), o padrao mudo
      // nao deixa o audio em silencio e o aviso nao tem como aparecer. Isso e do ambiente, nao do Clipador:
      // fica registrado como nao verificado em vez de derrubar o teste.
      const h = rec.run && rec.run.pageHealth;
      if (h && Number.isFinite(h.audioDb) && h.audioDb > -45) {
        silenceChecked = false;
        notes.push(`aviso de sem som NÃO verificado: outro programa estava tocando som no computador (${h.audioDb} dB com o padrão mudo)`);
        return;
      }
      err.message += healthNote();
      throw err;
    });
    await waitFor(() => ctx.tray.iconState() === 'warning', 'o ícone amarelo da bandeja com aviso', 5000);
    await pattern.webContents.executeJavaScript('pattern.setSilent(false) && pattern.freeze(false)', true);
    await waitFor(() => !warned(/imagem está parada/), 'o aviso de imagem parada sumir', 10_000);
    await waitFor(() => !warned(/^Sem som/), 'o aviso de sem som sumir', 10_000).catch((err) => {
      // o som do padrao so chega a gravacao pelo som do computador: com o "electron" mudo no Mixer de volume do
      // Windows (ambiente de quem usa o PC, que o teste nao mexe) ele nunca volta e o aviso fica. Isso e do
      // ambiente, nao do Clipador: fica registrado como nao verificado em vez de derrubar o teste.
      const h = rec.run && rec.run.pageHealth;
      if (silenceChecked && h && Number.isFinite(h.audioDb) && h.audioDb <= -45) {
        notes.push(`aviso de sem som sumir NÃO verificado: o som do padrão não chegou ao som do computador (${h.audioDb} dB; `
          + 'o "electron" pode estar mudo no Mixer de volume do Windows)');
        return;
      }
      err.message += healthNote();
      throw err;
    });
    await pattern.webContents.executeJavaScript('pattern.black(true)', true);
    await waitFor(() => warned(/imagem está preta/), 'o aviso de imagem preta', 12_000);
    await pattern.webContents.executeJavaScript('pattern.black(false)', true);
    pattern.setContentSize(480, 270);
    await waitFor(() => warned(/mudou de tamanho/), 'o aviso de tamanho da janela', 10_000);
    pattern.setContentSize(640, 360);
    await waitFor(() => !warned(/mudou de tamanho/), 'o aviso de tamanho sumir', 10_000);
    await waitFor(() => ctx.tray.iconState() === expectIcon(), 'a bandeja voltar ao ícone sem os avisos do teste', 6000);
    out.push(`avisos de saúde: ${silenceChecked ? 'sem som, ' : ''}imagem parada, preta e tamanho da janela aparecem e somem; `
      + `bandeja amarela com aviso${silenceChecked ? '' : ' (sem som NÃO verificado: havia outro som tocando no computador)'}`);


    // cada trecho novo grava alguns segundos antes da proxima queda (o backend nao processa parte com menos de 5 s).
    // O relogio do trecho comeca antes do primeiro quadro (a captura leva ~1 s para subir) e o gravador derrubado
    // perde o ultimo pedaco de 1 s: com 6 s de relogio o arquivo chegou a ter menos de 5 s de video. 8 s dao folga.
    const settle = () => waitFor(() => {
      const f = rec.run.files.get(rec.run.nextIndex - 1);
      return rec.status === 'recording' && f && !f.closed && rec._now() - f.start >= 8;
    }, 'o trecho novo gravar 8 s', 20_000);

    // C10: impede a suspensao; suspender fecha os trechos e acordar abre um novo
    const blockId = rec.powerBlockId();
    check(Number.isInteger(blockId) && powerSaveBlocker.isStarted(blockId),
      'o bloqueio de suspensão do computador não está ativo durante a gravação');
    const beforeSuspend = rec.run.nextIndex;
    powerMonitor.emit('suspend');
    await waitFor(() => rec.status === 'reconnecting' && !rec.win && [...rec.run.files.values()].every((f) => f.closed),
      'suspender fechar os trechos', 12_000);
    powerMonitor.emit('resume');
    await waitFor(() => rec.status === 'recording' && rec.run.files.has(beforeSuspend), 'acordar abrir um trecho novo', 20_000);
    await settle();
    out.push(`suspensão: trechos fechados ao suspender, trecho ${beforeSuspend} aberto ao acordar; bloqueio de suspensão ativo`);

    // C5: a janela gravada fecha e volta com o mesmo titulo; o gravador cai
    const beforeClose = rec.run.nextIndex;
    pattern.destroy();
    await waitFor(() => rec.status === 'reconnecting', 'o estado "reconectando" ao fechar a janela', 10_000);
    const reason = rec.state().reconnect;
    check(reason && reason.reason, 'reconectando sem motivo no estado');
    // o painel mostra a reconexao (barra de titulo) sem quebrar
    await waitForPage(wc, `!!document.querySelector('.app > .titlebar') && document.querySelector('.app > .titlebar').innerText.includes('Reconectando')`,
      'o painel mostrar "Reconectando a gravação" na barra de título', 6000);
    // marcar durante a reconexao vale (o lance de antes da queda ja esta gravado)
    const duringReconnect = await rec.markMoment({ preset: 'short', label: 'durante a reconexão', source: 'panel' });
    check(duringReconnect && ['sent', 'pending'].includes(duringReconnect.state),
      `marca durante a reconexão: ${JSON.stringify(duringReconnect)}`);
    await delay(2500);
    pattern = ctx.openTestPattern();
    await pattern.ready;
    await waitFor(() => rec.status === 'recording' && rec.run.files.has(beforeClose), 'a gravação voltar na janela reaberta', 40_000);
    check(rec.run.source.name === TITLE && rec.run.source.id !== source.id, `a fonte reconectada é ${rec.run.source.name} (${rec.run.source.id})`);
    await settle();
    const beforeCrash = rec.run.nextIndex;
    rec.win.webContents.forcefullyCrashRenderer();
    await waitFor(() => rec.status === 'reconnecting', 'o estado "reconectando" com o gravador derrubado', 10_000);
    await waitFor(() => rec.status === 'recording' && rec.run.files.has(beforeCrash), 'o gravador voltar depois de cair', 30_000);
    await settle();
    out.push(`reconexão: janela fechada → "${reason.reason}" → reaberta com o mesmo título, trecho ${beforeClose}; `
      + `gravador derrubado → trecho ${beforeCrash}; mesma sessão ${sid}`);
    // a marca feita durante a reconexao sai do trecho gravado antes da queda (espera ela ser recortada antes da
    // proxima marca, para nao serem juntadas)
    let gapMark = null;
    await waitFor(async () => {
      const live = await ctx.api.request(`/api/lives/${sid}`).then(jsonOf).then((r) => r.body, () => null);
      gapMark = live && live.marks.find((m) => m.n === duringReconnect.n);
      return gapMark && gapMark.status !== 'waiting';
    }, 'a marca feita durante a reconexão ser recortada', 90_000);
    // o recorte virou video (video_id); "failed (Processamento cancelado.)" depois disso e o proprio smoke
    // cancelando o pipeline dos videos da gravacao, nao o recorte
    check(gapMark.video_id && (gapMark.status === 'extracted' || gapMark.error === 'Processamento cancelado.'),
      `a marca feita durante a reconexão não virou vídeo: ${JSON.stringify(gapMark)}`);
    out.push(`marca durante a reconexão (nº ${gapMark.n} em ${gapMark.t} s): recortada do trecho de antes da queda, vídeo ${gapMark.video_id}`);

    // C1 + C2: o backend cai no meio da live; a marca fica no diario e chega quando ele volta
    const hb = rec.run.heartbeat;
    if (!hb || hb.status !== 200) {
      notes.push(`(motor) POST /heartbeat respondeu ${hb ? hb.status : 'nada'}: queda do backend não testada`);
    } else {
      const recovered = new Promise((resolve) => ctx.backend.once('recovered', resolve));
      ctx.backend.child.kill();
      await waitFor(async () => (await fetch(`${ctx.origin}/api/health`).then((r) => r.status, () => 0)) !== 200,
        'o backend cair', 10_000);
      const marking = rec.markMoment({ preset: 'mark', label: 'motor fora' });
      // na hora: "Marcado no PC, enviando…" no estado e a linha no diario, antes de qualquer resposta
      const now = rec.state();
      check(now.pendingMarks >= 1 && now.lastMark.state === 'pending' && /enviando/.test(now.lastMark.message),
        `o estado não mostra a marca pendente: ${JSON.stringify(now.lastMark)}`);
      const journal = readJournal(folder);
      const pendingLine = journal[journal.length - 1];
      check(pendingLine && pendingLine.state === 'pending', 'a marca não foi para o diário antes do envio');
      const m3 = await marking;
      check(m3.clientId === pendingLine.client_id, 'a linha do diário não é a da marca');
      // o backend pode ja ter voltado (reinicia em poucos segundos): vale "enviando" ou "aceita depois do reenvio"
      const firstState = m3.state;
      await Promise.race([recovered, delay(120_000).then(() => {
        throw new Error('o backend não voltou em 2 min');
      })]);
      await waitFor(() => readJournal(folder).some((l) => l.client_id === m3.clientId && l.state === 'sent'),
        'a marca pendente ser aceita depois que o backend voltou', 40_000, 500);
      const after = await liveOf(ctx, sid);
      check(after.status === 'recording', `depois da queda, a sessão ficou "${after.status}"`);
      const sentLine = readJournal(folder).find((l) => l.client_id === m3.clientId && l.state === 'sent');
      // a marca pode ter sido juntada a uma anterior (merged): vale o numero que o backend devolveu
      const found = after.marks.find((m) => m.client_id === m3.clientId) || after.marks.find((m) => m.n === sentLine.n);
      check(found, `a marca feita com o backend fora não está na API: ${JSON.stringify(after.marks)}`);
      check(rec.state().pendingMarks === 0, 'ainda há marcas pendentes depois do reenvio');
      out.push(`queda do backend: marca em ${m3.t.toFixed(1)} s ficou "Marcado no PC, enviando…" (diário pending; `
        + `markMoment respondeu "${firstState}"), foi reenviada quando o backend voltou e está na API (nº ${found.n}); `
        + 'sessão continua "recording"');
    }

    await settle();
    // termina como "interrompida" (o caso de uma queda), para a retomada abaixo
    const done = await rec.stop('interrupted', 'teste de retomada');
    check(done.status === 'idle' && done.last.status === 'interrupted', 'a gravação do padrão não terminou direito');
    check(!powerSaveBlocker.isStarted(blockId) && rec.powerBlockId() === null, 'o bloqueio de suspensão continuou');
    check(!globalShortcut.isRegistered('F8') && !globalShortcut.isRegistered('Ctrl+Shift+F8'), 'os atalhos continuaram registrados');
    check(ctx.tray.iconState() === 'idle', `depois de parar, o ícone da bandeja ficou ${ctx.tray.iconState()}`);
    out.push(`padrão de teste gravado: ${(done.last.bytes / 1024 ** 2).toFixed(1)} MB em ${done.last.elapsed.toFixed(1)} s, `
      + `${done.last.segments} trecho(s), ${done.last.marks} momento(s)`);

    // C5: retomar a mesma sessao interrompida (POST /resume) continua a numeracao
    try {
      const fresh = (await rec.listSources()).find((s) => s.name === TITLE);
      const resumed = await rec.resumeRecording({ ...opts, sourceId: fresh.id });
      check(resumed.status === 'recording', `a retomada ficou em "${resumed.status}"`);
      const first = rec.run.nextIndex;
      await waitFor(() => rec.run.files.has(first), 'o trecho da retomada abrir', 10_000);
      await settle();
      check(rec.run.files.get(first).start >= rec.run.offset && rec.run.offset > 0,
        `o trecho da retomada começa em ${rec.run.files.get(first).start} s (deslocamento ${rec.run.offset} s)`);
      const back = await rec.stop('stopped');
      check(back.last.status === 'stopped', 'a retomada não terminou direito');
      out.push(`retomada: POST /resume → trecho ${first} em ${rec.last.elapsed.toFixed(1)} s do relógio da sessão`);
    } catch (err) {
      if (!err.routeMissing) throw err;
      notes.push(`(motor) POST /resume ainda não existe (${err.status}): retomada não testada`);
    }

    // Revisão D1: Cancelar em "Preparando o gravador" e começar outra gravação logo em seguida. A partida cancelada
    // desiste na hora (sem os 20 s do limite) e não derruba a gravação nova.
    const newLive = async (title) => {
      const r = await jsonOf(await ctx.api.sendJson('POST', '/api/lives', {
        project_id: project.id, title, source_label: TITLE, segment_seconds: 600, capture: { crop: null, fps: 30 },
        rights_confirmed: true,
      }));
      check(r.status === 200, `criar a gravação "${title}" respondeu ${r.status}`);
      sweeper.add(r.body.id);
      return r.body.id;
    };
    const cancelSid = await newLive('Partida cancelada');
    const src = (await rec.listSources()).find((s) => s.name === TITLE);
    const tCancel = Date.now();
    const firstTry = rec.start({ ...opts, sessionId: cancelSid, sourceId: src.id }).then(() => 'começou', (e) => e.message);
    await waitFor(() => rec.status === 'starting', 'a partida ficar em "starting"', 5000, 5);
    await rec.stop('stopped');
    const firstResult = await firstTry;
    const cancelMs = Date.now() - tCancel;
    check(/cancelada/.test(firstResult), `a partida cancelada respondeu "${firstResult}"`);
    check(cancelMs < 10_000, `a partida cancelada demorou ${cancelMs} ms para desistir`);
    const cancelledLive = await liveOf(ctx, cancelSid);
    check(cancelledLive.status === 'interrupted', `a sessão da partida cancelada ficou "${cancelledLive.status}"`);
    const nextSid = await newLive('Gravação depois do cancelar');
    const second = await rec.start({ ...opts, sessionId: nextSid, sourceId: src.id });
    check(second.status === 'recording', `a gravação depois do cancelar ficou em "${second.status}"`);
    await delay(3000);
    check(rec.status === 'recording' && rec.run && rec.run.sessionId === nextSid && rec.win && !rec.win.isDestroyed(),
      `a gravação nova morreu depois da partida cancelada (status ${rec.status})`);
    const markKey = rec.run.shortcuts.mark;
    check(!markKey || globalShortcut.isRegistered(markKey), 'o F8 da gravação nova não está registrado');
    out.push(`partida cancelada: desistiu em ${(cancelMs / 1000).toFixed(1)} s ("${firstResult}"), sessão `
      + `${cancelSid} ficou interrompida; a gravação seguinte (${nextSid}) continuou gravando`);

    // Revisão D4: o motor interrompe a sessão por conta própria (como a verificação de órfãs depois de um
    // reinício). O sinal de vida percebe e continua a mesma sessão em vez de gravar em vão.
    await ctx.api.sendJson('POST', `/api/lives/${nextSid}/stop`, { status: 'interrupted', elapsed: rec._now() });
    check((await liveOf(ctx, nextSid)).status === 'interrupted', 'o motor não interrompeu a sessão no teste');
    await waitFor(async () => (await liveOf(ctx, nextSid)).status === 'recording',
      'o programa continuar a sessão interrompida pelo motor', 20_000, 500);
    check(rec.status === 'recording' && !rec.state().health.warnings.some((w) => /encerrou esta sessão/.test(w)),
      'o aviso de sessão encerrada apareceu numa sessão que voltou');
    out.push(`sessão interrompida pelo motor no meio da gravação: o sinal de vida percebeu e continuou a sessão ${nextSid}`);
    const endNext = await rec.stop('stopped');
    check(endNext.status === 'idle' && (!markKey || !globalShortcut.isRegistered(markKey)),
      'os atalhos continuaram registrados depois da gravação seguinte');
  } finally {
    rec.ctx.notify = notify;
    Object.assign(rec.limits, savedLimits);
    if (rec.isActive()) await rec.stop('stopped').catch(() => null);
    if (!pattern.isDestroyed()) pattern.destroy();
  }
  return { out: [...out, ...notes], sid };
}

async function checkRecording(ctx, wc) {
  const out = [];
  const sources = await wc.executeJavaScript('window.clipador.listCaptureSources()', true);
  const screen = Array.isArray(sources) && sources.find((s) => s.kind === 'screen');
  check(screen && screen.thumbnail.startsWith('data:image/'), 'a lista de telas para gravar veio vazia ou sem miniatura');
  out.push(`gravação: ${sources.filter((s) => s.kind === 'screen').length} tela(s) e `
    + `${sources.filter((s) => s.kind === 'window').length} janela(s) disponíveis, com miniatura`);
  const refused = await wc.executeJavaScript(`window.clipador.startRecording({ sessionId: 1, sourceId: '../x',
    quality: '1080p30', segmentSeconds: 600, overlapSeconds: 120 }).then(() => 'aceito', (e) => e.message)`, true);
  check(refused !== 'aceito', 'o processo principal aceitou gravar uma fonte inválida');
  const badOverlap = await wc.executeJavaScript(`window.clipador.startRecording({ sessionId: 1, sourceId: ${JSON.stringify(screen.id)},
    quality: '1080p30', segmentSeconds: 240, overlapSeconds: 120 }).then(() => 'aceito', (e) => e.message)`, true);
  check(/metade do trecho/.test(badOverlap), `sobreposição de meio trecho não foi recusada: ${badOverlap}`);
  const badMark = await wc.executeJavaScript(`window.clipador.markMoment({ preset: 'enorme' }).then(() => 'aceito', (e) => e.message)`, true);
  check(/Tipo de marca/.test(badMark), `marca com tipo desconhecido não foi recusada: ${badMark}`);
  const idleMark = await wc.executeJavaScript(`window.clipador.markMoment().then(() => 'aceito', (e) => e.message)`, true);
  check(/Nenhuma gravação/.test(idleMark), `marcar sem gravação: ${idleMark}`);
  out.push('IPC da gravação: fonte inválida, sobreposição ≥ meio trecho e tipo de marca desconhecido recusados');

  // Modo link: o link e conferido no processo principal (https, so Twitch/YouTube/Kick, um so tipo de fonte)
  const linkAnswers = await wc.executeJavaScript(`(async () => {
    const base = { sessionId: 1, quality: '1080p30', segmentSeconds: 600, overlapSeconds: 120 };
    const tryStart = (extra) => window.clipador.startRecording({ ...base, ...extra }).then(() => 'aceito', (e) => e.message);
    return {
      http: await tryStart({ sourceUrl: 'http://www.twitch.tv/canal' }),
      other: await tryStart({ sourceUrl: 'https://twitch.tv.exemplo.com/canal' }),
      both: await tryStart({ sourceUrl: 'https://www.twitch.tv/canal', sourceId: ${JSON.stringify(screen.id)} }),
      crop: await tryStart({ sourceUrl: 'https://www.twitch.tv/canal', crop: { x: 0, y: 0, w: 0.5, h: 0.5 } }),
      vod: await tryStart({ sourceUrl: 'https://www.twitch.tv/videos/123' }),
    };
  })()`, true);
  check(/https/.test(linkAnswers.http), `link http não foi recusado: ${linkAnswers.http}`);
  check(/Twitch, do YouTube e da Kick/.test(linkAnswers.other), `link de outro site não foi recusado: ${linkAnswers.other}`);
  check(/só um dos dois/.test(linkAnswers.both), `tela e link juntos não foram recusados: ${linkAnswers.both}`);
  check(/área/.test(linkAnswers.crop), `área da live com link não foi recusada: ${linkAnswers.crop}`);
  check(/canal ao vivo/.test(linkAnswers.vod), `link de vídeo gravado da Twitch não foi recusado: ${linkAnswers.vod}`);
  const { parseLiveUrl } = require('./link-source');
  const normalized = ['twitch.tv/Cellbit', 'https://youtu.be/7sGrXwrGJcU', 'https://www.youtube.com/@inteligencialtda',
    'https://player.kick.com/gaules'].map((u) => parseLiveUrl(u));
  check(normalized[0].playerUrl === 'https://player.twitch.tv/?channel=cellbit&parent=twitch.tv&muted=false&autoplay=true'
    && normalized[0].label === 'Twitch · cellbit' && normalized[0].chatChannel === 'cellbit'
    && normalized[1].url === 'https://www.youtube.com/watch?v=7sGrXwrGJcU' && normalized[1].label === 'YouTube · 7sGrXwrGJcU'
    && normalized[2].url === 'https://www.youtube.com/@inteligencialtda/live' && normalized[3].url === 'https://kick.com/gaules',
  `links normalizados de um jeito inesperado: ${JSON.stringify(normalized)}`);
  out.push('IPC do modo link: http, outro site, tela e link juntos, área da live e vídeo gravado recusados; links normalizados');

  const project = await jsonOf(await ctx.api.sendJson('POST', '/api/projects', { name: 'Teste de gravação' }));
  check(project.status === 200, `criar projeto respondeu ${project.status}`);
  const sweeper = startSweeper(ctx);
  try {
    const screenRun = await checkScreenRecording(ctx, wc, project.body, screen, sweeper);
    out.push(...screenRun.out);
    // bloqueios durante a gravacao: trocar porta/pasta, pacote da GPU e reiniciar o motor
    const pattern = await checkPatternRecording(ctx, wc, project.body, sweeper);
    out.push(...pattern.out);

    // O backend remonta os trechos e recorta os momentos marcados.
    const DONE_MARK = new Set(['done', 'extracted', 'clip_ready', 'failed', 'cancelled', 'dismissed']);
    const settled = (live) => live && live.segments.length
      && live.segments.every((s) => s.state === 'closed' || s.state === 'discarded')
      && live.marks.every((m) => DONE_MARK.has(m.status));
    let a = null;
    let b = null;
    await waitFor(async () => {
      a = await liveOf(ctx, screenRun.sid);
      b = await liveOf(ctx, pattern.sid);
      return settled(a) && settled(b);
    }, `o backend terminar os trechos e as marcas: ${JSON.stringify(a && a.segments)} ${JSON.stringify(b && b.segments)}`,
    120_000, 1000);
    const segs = a.segments;
    const states = segs.map((s) => s.state).join(',');
    check(segs.length === 3 && states === 'closed,closed,discarded', `trechos da tela inesperados: ${JSON.stringify(segs)}`);
    check(segs[0].duration > 8.5 && segs[0].duration < 11.5, `o 1º trecho tem ${segs[0].duration} s, esperado ~10`);
    check(segs[1].start > 5 && segs[1].start < 7.5, `o 2º trecho começa em ${segs[1].start} s, esperado ~6`);
    check(!segs.some((s) => s.error), `trecho com erro: ${JSON.stringify(segs)}`);
    // o video do momento e tirado do pipeline pelo proprio teste: "failed" por cancelamento conta como recortado
    const cut = (m) => m.video_id && (m.status !== 'failed' || /cancelad/i.test(m.error || ''));
    check(cut(a.marks[0]), `o momento marcado na tela não virou vídeo: ${JSON.stringify(a.marks)}`);
    await waitFor(() => sweeper.partDims.has(`${screenRun.sid}:0`), 'o tamanho da parte remontada da tela', 15_000);
    const dims = sweeper.partDims.get(`${screenRun.sid}:0`);
    if (screenRun.crop) {
      check(Math.abs(dims.w - screenRun.mid.width) <= 4 && Math.abs(dims.h - screenRun.mid.height) <= 4,
        `a parte tem ${dims.w}x${dims.h}, esperado a área da live (${screenRun.mid.width}x${screenRun.mid.height})`);
    }
    out.push(`backend (tela): trechos ${segs.map((s) => `${s.start.toFixed(1)}+${s.duration.toFixed(1)}s ${s.state}`).join(' · ')}; `
      + `parte ${dims.w}x${dims.h}${screenRun.crop ? ' (área da live)' : ''}; momento ${a.marks[0].status}`);
    const bad = b.segments.filter((s) => s.error);
    check(!bad.length, `trechos do padrão com erro: ${JSON.stringify(bad)}`);
    for (const m of b.marks.filter((x) => x.status !== 'cancelled')) {
      check(cut(m), `momento nº ${m.n} do padrão não virou vídeo: ${JSON.stringify(m)}`);
    }
    const indexes = b.segments.map((s) => s.index);
    check(indexes.every((v, i) => v === i), `numeração dos trechos do padrão com buraco: ${indexes.join(',')}`);
    out.push(`backend (padrão): ${b.segments.length} trechos ${b.segments.map((s) => `#${s.index} ${s.start.toFixed(0)}+${s.duration.toFixed(0)}s ${s.state}`).join(' · ')}; `
      + `marcas ${b.marks.map((m) => `nº ${m.n} ${m.status}${m.error ? ` (${m.error})` : ''}`).join(', ')}; `
      + `${sweeper.deleted.size} vídeo(s) criados e tirados do pipeline`);
  } finally {
    await sweeper.stop();
  }
  return out;
}

// Opcional e demorado (CLIPADOR_SMOKE_LONG_RECORD=<video>, com CLIPADOR_SMOKE_TIMEOUT_S=1500 e uma pasta de dados
// com o modelo de fala): toca o video no ffplay como se fosse a live, grava a JANELA dele com som por
// CLIPADOR_SMOKE_LONG_SECONDS (padrao 230 s) em partes de 2 min, marca o momento em CLIPADOR_SMOKE_LONG_MARK
// (padrao 199 s) e espera o pipeline inteiro (transcricao, analise, selecao, render) terminar cada parte.
async function checkLongRecording(ctx, wc) {
  const { spawn } = require('node:child_process');
  const out = [];
  const json = async (res) => ({ status: res.status, body: await res.json().catch(() => null) });
  const seconds = Number(process.env.CLIPADOR_SMOKE_LONG_SECONDS) || 230;
  const markAt = Number(process.env.CLIPADOR_SMOKE_LONG_MARK) || 199;
  const name = 'Live de teste do Clipador';
  const player = spawn('ffplay', ['-hide_banner', '-loglevel', 'error', '-window_title', name, '-x', '1280', '-y', '720',
    '-autoexit', process.env.CLIPADOR_SMOKE_LONG_RECORD], { stdio: ['ignore', 'ignore', 'pipe'], windowsHide: false });
  // O ffplay faz o papel da live: se ele fechar ou travar no meio, o motivo de uma falha da gravacao e ele.
  let playerErr = '';
  player.stderr.on('data', (chunk) => {
    playerErr = (playerErr + chunk.toString()).slice(-2000);
  });
  let playerExit = null;
  player.on('exit', (code, signal) => {
    playerExit = { code, signal, at: Date.now() };
    console.log(`[smoke] ffplay saiu (código ${code}, sinal ${signal})${playerErr.trim() ? `: ${playerErr.trim()}` : ''}`);
  });
  try {
    let source = null;
    for (let i = 0; i < 40 && !source; i += 1) {
      await delay(250);
      source = (await ctx.recorder.listSources()).find((s) => s.name === name) || null;
    }
    check(source, 'a janela do ffplay não apareceu na lista de fontes');
    // area da live: a janela sem a barra de titulo do Windows (CLIPADOR_SMOKE_LONG_CROP troca; "null" grava inteira)
    const crop = JSON.parse(process.env.CLIPADOR_SMOKE_LONG_CROP || '{"x":0,"y":0.05,"w":1,"h":0.95}');
    const project = (await json(await ctx.api.sendJson('POST', '/api/projects', { name: 'Live longa de teste' }))).body;
    const live = (await json(await ctx.api.sendJson('POST', '/api/lives', {
      project_id: project.id, title: 'Live longa de teste', source_label: name, segment_seconds: 120,
      capture: { crop, fps: 30 }, rights_confirmed: true,
    }))).body;
    const t0 = Date.now();
    await ctx.recorder.start({ sessionId: live.id, sourceId: source.id, sourceName: name, title: live.title,
      segmentSeconds: 120, overlapSeconds: live.overlap_seconds, quality: '1080p30', muteLocal: false, crop });
    const info = ctx.recorder.state();
    await delay(Math.max(0, markAt * 1000 - (Date.now() - t0)));
    check(!playerExit, `o ffplay (a "live" do teste) fechou ${playerExit ? ((playerExit.at - t0) / 1000).toFixed(0) : '?'} s `
      + `depois do início da gravação (código ${playerExit && playerExit.code}): ${playerErr.trim() || 'sem mensagem'}`);
    const marked = await ctx.recorder.markMoment({ preset: 'mark', source: 'key' });
    await delay(Math.max(0, seconds * 1000 - (Date.now() - t0)));
    const done = await ctx.recorder.stop('stopped');
    player.kill();
    out.push(`gravação longa: janela "${name}" ${crop ? `área ${info.width}x${info.height}` : `${info.width}x${info.height}`}, som ${info.audio ? 'sim' : 'NÃO'}, `
      + `${(done.last.bytes / 1024 ** 2).toFixed(1)} MB em ${done.last.elapsed.toFixed(0)} s, momento em ${marked.t.toFixed(1)} s`);

    const deadline = Date.now() + 20 * 60_000;
    let detail = null;
    for (;;) {
      detail = await ctx.api.request(`/api/lives/${live.id}`).then(json).then((r) => r.body, () => detail);
      const segsDone = detail && detail.segments.every((s) => s.state === 'closed' || s.state === 'discarded');
      const marksDone = detail && detail.marks.every((m) => m.status !== 'waiting');
      const videosDone = detail && detail.videos.length > 0
        && detail.videos.every((v) => ['ready', 'failed', 'cancelled'].includes(v.status));
      if (segsDone && marksDone && videosDone) break;
      check(Date.now() < deadline, `o pipeline não terminou: ${JSON.stringify(detail && detail.videos)}`);
      await delay(3000);
    }
    out.push(`partes: ${detail.segments.map((s) => `#${s.index} ${s.start.toFixed(0)}+${s.duration.toFixed(0)}s ${s.state}${s.error ? ` (${s.error})` : ''}`).join(' · ')}`);
    for (const v of detail.videos) {
      out.push(`vídeo ${v.id} (${v.kind}${v.kind === 'mark' ? ` ${v.mark}` : ` parte ${v.index}`}): ${v.status}`
        + `${v.error ? ` — ${v.error}` : ''}, ${v.clips} corte(s), ${v.clips_ready} renderizado(s)`);
    }
    check(detail.videos.every((v) => v.status === 'ready'), 'algum vídeo da gravação falhou no pipeline');
  } finally {
    // uma falha no meio deixa a gravacao ligada: ela e encerrada aqui, para a sessao nao ficar orfa no backend
    if (ctx.recorder.isActive()) {
      await ctx.recorder.stop('interrupted', 'O teste de fumaça falhou no meio da gravação.')
        .catch((err) => console.log(`[smoke] não foi possível parar a gravação depois da falha: ${err.message}`));
    }
    player.kill();
  }
  return out;
}

// ---------------------------------------------------------------- live real (opcional, demorado)
// CLIPADOR_SMOKE_LIVE_URL=<url> grava uma live que esta no ar AGORA, com o gravador de verdade, e espera o motor
// cortar tudo. Nada e baixado da plataforma: a pagina da live toca numa janela propria do programa e o gravador
// captura essa janela (imagem + som do computador), como o "Gravar live" do painel.
// Variaveis: CLIPADOR_SMOKE_LIVE_SECONDS (padrao 1500), CLIPADOR_SMOKE_LIVE_TITLE, CLIPADOR_SMOKE_LIVE_CHAT (canal
// da Twitch, chat ao vivo so leitura), CLIPADOR_SMOKE_LIVE_MARKS (segundos da gravacao em que o F8 e apertado, ex.
// "300,700,1100"), CLIPADOR_SMOKE_LIVE_STREAMER / _HANDLE / _PLATFORM (projeto), CLIPADOR_SMOKE_LIVE_PART_S (partes,
// padrao 300), CLIPADOR_SMOKE_LIVE_ACCEPT_CHAT (quantas sugestoes do chat aceitar, como "Cortar agora"; padrao 3),
// CLIPADOR_SMOKE_LIVE_MUTE (padrao 0: a saida de som do PC continua tocando; 1 deixa muda durante a captura),
// CLIPADOR_SMOKE_LIVE_PUBLISH_DELAY_H (espera para publicar do projeto, em horas; ex. 24 para o Gaules), CLIPADOR_SMOKE_LIVE_WAIT_MIN
// (espera maxima pelo motor depois de parar, padrao 90) e CLIPADOR_SMOKE_LIVE_REPORT (pasta do relatorio JSON,
// padrao <dados>/smoke-live). Use com CLIPADOR_SMOKE_DATA_DIR (pasta com o modelo de fala),
// CLIPADOR_SMOKE_SKIP_RECORDING=1 e CLIPADOR_SMOKE_TIMEOUT_S folgado. As outras verificacoes com login sao puladas.
const LIVE_PARTITION = 'clipador-smoke-live'; // sem "persist:": cookies e cache da plataforma somem ao sair

function liveConfig(dataDir) {
  const e = process.env;
  const url = String(e.CLIPADOR_SMOKE_LIVE_URL || '').trim();
  if (!url) return null;
  const parsed = new URL(url);
  check(parsed.protocol === 'https:', `CLIPADOR_SMOKE_LIVE_URL precisa ser https (${url})`);
  const host = parsed.hostname.replace(/^www\.|^m\./, '');
  const twitch = /(^|\.)twitch\.tv$/.test(host);
  const youtube = /(^|\.)youtube\.com$|^youtu\.be$/.test(host);
  const chat = String(e.CLIPADOR_SMOKE_LIVE_CHAT || '').trim().replace(/^[#@]/, '').toLowerCase();
  const fromUrl = twitch ? (parsed.searchParams.get('channel') || parsed.pathname.split('/').filter(Boolean)[0] || '') : '';
  const handle = String(e.CLIPADOR_SMOKE_LIVE_HANDLE || chat || fromUrl).trim();
  const streamer = String(e.CLIPADOR_SMOKE_LIVE_STREAMER || handle || 'Streamer').trim();
  const marks = String(e.CLIPADOR_SMOKE_LIVE_MARKS || '').split(',').map((v) => Number(v.trim()))
    .filter((v) => Number.isFinite(v) && v > 0).sort((a, b) => a - b);
  return {
    url,
    twitch,
    youtube,
    seconds: Math.max(60, Number(e.CLIPADOR_SMOKE_LIVE_SECONDS) || 1500),
    title: String(e.CLIPADOR_SMOKE_LIVE_TITLE || `Live de ${streamer}`).trim().slice(0, 200),
    chat,
    marks,
    streamer,
    handle,
    platform: e.CLIPADOR_SMOKE_LIVE_PLATFORM || (twitch ? 'twitch' : youtube ? 'youtube' : 'outra'),
    segmentSeconds: Math.min(1800, Math.max(120, Number(e.CLIPADOR_SMOKE_LIVE_PART_S) || 300)),
    acceptChat: Math.max(0, Number(e.CLIPADOR_SMOKE_LIVE_ACCEPT_CHAT ?? 3) || 0),
    // o som gravado e o do PC inteiro; por padrao a saida do usuario nao e silenciada
    mute: e.CLIPADOR_SMOKE_LIVE_MUTE === '1',
    publishDelayHours: Math.min(168, Math.max(0, Number(e.CLIPADOR_SMOKE_LIVE_PUBLISH_DELAY_H) || 0)),
    waitMin: Math.max(5, Number(e.CLIPADOR_SMOKE_LIVE_WAIT_MIN) || 90),
    reportDir: e.CLIPADOR_SMOKE_LIVE_REPORT || path.join(dataDir, 'smoke-live'),
  };
}

// O maior <video> da pagina: tocando ou nao, onde a imagem esta de fato (object-fit: contain) em fracoes da janela,
// e se ha anuncio na frente (YouTube: .ad-showing; Twitch: rotulo do anuncio).
const LIVE_PLAYER_PROBE = `(() => {
  const area = (v) => { const r = v.getBoundingClientRect(); return r.width * r.height; };
  const vids = [...document.querySelectorAll('video')].filter((v) => v.getBoundingClientRect().width > 160);
  const yt = document.querySelector('#movie_player');
  const ad = !!(yt && yt.classList.contains('ad-showing'))
    || !!document.querySelector('[data-a-target="video-ad-label"],[data-a-target="video-ad-countdown"],[data-test-selector="sad-overlay"]');
  if (!vids.length) return { state: 'sem vídeo', ad, title: document.title };
  const v = vids.sort((a, b) => area(b) - area(a))[0];
  const r = v.getBoundingClientRect();
  const W = innerWidth;
  const H = innerHeight;
  let x = r.left; let y = r.top; let w = r.width; let h = r.height;
  if (v.videoWidth && v.videoHeight) {
    const ar = v.videoWidth / v.videoHeight;
    if (w / h > ar) { const nw = h * ar; x += (w - nw) / 2; w = nw; } else { const nh = w / ar; y += (h - nh) / 2; h = nh; }
  }
  const x0 = Math.max(0, x); const y0 = Math.max(0, y); const x1 = Math.min(W, x + w); const y1 = Math.min(H, y + h);
  return { state: v.paused ? 'pausado' : 'tocando', t: v.currentTime, ready: v.readyState, muted: v.muted, volume: v.volume,
    vw: v.videoWidth, vh: v.videoHeight, rect: { x: x0 / W, y: y0 / H, w: (x1 - x0) / W, h: (y1 - y0) / H }, W, H, ad,
    title: document.title };
})()`;

// Telas de "conteudo para maiores"/"comecar a assistir" e som mudo: o que o espectador clicaria para assistir.
const LIVE_PLAYER_NUDGE = `(() => {
  const done = [];
  for (const sel of ['[data-a-target="content-classification-gate-overlay-start-watching-button"]',
    '[data-a-target="player-overlay-mature-accept"]', 'button.ytp-large-play-button']) {
    const b = document.querySelector(sel);
    if (b && b.offsetParent) { b.click(); done.push(sel); }
  }
  for (const v of document.querySelectorAll('video')) {
    if (v.muted) { v.muted = false; done.push('som ligado'); }
    if (v.volume < 1) v.volume = 1;
    if (v.paused && v.readyState >= 2) { v.play().catch(() => {}); done.push('play'); }
  }
  return done;
})()`;

function chromeUserAgent() {
  const { app } = require('electron');
  return app.userAgentFallback.replace(/\s(Electron|clipador-desktop|Clipador)\/\S+/gi, '');
}

function openLiveWindow(cfg, name) {
  const { BrowserWindow, session } = require('electron');
  const ses = session.fromPartition(LIVE_PARTITION);
  // pagina de terceiros: nenhuma permissao (camera, microfone, notificacoes...) e user agent de navegador comum
  ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDevicePermissionHandler(() => false);
  ses.setUserAgent(chromeUserAgent());
  // Login com o Google (One Tap / redirecionamento da Twitch) tomava a janela no lugar do player e a gravacao
  // capturava a tela "Faca login": nada de conta aqui, a live e assistida deslogada.
  ses.webRequest.onBeforeRequest({ urls: ['*://accounts.google.com/*', '*://*.google.com/gsi/*', '*://passport.twitch.tv/*'] },
    (details, callback) => callback({ cancel: details.resourceType === 'mainFrame' || details.resourceType === 'subFrame'
      || /\/gsi\//.test(details.url) }));
  // sem moldura: a captura da janela e exatamente a pagina (as fracoes da area da live batem com o player)
  const win = new BrowserWindow({
    width: 1280,
    height: 720,
    useContentSize: true,
    frame: false,
    show: false,
    title: name,
    backgroundColor: '#000000',
    webPreferences: {
      partition: LIVE_PARTITION,
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webviewTag: false,
      spellcheck: false,
      autoplayPolicy: 'no-user-gesture-required',
      backgroundThrottling: false,
    },
  });
  // o titulo fixo e o que o gravador procura para reconectar
  win.on('page-title-updated', (event) => event.preventDefault());
  // popups (login, anuncio) nunca abrem; a janela so sai da pagina da live se o teste mandar (loadURL)
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  const home = new URL(cfg.url);
  win.webContents.on('will-navigate', (event, target) => {
    let next = null;
    try { next = new URL(target); } catch { /* endereco invalido: bloqueia */ }
    if (!next || next.host !== home.host || next.pathname !== home.pathname) {
      event.preventDefault();
      win.blockedNavigations = [...(win.blockedNavigations || []), target].slice(-20);
    }
  });
  win.webContents.on('will-prevent-unload', (event) => event.preventDefault());
  win.showInactive();
  return win;
}

async function waitLivePlaying(win, cfg, log) {
  const wc = win.webContents;
  const deadline = Date.now() + 150_000;
  let last = null;
  let stableSince = 0;
  let prevT = -1;
  for (;;) {
    check(!win.isDestroyed(), 'a janela da live fechou antes de o player tocar');
    const nudged = await wc.executeJavaScript(LIVE_PLAYER_NUDGE, true).catch(() => []);
    if (nudged.length) log(`player: ${nudged.join(', ')}`);
    last = await wc.executeJavaScript(LIVE_PLAYER_PROBE, true).catch((err) => ({ state: `erro: ${err.message}` }));
    const advancing = last.state === 'tocando' && last.ready >= 3 && Number.isFinite(last.t) && last.t > prevT && prevT >= 0;
    prevT = Number.isFinite(last.t) ? last.t : -1;
    if (advancing && !last.ad && last.rect && last.rect.w > 0.2) {
      if (!stableSince) stableSince = Date.now();
      if (Date.now() - stableSince >= 6000) return last; // a pagina terminou de montar (o player nao muda mais de lugar)
    } else {
      stableSince = 0;
    }
    if (Date.now() > deadline) {
      if (advancing) return { ...last, note: 'ainda havia anúncio na frente do player' };
      throw new Error(`o player da live não começou a tocar em 150 s: ${JSON.stringify(last)}`);
    }
    await delay(1500);
  }
}

function liveCrop(probe) {
  const r = probe.rect;
  if (!r || (r.w > 0.98 && r.h > 0.98)) return null; // o player ocupa a janela toda
  const round = (v) => Math.round(v * 10_000) / 10_000;
  const x = Math.min(0.9, Math.max(0, r.x));
  const y = Math.min(0.9, Math.max(0, r.y));
  return { x: round(x), y: round(y), w: round(Math.min(1 - x, Math.max(0.1, r.w))), h: round(Math.min(1 - y, Math.max(0.1, r.h))) };
}

async function ensureLiveProject(ctx, cfg) {
  const list = await jsonOf(await ctx.api.request('/api/projects'));
  const found = Array.isArray(list.body) && list.body.find((p) => p.name === cfg.streamer);
  if (found) return found;
  // CLIPADOR_SMOKE_GTA6=1: o projeto nasce com o modelo "GTA 6 (cortes de live)" (frontend/src/pages/projects/templates.ts)
  const gta6 = process.env.CLIPADOR_SMOKE_GTA6 === '1' ? {
    game: 'GTA VI', niche: 'cortes de live de GTA 6', audience: 'fãs brasileiros de GTA', tone: 'zoeira, direto, CAIXA ALTA',
    prefs: {
      min_duration: 12, max_duration: 55, clips_per_hour: 8, priorities: ['reacao', 'engracado', 'fail', 'historia'],
      themes: 'streamer parando a gameplay para desabafar ou dar opinião forte (o que não gostou, bronca no chat), acidente, bug ou física absurda, aparição ou easter egg (personagem de outro GTA, sósia, Brasil no jogo), fail no último segundo, perrengue fora do jogo (perdeu o save, desligou o console), primeira vez de algo, expectativa vs realidade com o trailer, espanto com o realismo',
      avoid_words: ['cutscene sem reação', 'final da história', 'revelação da história', 'TV do jogo sem reação', 'rádio com música alta', 'strip club', 'nudez', 'massacre de NPC'],
      layout: 'auto', cam_height: 0.4, edit_style: 'cortes', title_style: 'cortes', bleep: 'start', publish_delay_hours: 0,
      glossary: [['gta seis', 'GTA 6'], ['gta 6', 'GTA 6'], ['jeison', 'Jason'], ['lúcia', 'Lucia'], ['vice city', 'Vice City'], ['leonida', 'Leonida']],
    },
    captions: { style: 'bold_pop', font: 'Anton', highlight: '#FFE45E', primary: '#FFFFFF', outline: '#000000', uppercase: true },
  } : null;
  const created = await jsonOf(await ctx.api.sendJson('POST', '/api/projects', {
    name: cfg.streamer,
    channel_name: cfg.handle,
    niche: gta6 ? gta6.niche : 'cortes de live',
    language: 'pt',
    ...(gta6 ? { game: gta6.game, audience: gta6.audience, tone: gta6.tone } : {}),
    prefs: { ...(gta6 ? gta6.prefs : {}), source_rights: 'third_party', ...(cfg.publishDelayHours ? { publish_delay_hours: cfg.publishDelayHours } : {}) },
    brand: { streamer: { name: cfg.streamer, handle: cfg.handle, platform: cfg.platform, official: false },
      ...(gta6 ? { captions: gta6.captions } : {}) },
  }));
  check(created.status === 200, `criar o projeto do streamer respondeu ${created.status}: ${JSON.stringify(created.body)}`);
  return created.body;
}

// Nivel do som gravado com a live muda por ~10 s (conta so os ultimos 4,5 s): o que sobra e de outro programa.
async function otherSoundProbe(rec, win) {
  const samples = [];
  win.webContents.setAudioMuted(true);
  try {
    const t0 = Date.now();
    while (Date.now() - t0 < 10_000) {
      await delay(500);
      const db = rec.state().health && rec.state().health.audioDb;
      if (Date.now() - t0 > 5500 && Number.isFinite(db)) samples.push(db); // o medidor segura o nivel anterior uns segundos
    }
  } finally {
    if (!win.isDestroyed()) win.webContents.setAudioMuted(false);
  }
  const max = samples.length ? Math.max(...samples) : null;
  return { maxDb: max, samples, otherSound: max !== null && max > -50 };
}

async function checkLiveUrl(ctx, cfg) {
  const fs = require('node:fs');
  const out = [];
  const rec = ctx.recorder;
  const report = {
    startedAt: new Date().toISOString(), url: cfg.url, title: cfg.title, streamer: cfg.streamer, platform: cfg.platform,
    chat: cfg.chat || null, plannedSeconds: cfg.seconds, plannedMarks: cfg.marks, partSeconds: cfg.segmentSeconds,
    log: [], marks: [], accepted: [], timeline: [], health: [], player: [], previews: [],
  };
  fs.mkdirSync(cfg.reportDir, { recursive: true });
  const stamp = () => new Date().toISOString();
  const note = (line) => {
    report.log.push(`${stamp()} ${line}`);
    console.log(`[smoke] live: ${line}`);
  };
  let reportFile = path.join(cfg.reportDir, `live-${Date.now()}.json`);
  const save = () => {
    try {
      fs.writeFileSync(reportFile, JSON.stringify(report, null, 2), 'utf8');
    } catch (err) {
      console.log(`[smoke] não foi possível gravar o relatório: ${err.message}`);
    }
  };
  const winName = `Clipador · live real · ${cfg.streamer}`;
  const win = openLiveWindow(cfg, winName);
  let sid = null;
  // estado anterior de cada parte, marca e video, para a linha do tempo do processamento
  const seen = new Map();
  const track = (detail) => {
    const now = Date.now();
    const push = (key, value, info) => {
      if (seen.get(key) === value) return;
      seen.set(key, value);
      report.timeline.push({ at: new Date(now).toISOString(), ms: now, key, value, ...info });
    };
    for (const s of detail.segments || []) push(`parte ${s.index}`, s.state, { start: s.start, duration: s.duration, error: s.error || undefined });
    for (const m of detail.marks || []) push(`marca ${m.n}`, m.status, { t: m.t, source: m.source, video_id: m.video_id, error: m.error || undefined });
    for (const v of detail.videos || []) {
      push(`vídeo ${v.id}`, `${v.status}/${v.stage}`, { kind: v.kind, index: v.index, mark: v.mark, clips: v.clips, error: v.error || undefined });
      push(`vídeo ${v.id} cortes prontos`, `${v.clips_ready}/${v.clips}`, {});
    }
    if (detail.chat) push('chat', `${detail.chat.status}`, { messages: detail.chat.messages, suggestions: detail.chat.suggestions });
  };
  const acceptSuggestions = async (detail) => {
    for (const m of detail.marks || []) {
      if (m.status !== 'suggested' || report.accepted.length >= cfg.acceptChat) continue;
      if (report.accepted.some((a) => a.n === m.n)) continue;
      const res = await jsonOf(await ctx.api.sendJson('POST', `/api/lives/${sid}/marks/${m.n}/accept`, {}));
      report.accepted.push({ n: m.n, t: m.t, wall: Date.now(), at: stamp(), status: res.status, reason: m.reason || m.label || '' });
      note(`sugestão do chat nº ${m.n} em ${m.t} s aceita (${res.status})`);
    }
  };
  try {
    await win.loadURL(cfg.url).catch((err) => note(`carregar a página: ${err.message}`));
    if (cfg.twitch) {
      // qualidade "Fonte" no player da Twitch (o padrao "auto" comeca baixo numa janela nova)
      await win.webContents.executeJavaScript(`try { localStorage.setItem('video-quality', '{"default":"chunked"}');
        localStorage.setItem('volume', '1'); localStorage.setItem('video-muted', '{"default":false}'); } catch (e) {} true`, true)
        .catch(() => null);
      await win.loadURL(cfg.url).catch((err) => note(`recarregar a página: ${err.message}`));
    }
    const playing = await waitLivePlaying(win, cfg, note);
    const crop = liveCrop(playing);
    report.player.push({ at: stamp(), phase: 'início', ...playing });
    note(`player tocando: ${playing.vw}x${playing.vh}, área ${JSON.stringify(playing.rect)} → recorte ${JSON.stringify(crop)}`
      + `${playing.note ? ` (${playing.note})` : ''}; página "${playing.title}"`);

    const project = await ensureLiveProject(ctx, cfg);
    report.project = { id: project.id, name: project.name };
    const created = await jsonOf(await ctx.api.sendJson('POST', '/api/lives', {
      project_id: project.id, title: cfg.title, source_label: winName, segment_seconds: cfg.segmentSeconds,
      capture: { crop, fps: 30 }, rights_confirmed: true, chat_channel: cfg.chat, chat_enabled: !!cfg.chat,
    }));
    check(created.status === 200, `criar a gravação respondeu ${created.status}: ${JSON.stringify(created.body)}`);
    sid = created.body.id;
    report.sessionId = sid;
    reportFile = path.join(cfg.reportDir, `sessao-${sid}.json`);
    const source = await waitFor(async () => (await rec.listSources()).find((s) => s.name === winName),
      'a janela da live aparecer na lista de fontes', 15_000, 300);
    const t0 = Date.now();
    report.recordStartWall = t0;
    report.recordStartAt = new Date(t0).toISOString();
    const started = await rec.start({ sessionId: sid, sourceId: source.id, sourceName: winName, title: cfg.title,
      segmentSeconds: cfg.segmentSeconds, overlapSeconds: created.body.overlap_seconds, quality: '1080p30',
      muteLocal: cfg.mute, crop });
    check(started.status === 'recording', `o gravador ficou em "${started.status}"`);
    await waitFor(() => rec.state().elapsed > 2 && rec.state().health && Number.isFinite(rec.state().health.audioDb),
      'a gravação da live andar com nível de som', 15_000);
    const info = rec.state();
    report.capture = { width: info.width, height: info.height, fps: info.fps, audio: info.audio, cropped: info.cropped,
      quality: info.quality, encoder: info.health && info.health.encoder, codec: info.health && info.health.codec };
    note(`gravando sessão ${sid}: ${info.width}x${info.height}${info.cropped ? ' (área da live)' : ''}, som ${info.audio ? 'sim' : 'NÃO'}, `
      + `codec ${info.health.codec} (${info.health.encoder}); partes de ${cfg.segmentSeconds} s, sobreposição ${created.body.overlap_seconds} s`);
    report.otherSoundStart = await otherSoundProbe(rec, win);
    note(`som com a live muda (início): ${report.otherSoundStart.maxDb} dBFS → ${report.otherSoundStart.otherSound ? 'HAVIA outro som tocando' : 'nenhum outro som'}`);

    const marks = [...cfg.marks];
    let lastHealth = 0;
    let lastPoll = 0;
    let lastPreview = 0;
    let noVideo = 0;
    const endAt = t0 + cfg.seconds * 1000;
    while (Date.now() < endAt - 8000) {
      check(rec.status === 'recording' || rec.status === 'reconnecting', `a gravação parou sozinha (${rec.status}): ${JSON.stringify(rec.last)}`);
      check(!win.isDestroyed(), 'a janela da live fechou no meio da gravação');
      // minimizada, a janela deixa de ser capturada (o gravador fica "reconectando" com imagem preta). Quem minimiza
      // e a pessoa usando o PC: o teste nao briga com ela, so registra quando e por quanto tempo ficou assim.
      if (win.isMinimized() !== !!report.minimizedSince) {
        const at = rec.state().elapsed;
        if (win.isMinimized()) {
          report.minimizedSince = at;
          note(`a janela da live foi minimizada em ${at.toFixed(0)} s (minimizada, ela não é capturada)`);
        } else {
          report.minimized = [...(report.minimized || []), { from: report.minimizedSince, to: at }];
          report.minimizedSince = null;
          note(`a janela da live voltou em ${at.toFixed(0)} s`);
        }
      }
      const elapsed = rec.state().elapsed;
      while (marks.length && elapsed >= marks[0]) {
        const at = marks.shift();
        const wall = Date.now();
        try {
          const m = await rec.markMoment({ preset: 'mark', source: 'key' });
          report.marks.push({ planned: at, t: m.t, n: m.n, state: m.state, merged: m.merged, wall, at: new Date(wall).toISOString() });
          note(`F8 em ${m.t.toFixed(1)} s → marca nº ${m.n} (${m.state}${m.merged ? ', juntada' : ''})`);
        } catch (err) {
          report.marks.push({ planned: at, error: err.message, wall });
          note(`F8 em ${at} s falhou: ${err.message}`);
        }
      }
      if (Date.now() - lastHealth >= 10_000) {
        lastHealth = Date.now();
        const s = rec.state();
        const probe = await win.webContents.executeJavaScript(LIVE_PLAYER_PROBE, true).catch(() => null);
        report.health.push({ at: stamp(), elapsed: s.elapsed, status: s.status, fps: s.health && s.health.fps,
          audioDb: s.health && s.health.audioDb, warnings: s.health ? s.health.warnings : [], bytes: s.bytes, segments: s.segments,
          player: probe && { state: probe.state, ad: probe.ad, rect: probe.rect, vw: probe.vw, vh: probe.vh, muted: probe.muted } });
        if (probe && probe.state !== 'tocando') await win.webContents.executeJavaScript(LIVE_PLAYER_NUDGE, true).catch(() => null);
        if ((win.blockedNavigations || []).length) {
          note(`a página tentou sair da live (bloqueado): ${win.blockedNavigations.join(' | ').slice(0, 300)}`);
          win.blockedNavigations = [];
        }
        // o player sumiu da pagina (erro, troca de pagina): recarrega a live, como o espectador faria
        noVideo = probe && probe.state === 'sem vídeo' ? noVideo + 1 : 0;
        if (noVideo >= 3) {
          noVideo = 0;
          report.reloads = (report.reloads || 0) + 1;
          note(`player sumiu da janela há ~30 s (página "${probe.title}"): recarregando a live`);
          await win.loadURL(cfg.url).catch((err) => note(`recarregar a página: ${err.message}`));
        }
      }
      // previa da area gravada: logo no inicio, aos ~30 s e ~60 s (confere que e a live) e depois a cada 5 min
      if (!lastPreview || Date.now() - lastPreview >= (report.previews.length < 3 ? 30_000 : 300_000)) {
        lastPreview = Date.now();
        const s = rec.state();
        if (s.preview && s.preview.startsWith('data:image/jpeg;base64,')) {
          const file = path.join(cfg.reportDir, `sessao-${sid}-previa-${Math.round(s.elapsed)}s.jpg`);
          fs.writeFileSync(file, Buffer.from(s.preview.split(',')[1], 'base64'));
          report.previews.push(file);
        }
      }
      if (Date.now() - lastPoll >= 5000) {
        lastPoll = Date.now();
        const detail = await liveOf(ctx, sid).catch(() => null);
        if (detail) {
          track(detail);
          if (cfg.acceptChat) await acceptSuggestions(detail).catch((err) => note(`aceitar sugestão: ${err.message}`));
        }
        save();
      }
      await delay(1000);
    }
    report.otherSoundEnd = await otherSoundProbe(rec, win);
    note(`som com a live muda (fim): ${report.otherSoundEnd.maxDb} dBFS → ${report.otherSoundEnd.otherSound ? 'HAVIA outro som tocando' : 'nenhum outro som'}`);
    const endProbe = await win.webContents.executeJavaScript(LIVE_PLAYER_PROBE, true).catch(() => null);
    if (endProbe) report.player.push({ at: stamp(), phase: 'fim', ...endProbe });
    const done = await rec.stop('stopped');
    report.recordStopWall = Date.now();
    report.recordStopAt = stamp();
    report.recorded = done.last;
    check(done.last && done.last.status === 'stopped', `a gravação não terminou direito: ${JSON.stringify(done.last)}`);
    if (!win.isDestroyed()) win.destroy();
    out.push(`live real: ${cfg.url} → sessão ${sid} (projeto "${project.name}"), ${(done.last.bytes / 1024 ** 2).toFixed(0)} MB em `
      + `${done.last.elapsed.toFixed(0)} s, ${done.last.segments} parte(s), ${done.last.marks} marca(s); captura `
      + `${report.capture.width}x${report.capture.height}${crop ? ` (área ${JSON.stringify(crop)})` : ''}`);
    out.push(`outro som no PC com a live muda: início ${report.otherSoundStart.maxDb} dBFS, fim ${report.otherSoundEnd.maxDb} dBFS`
      + ` → ${report.otherSoundStart.otherSound || report.otherSoundEnd.otherSound ? 'HAVIA outro som' : 'nenhum'}`);

    // o motor termina as partes, as marcas e os cortes (nada e cancelado)
    const deadline = Date.now() + cfg.waitMin * 60_000;
    let detail = null;
    for (;;) {
      detail = await liveOf(ctx, sid).catch(() => detail);
      if (detail) track(detail);
      const segsDone = detail && detail.segments.length > 0
        && detail.segments.every((s) => s.state === 'closed' || s.state === 'discarded');
      const marksDone = detail && detail.marks.every((m) => !['waiting'].includes(m.status));
      const videosDone = detail && detail.videos.length > 0
        && detail.videos.every((v) => ['ready', 'failed', 'cancelled'].includes(v.status));
      if (segsDone && marksDone && videosDone && detail.pending === 0) break;
      if (Date.now() > deadline) {
        note(`tempo esgotado esperando o motor (${cfg.waitMin} min)`);
        break;
      }
      save();
      await delay(5000);
    }
    report.doneWall = Date.now();
    report.doneAt = stamp();
    report.live = detail;
    const clips = await jsonOf(await ctx.api.request(`/api/lives/${sid}/clips`));
    report.clips = [];
    for (const c of Array.isArray(clips.body) ? clips.body : []) {
      const full = await jsonOf(await ctx.api.request(`/api/clips/${c.id}`)).catch(() => ({ body: null }));
      report.clips.push({ ...c, full: full.body });
    }
    save();
    out.push(`motor: ${detail.segments.map((s) => `#${s.index} ${s.start.toFixed(0)}+${s.duration.toFixed(0)}s ${s.state}`).join(' · ')}; `
      + `marcas ${detail.marks.map((m) => `nº ${m.n} ${m.source} ${m.status}`).join(', ') || 'nenhuma'}`);
    for (const v of detail.videos) {
      out.push(`vídeo ${v.id} (${v.kind}${v.kind === 'mark' ? ` ${v.mark}` : ` parte ${v.index}`}): ${v.status}`
        + `${v.error ? ` — ${v.error}` : ''}, ${v.clips} corte(s), ${v.clips_ready} renderizado(s)`);
    }
    out.push(`cortes: ${report.clips.length} (${report.clips.filter((c) => c.status === 'rendered').length} renderizados); `
      + `chat: ${detail.chat ? `${detail.chat.messages} mensagens, ${detail.chat.suggestions} sugestões, ${report.accepted.length} aceitas` : 'desligado'}; `
      + `relatório ${reportFile}; processamento terminou ${((report.doneWall - report.recordStopWall) / 60_000).toFixed(1)} min depois de parar`);
    check(detail.videos.length > 0 && detail.videos.every((v) => v.status === 'ready'),
      'algum vídeo da gravação falhou ou não terminou no pipeline');
  } finally {
    if (rec.isActive()) {
      await rec.stop('interrupted', 'O teste de fumaça falhou no meio da gravação da live.')
        .catch((err) => console.log(`[smoke] não foi possível parar a gravação depois da falha: ${err.message}`));
    }
    if (!win.isDestroyed()) win.destroy();
    save();
  }
  return out;
}

// CLIPADOR_SMOKE_LINK_URL=<link da live> grava uma live que esta no ar AGORA pelo modo "Link da live": o player da
// plataforma toca numa janela oculta e muda do Clipador e o gravador grava o <video> (nada e baixado; nenhum som
// sai no PC). A janela do painel fica oculta o tempo todo. Pede a gravacao pelo IPC do painel, como o "Gravar live",
// marca os momentos (F8) e espera o motor cortar tudo. Variaveis: CLIPADOR_SMOKE_LINK_SECONDS (padrao 300),
// CLIPADOR_SMOKE_LINK_MARKS (segundos em que o F8 e apertado, ex. "90,200"), CLIPADOR_SMOKE_LINK_CHAT (canal da
// Twitch para o chat; vazio = o motor tira do link; "0" desliga), CLIPADOR_SMOKE_LINK_TITLE, CLIPADOR_SMOKE_LINK_PART_S
// (partes, padrao 240), CLIPADOR_SMOKE_LINK_WAIT_MIN (espera pelo motor depois de parar, padrao 40) e
// CLIPADOR_SMOKE_LINK_REPORT (pasta do relatorio, padrao <dados>/smoke-link). Opcionais para exercitar a
// recuperacao: CLIPADOR_SMOKE_LINK_CRASH_AT=<s> derruba o processo do player nesse segundo (a gravacao tem de
// recarregar o player e continuar); CLIPADOR_SMOKE_LINK_END_AT=<s> simula o fim da live: troca o link por um canal
// fora do ar (CLIPADOR_SMOKE_LINK_END_URL, padrao twitch.tv/cellbit), derruba o player e encurta a espera de
// "fora do ar" para CLIPADOR_SMOKE_LINK_END_WAIT_S (padrao 45 s): a gravacao tem de terminar sozinha. Use com CLIPADOR_SMOKE_DATA_DIR (pasta
// com o modelo de fala), CLIPADOR_SMOKE_LOGIN, CLIPADOR_SMOKE_SKIP_RECORDING=1 e CLIPADOR_SMOKE_TIMEOUT_S folgado.
function linkConfig(dataDir) {
  const e = process.env;
  const raw = String(e.CLIPADOR_SMOKE_LINK_URL || '').trim();
  if (!raw) return null;
  const { parseLiveUrl } = require('./link-source');
  const link = parseLiveUrl(raw);
  const chatEnv = String(e.CLIPADOR_SMOKE_LINK_CHAT || '').trim().replace(/^[#@]/, '').toLowerCase();
  // link de video (watch?v=): o codigo do video nao e nome de streamer; CLIPADOR_SMOKE_LINK_STREAMER diz quem e
  const name = String(e.CLIPADOR_SMOKE_LINK_STREAMER || '').trim() || link.channel || link.handle || 'Streamer';
  return {
    link,
    url: link.url,
    seconds: Math.max(60, Number(e.CLIPADOR_SMOKE_LINK_SECONDS) || 300),
    marks: String(e.CLIPADOR_SMOKE_LINK_MARKS || '').split(',').map((v) => Number(v.trim()))
      .filter((v) => Number.isFinite(v) && v > 0).sort((a, b) => a - b),
    chat: chatEnv, // '' = o motor decide pelo link; '0' = sem chat
    title: String(e.CLIPADOR_SMOKE_LINK_TITLE || `Live de ${name} (link)`).trim().slice(0, 200),
    streamer: name.replace(/^@/, ''),
    handle: name.replace(/^@/, ''),
    platform: link.platform,
    publishDelayHours: 0,
    segmentSeconds: Math.min(1800, Math.max(240, Number(e.CLIPADOR_SMOKE_LINK_PART_S) || 240)),
    waitMin: Math.max(5, Number(e.CLIPADOR_SMOKE_LINK_WAIT_MIN) || 40),
    reportDir: e.CLIPADOR_SMOKE_LINK_REPORT || path.join(dataDir, 'smoke-link'),
    // CLIPADOR_SMOKE_LINK_UNTIL_END=1: grava a live inteira, ate ela acabar sozinha (sem limite de tempo)
    untilEnd: e.CLIPADOR_SMOKE_LINK_UNTIL_END === '1',
    quality: ['720p30', '1080p30'].includes(e.CLIPADOR_SMOKE_LINK_QUALITY) ? e.CLIPADOR_SMOKE_LINK_QUALITY : '1080p30',
    crashAt: Number(e.CLIPADOR_SMOKE_LINK_CRASH_AT) || 0,
    endAt: Number(e.CLIPADOR_SMOKE_LINK_END_AT) || 0,
    endUrl: String(e.CLIPADOR_SMOKE_LINK_END_URL || 'https://www.twitch.tv/cellbit'),
    endWaitS: Math.max(20, Number(e.CLIPADOR_SMOKE_LINK_END_WAIT_S) || 45),
  };
}

function streamInfo(file) {
  const { spawnSync } = require('node:child_process');
  const probe = spawnSync(ffTool('ffprobe'), ['-v', 'error', '-show_entries',
    'stream=codec_type,codec_name,width,height,avg_frame_rate,channels:format=duration', '-of', 'json', file],
  { encoding: 'utf8', windowsHide: true, timeout: 30_000 });
  try {
    return JSON.parse(probe.stdout);
  } catch {
    return null;
  }
}

// Volume medio (dB) de um arquivo, pelo FFmpeg (volumedetect).
function meanVolume(file) {
  const { spawnSync } = require('node:child_process');
  const run = spawnSync(ffTool('ffmpeg'), ['-hide_banner', '-nostats', '-i', file, '-vn', '-af', 'volumedetect', '-f', 'null', '-'],
    { encoding: 'utf8', windowsHide: true, timeout: 120_000 });
  const mean = /mean_volume:\s*(-?[\d.]+) dB/.exec(String(run.stderr || ''));
  const max = /max_volume:\s*(-?[\d.]+) dB/.exec(String(run.stderr || ''));
  return { mean: mean ? Number(mean[1]) : null, max: max ? Number(max[1]) : null };
}

async function checkLinkUrl(ctx, cfg) {
  const fs = require('node:fs');
  const out = [];
  const rec = ctx.recorder;
  const wc = ctx.win.webContents;
  const report = {
    startedAt: new Date().toISOString(), url: cfg.url, platform: cfg.platform, title: cfg.title,
    plannedSeconds: cfg.seconds, plannedMarks: cfg.marks, partSeconds: cfg.segmentSeconds,
    log: [], marks: [], samples: [], previews: [], timeline: [],
  };
  fs.mkdirSync(cfg.reportDir, { recursive: true });
  const stamp = () => new Date().toISOString();
  const note = (line) => {
    report.log.push(`${stamp()} ${line}`);
    console.log(`[smoke] link: ${line}`);
  };
  let reportFile = path.join(cfg.reportDir, `link-${Date.now()}.json`);
  const save = () => {
    try {
      fs.writeFileSync(reportFile, JSON.stringify(report, null, 2), 'utf8');
    } catch (err) {
      console.log(`[smoke] não foi possível gravar o relatório: ${err.message}`);
    }
  };
  const seen = new Map();
  const track = (detail) => {
    const push = (key, value, info) => {
      if (seen.get(key) === value) return;
      seen.set(key, value);
      report.timeline.push({ at: stamp(), key, value, ...info });
    };
    for (const s of detail.segments || []) push(`parte ${s.index}`, s.state, { start: s.start, duration: s.duration, error: s.error || undefined });
    for (const m of detail.marks || []) push(`marca ${m.n}`, m.status, { t: m.t, source: m.source, error: m.error || undefined });
    for (const v of detail.videos || []) {
      push(`vídeo ${v.id}`, `${v.status}/${v.stage}`, { kind: v.kind, error: v.error || undefined });
      push(`vídeo ${v.id} cortes prontos`, `${v.clips_ready}/${v.clips}`, {});
    }
    if (detail.chat) push('chat', `${detail.chat.status}`, { messages: detail.chat.messages, suggestions: detail.chat.suggestions });
  };
  let sid = null;
  try {
    const project = await ensureLiveProject(ctx, cfg);
    report.project = { id: project.id, name: project.name };
    const body = { project_id: project.id, title: cfg.title, source_kind: 'link', source_url: cfg.url,
      segment_seconds: cfg.segmentSeconds, rights_confirmed: true };
    if (cfg.chat === '0') body.chat_enabled = false;
    else if (cfg.chat) body.chat_channel = cfg.chat;
    const created = await jsonOf(await ctx.api.sendJson('POST', '/api/lives', body));
    check(created.status === 200, `criar a gravação respondeu ${created.status}: ${JSON.stringify(created.body)}`);
    sid = created.body.id;
    report.sessionId = sid;
    report.engine = { capture: created.body.capture, source_label: created.body.source_label, chat: created.body.chat };
    reportFile = path.join(cfg.reportDir, `sessao-${sid}.json`);
    const engineLink = created.body.capture && created.body.capture.kind === 'link';
    note(`sessão ${sid} criada: capture ${JSON.stringify(created.body.capture)}, rótulo "${created.body.source_label}", `
      + `chat ${created.body.chat ? `${created.body.chat.channel} (${created.body.chat.status})` : 'desligado'}`);

    // o painel fica oculto o tempo todo (o "app aberto" do usuario, sem precisar estar nele)
    if (ctx.win.isVisible()) ctx.win.hide();
    const t0 = Date.now();
    const started = await wc.executeJavaScript(`window.clipador.startRecording(${JSON.stringify({
      sessionId: sid, sourceUrl: cfg.url, sourceName: '', title: cfg.title, segmentSeconds: cfg.segmentSeconds,
      overlapSeconds: created.body.overlap_seconds, quality: cfg.quality })}).then((s) => s, (e) => ({ error: e.message }))`, true);
    report.startMs = Date.now() - t0;
    check(!started.error, `startRecording pelo link recusou: ${started.error}`);
    check(started.status === 'recording' && started.sourceKind === 'link',
      `o gravador ficou em "${started.status}" (${started.sourceKind})`);
    const player = rec.win;
    check(player && !player.isDestroyed(), 'a janela do player não existe');
    const prefs = player.webContents.getLastWebPreferences();
    check(prefs.sandbox === true && prefs.contextIsolation === true && prefs.nodeIntegration === false,
      'a janela do player não está isolada (sandbox, contextIsolation, sem Node)');
    check(player.webContents.session !== wc.session, 'o player usa a mesma sessão do painel');
    const exposed = await player.webContents.executeJavaScript(`({ keys: Object.keys(window).filter((k) => /gravador|clipador|ipc|electron|require/i.test(k)),
      req: typeof window.require, proc: typeof window.process })`, false).catch((err) => ({ error: err.message }));
    report.exposed = exposed;
    check(!exposed.error && exposed.keys.length === 0 && exposed.req === 'undefined' && exposed.proc === 'undefined',
      `o preload expôs algo à página da live: ${JSON.stringify(exposed)}`);
    note(`gravando em ${(report.startMs / 1000).toFixed(1)} s: ${started.width}x${started.height}, codec ${started.health.codec} `
      + `(${started.health.encoder}); player ${JSON.stringify(started.player)}; janela do player oculta=${!player.isVisible()} `
      + `muda=${player.webContents.isAudioMuted()}; painel oculto=${!ctx.win.isVisible()}`);

    // tempo de CPU acumulado de cada processo entre duas amostras / tempo passado = nucleos em uso
    let lastCpu = null;
    const electronUsage = () => {
      const metrics = require('electron').app.getAppMetrics();
      const now = Date.now();
      const total = metrics.reduce((t, m) => t + (m.cpu && Number.isFinite(m.cpu.cumulativeCPUUsage) ? m.cpu.cumulativeCPUUsage : 0), 0);
      const memMB = Math.round(metrics.reduce((t, m) => t + (m.memory ? m.memory.workingSetSize : 0), 0) / 1024);
      const prev = lastCpu;
      lastCpu = { at: now, total };
      const cpuCores = prev && total > 0 && now > prev.at ? Math.max(0, Math.round(((total - prev.total) / ((now - prev.at) / 1000)) * 100) / 100) : null;
      return { cpuCores, memMB };
    };
    const marks = [...cfg.marks];
    let lastPoll = 0;
    let lastPreview = 0;
    let crashed = null;
    let ending = null;
    const endAt = cfg.untilEnd ? Infinity : t0 + report.startMs + cfg.seconds * 1000;
    let lastElapsed = 0;
    while (Date.now() < endAt) {
      // live inteira: a gravacao para sozinha quando a live sai do ar (o gravador espera e confere antes)
      if (cfg.untilEnd && !ending && (rec.status === 'idle' || rec.status === 'stopping')) {
        ending = { at: lastElapsed, wall: Date.now(), natural: true };
        note(`a live saiu do ar em ${lastElapsed.toFixed(0)} s: a gravação está terminando sozinha`);
      }
      if (ending && rec.status === 'idle') break; // a live "terminou" e a gravacao parou sozinha
      if (ending && rec.status === 'stopping') {
        await delay(500);
        continue;
      }
      check(rec.status === 'recording' || rec.status === 'reconnecting', `a gravação parou sozinha (${rec.status}): ${JSON.stringify(rec.last)}`);
      const s = rec.state();
      lastElapsed = s.elapsed || lastElapsed;
      if (cfg.untilEnd && report.samples.length > 1800) report.samples.splice(0, report.samples.length - 1800);
      if (cfg.crashAt && !crashed && s.elapsed >= cfg.crashAt && rec.win && !rec.win.isDestroyed()) {
        crashed = { at: s.elapsed, wall: Date.now(), segments: s.segments };
        note(`derrubando o processo do player em ${s.elapsed.toFixed(0)} s`);
        rec.win.webContents.forcefullyCrashRenderer();
      }
      if (crashed && !crashed.back && s.status === 'recording' && Date.now() - crashed.wall > 3000) {
        crashed.back = s.elapsed;
        crashed.segmentsBack = s.segments;
        crashed.gapS = Math.round((Date.now() - crashed.wall) / 100) / 10;
        note(`gravação de volta em ${s.elapsed.toFixed(0)} s (${crashed.gapS} s depois da queda), trecho ${s.segments}`);
      }
      if (cfg.endAt && !ending && s.elapsed >= cfg.endAt && rec.win && !rec.win.isDestroyed()) {
        ending = { at: s.elapsed, wall: Date.now() };
        rec.limits.liveOfflineS = cfg.endWaitS;
        rec.run.source = rec._linkSource(cfg.endUrl);
        note(`simulando o fim da live em ${s.elapsed.toFixed(0)} s: o link passa a ser ${cfg.endUrl} (fora do ar) e o player cai; `
          + `espera de "fora do ar" encurtada para ${cfg.endWaitS} s`);
        rec.win.webContents.forcefullyCrashRenderer();
      }
      while (marks.length && s.elapsed >= marks[0]) {
        const at = marks.shift();
        try {
          const m = await rec.markMoment({ preset: 'mark', source: 'key' });
          report.marks.push({ planned: at, t: m.t, n: m.n, state: m.state, merged: m.merged });
          note(`F8 em ${m.t.toFixed(1)} s → marca nº ${m.n} (${m.state})`);
        } catch (err) {
          report.marks.push({ planned: at, error: err.message });
          note(`F8 em ${at} s falhou: ${err.message}`);
        }
      }
      const win = rec.win && !rec.win.isDestroyed() ? rec.win : null;
      report.samples.push({
        at: stamp(), elapsed: s.elapsed, status: s.status, player: s.player, fps: s.health && s.health.fps,
        audioDb: s.health && s.health.audioDb, warnings: s.health ? s.health.warnings : [], bytes: s.bytes, segments: s.segments,
        // prova de que nada toca no PC: o Chromium diz se a pagina esta tocando som
        audible: win ? win.webContents.isCurrentlyAudible() : null, muted: win ? win.webContents.isAudioMuted() : null,
        playerVisible: win ? win.isVisible() : null, panelVisible: ctx.win.isVisible(),
        // CPU (em nucleos) e memoria de todos os processos do Electron (painel, player, gravacao; o motor fica de fora)
        ...electronUsage(),
      });
      if (!lastPreview || Date.now() - lastPreview >= 60_000) {
        lastPreview = Date.now();
        if (s.preview && s.preview.startsWith('data:image/jpeg;base64,')) {
          const file = path.join(cfg.reportDir, `sessao-${sid}-previa-${Math.round(s.elapsed)}s.jpg`);
          fs.writeFileSync(file, Buffer.from(s.preview.split(',')[1], 'base64'));
          report.previews.push(file);
        }
      }
      if (Date.now() - lastPoll >= 10_000) {
        lastPoll = Date.now();
        const detail = await liveOf(ctx, sid).catch(() => null);
        if (detail) track(detail);
        note(`${s.elapsed.toFixed(0)} s: ${s.status}, player ${s.player && s.player.state} ${s.player && s.player.width}x`
          + `${s.player && s.player.height}, ${s.health && s.health.fps} qps, som ${s.health && s.health.audioDb} dBFS, `
          + `audível no PC=${win && !win.isDestroyed() ? win.webContents.isCurrentlyAudible() : '?'}${s.health && s.health.warnings.length ? `, avisos: ${s.health.warnings.join(' | ')}` : ''}`);
        save();
      }
      await delay(2000);
    }
    report.crash = crashed;
    if (cfg.crashAt) {
      check(crashed && crashed.back, `a gravação não voltou depois de o player cair: ${JSON.stringify(crashed)}`);
      out.push(`player derrubado em ${crashed.at.toFixed(0)} s: gravação de volta em ${crashed.back.toFixed(0)} s `
        + `(${crashed.gapS} s depois), de ${crashed.segments} para ${crashed.segmentsBack} trecho(s)`);
    }
    let stopped;
    if (ending) {
      check(rec.status === 'idle' && rec.last && rec.last.status === 'stopped' && /live terminou/.test(rec.last.message || ''),
        `a gravação não terminou sozinha com a live fora do ar: ${rec.status} ${JSON.stringify(rec.last)}`);
      stopped = { last: rec.last };
      ending.stoppedAfterS = Math.round((Date.now() - ending.wall) / 1000);
      report.ending = ending;
      out.push(`fim da live simulado em ${ending.at.toFixed(0)} s: a gravação terminou sozinha ${ending.stoppedAfterS} s depois `
        + `("${rec.last.message}")`);
    } else {
      stopped = await wc.executeJavaScript('window.clipador.stopRecording().then((s) => s, (e) => ({ error: e.message }))', true);
      check(!stopped.error && stopped.last && stopped.last.status === 'stopped', `parar respondeu ${JSON.stringify(stopped)}`);
    }
    report.recorded = stopped.last;
    const recSamples = report.samples.filter((x) => x.status === 'recording');
    const audibleCount = report.samples.filter((x) => x.audible === true).length;
    const loud = recSamples.filter((x) => Number.isFinite(x.audioDb) && x.audioDb > -50).length;
    const fpsList = recSamples.map((x) => x.fps).filter(Number.isFinite).sort((a, b) => a - b);
    const fpsMedian = fpsList.length ? fpsList[Math.floor(fpsList.length / 2)] : null;
    const median = (list) => {
      const sorted = list.filter(Number.isFinite).sort((a, b) => a - b);
      return sorted.length ? sorted[Math.floor(sorted.length / 2)] : null;
    };
    report.summary = { samples: report.samples.length, audibleCount, loudSamples: loud, fpsMedian,
      cpuCoresMedian: median(recSamples.map((x) => x.cpuCores)), memMBMedian: median(recSamples.map((x) => x.memMB)),
      playerEverVisible: report.samples.some((x) => x.playerVisible), panelEverVisible: report.samples.some((x) => x.panelVisible),
      states: [...new Set(report.samples.map((x) => x.player && x.player.state))] };
    out.push(`link: ${cfg.url} → sessão ${sid}, ${(stopped.last.bytes / 1024 ** 2).toFixed(0)} MB em ${stopped.last.elapsed.toFixed(0)} s, `
      + `${stopped.last.segments} parte(s), ${stopped.last.marks} marca(s); começou a gravar ${(report.startMs / 1000).toFixed(1)} s depois do pedido`);
    out.push(`sem som no PC: página audível em ${audibleCount} de ${report.samples.length} amostras (janela muda); `
      + `som gravado acima de -50 dBFS em ${loud} de ${recSamples.length}; ${fpsMedian} qps (mediana) da live; `
      + `player visível ${report.summary.playerEverVisible ? 'SIM' : 'nunca'}, painel visível ${report.summary.panelEverVisible ? 'SIM' : 'nunca'}; `
      + `estados do player: ${report.summary.states.join(', ')}; Electron inteiro (painel + player + gravação): `
      + `${report.summary.cpuCoresMedian} núcleo(s) de CPU e ${report.summary.memMBMedian} MB (medianas)`);
    // Som que sai de verdade: a pagina audivel com a janela sem mudo. Logo depois de pular um anuncio do YouTube o
    // <video> novo toca um instante antes de entrar no grafo da gravacao (visto em 20/11/2026, 1 de 895 amostras),
    // mas a janela continua muda e nada chega ao alto-falante.
    const heardCount = report.samples.filter((x) => x.audible === true && x.muted !== true).length;
    report.summary.heardCount = heardCount;
    check(heardCount === 0, `a página da live tocou som no PC (${heardCount} amostra(s) com a janela sem mudo)`);
    check(!report.summary.playerEverVisible, 'a janela do player apareceu');
    check(loud > 0, 'o som da live não chegou à gravação (sempre abaixo de -50 dBFS)');

    // o motor termina as partes, as marcas e os cortes
    const deadline = Date.now() + cfg.waitMin * 60_000;
    let detail = null;
    for (;;) {
      detail = await liveOf(ctx, sid).catch(() => detail);
      if (detail) track(detail);
      const segsDone = detail && detail.segments.length > 0
        && detail.segments.every((s) => s.state === 'closed' || s.state === 'discarded');
      const marksDone = detail && detail.marks.every((m) => m.status !== 'waiting');
      const videosDone = detail && detail.videos.length > 0
        && detail.videos.every((v) => ['ready', 'failed', 'cancelled'].includes(v.status));
      if (segsDone && marksDone && videosDone && !detail.pending) break;
      if (Date.now() > deadline) {
        note(`tempo esgotado esperando o motor (${cfg.waitMin} min)`);
        break;
      }
      save();
      await delay(5000);
    }
    report.live = detail;
    const clips = await jsonOf(await ctx.api.request(`/api/lives/${sid}/clips`));
    report.clips = Array.isArray(clips.body) ? clips.body : [];
    save();
    // Os arquivos de verdade: imagem e som de cada parte remontada pelo motor (ele apaga os trechos brutos depois
    // de remontar; os que ainda estiverem na pasta da live tambem entram).
    const folder = path.join(ctx.dataDir, 'lives', String(sid));
    const files = [];
    for (const v of ((detail && detail.videos) || []).filter((x) => x.kind === 'segment' && Number.isInteger(x.index))) {
      const name = `parte-${String(v.index + 1).padStart(4, '0')}.mkv`;
      const file = [path.join(ctx.dataDir, 'videos', String(v.id), name), path.join(folder, name)].find((f) => fs.existsSync(f));
      if (file) files.push({ name: `parte ${v.index}`, file });
    }
    if (fs.existsSync(folder)) {
      for (const n of fs.readdirSync(folder).filter((x) => /^seg-\d+\.(mkv|webm)$/.test(x)).sort()) {
        files.push({ name: n, file: path.join(folder, n) });
      }
    }
    report.files = files.map(({ name, file }) => ({ name, bytes: fs.statSync(file).size, info: streamInfo(file),
      volume: meanVolume(file) }));
    save();
    for (const f of report.files) {
      const streams = (f.info && f.info.streams) || [];
      const v = streams.find((x) => x.codec_type === 'video');
      const a = streams.find((x) => x.codec_type === 'audio');
      const secs = f.info && f.info.format ? Number(f.info.format.duration) : NaN;
      out.push(`${f.name}: ${(f.bytes / 1024 ** 2).toFixed(1)} MB${Number.isFinite(secs) ? `, ${secs.toFixed(0)} s` : ''}, `
        + `${v ? `${v.codec_name} ${v.width}x${v.height}` : 'SEM vídeo'}, `
        + `${a ? `${a.codec_name} ${a.channels} canais` : 'SEM som'}, volume médio ${f.volume.mean} dB (pico ${f.volume.max} dB)`);
    }
    try {
      const ads = fs.readFileSync(path.join(folder, 'ads.jsonl'), 'utf8').split(/\r?\n/).filter(Boolean).map((l) => JSON.parse(l));
      report.ads = ads;
      out.push(`anúncios anotados: ${ads.map((a) => `${a.start}–${a.end} s`).join(', ')}`);
    } catch { /* nenhum anuncio durante a gravacao */ }
    check(report.files.length > 0 && report.files.every((f) => {
      const streams = (f.info && f.info.streams) || [];
      return streams.some((x) => x.codec_type === 'video') && streams.some((x) => x.codec_type === 'audio')
        && Number.isFinite(f.volume.mean) && f.volume.mean > -60;
    }), `alguma parte saiu sem imagem ou sem som: ${JSON.stringify(report.files.map((f) => [f.name, f.volume]))}`);
    out.push(`motor: capture ${JSON.stringify(detail.capture || report.engine.capture)}${engineLink ? '' : ' (o motor NÃO guardou o modo link)'}; `
      + `partes ${detail.segments.map((s) => `#${s.index} ${s.start.toFixed(0)}+${s.duration.toFixed(0)}s ${s.state}`).join(' · ')}; `
      + `marcas ${detail.marks.map((m) => `nº ${m.n} ${m.source} ${m.status}`).join(', ') || 'nenhuma'}`);
    for (const v of detail.videos) {
      out.push(`vídeo ${v.id} (${v.kind}${v.kind === 'mark' ? ` ${v.mark}` : ` parte ${v.index}`}): ${v.status}`
        + `${v.error ? ` — ${v.error}` : ''}, ${v.clips} corte(s), ${v.clips_ready} renderizado(s)`);
    }
    out.push(`cortes: ${report.clips.length}; chat: ${detail.chat ? `${detail.chat.channel || ''} ${detail.chat.messages} mensagens, `
      + `${detail.chat.suggestions} sugestões` : 'desligado'}; relatório ${reportFile}`);
    check(detail.videos.length > 0 && detail.videos.every((v) => v.status === 'ready'),
      'algum vídeo da gravação falhou ou não terminou no pipeline');
  } finally {
    if (rec.isActive()) {
      await rec.stop('interrupted', 'O teste de fumaça falhou no meio da gravação pelo link.')
        .catch((err) => console.log(`[smoke] não foi possível parar a gravação depois da falha: ${err.message}`));
    }
    save();
  }
  return out;
}

async function runChecks(ctx) {
  const steps = [];
  const wc = ctx.win.webContents;
  const liveCfg = liveConfig(ctx.dataDir);
  const linkCfg = linkConfig(ctx.dataDir);

  // Qualquer recurso recusado pela politica de conteudo do backend (contrato, secao 4.5) aparece no console.
  const blocked = [];
  wc.on('console-message', (event) => {
    const message = String((event && event.message) || '');
    if (/Content Security Policy/i.test(message)) blocked.push(message.slice(0, 300));
  });

  const loaded = new URL(wc.getURL());
  check(loaded.origin === ctx.origin, `a janela carregou ${wc.getURL()}, fora da origem do app (${ctx.origin})`);
  steps.push(`página carregada de ${loaded.origin}${loaded.pathname}`);

  // Pedidos de fora da janela (sem o segredo desta abertura) sao recusados: o painel nao abre num navegador.
  // O fetch do Node nao passa pela sessao do Electron, entao faz o papel de "outro programa".
  const outsideApi = await fetch(`${ctx.origin}/api/auth/status`).then((r) => r.status).catch((e) => `erro: ${e.message}`);
  check(outsideApi === 403, `sem o segredo do programa, a API respondeu ${outsideApi} (esperado 403)`);
  const outsidePage = await fetch(`${ctx.origin}/`).then(async (r) => [r.status, await r.text()]).catch(() => [0, '']);
  check(outsidePage[0] === 403 && /Abra o Clipador/.test(outsidePage[1]),
    `o painel respondeu ${outsidePage[0]} a um pedido de fora do programa (esperado 403)`);
  const health = await fetch(`${ctx.origin}/api/health`).then((r) => r.status).catch(() => 0);
  check(health === 200, `a checagem de vida respondeu ${health} sem o segredo (deveria continuar aberta)`);
  steps.push('fora do programa: painel e API recusam (403); só a checagem de vida responde');

  // Links externos abrem numa janela do proprio programa, isolada do painel; enderecos locais e nao-http ficam de fora.
  check(ctx.openInViewer(`${ctx.origin}/`) === false, 'a janela interna aceitou o endereço do próprio backend');
  check(ctx.openInViewer('file:///C:/Windows/win.ini') === false, 'a janela interna aceitou um endereço file://');
  check(ctx.openInViewer('http://127.0.0.1:9/') === false, 'a janela interna aceitou um endereço desta máquina');
  check(ctx.viewerWindow() === null, 'um endereço recusado criou a janela interna');
  check(ctx.openInViewer('https://www.youtube.com/shorts/exemplo') === true, 'a janela interna recusou um endereço https');
  const viewer = ctx.viewerWindow();
  check(viewer && !viewer.isDestroyed(), 'a janela interna não foi criada');
  const viewerPrefs = viewer.webContents.getLastWebPreferences();
  check(viewer.webContents.session !== wc.session, 'a janela interna usa a mesma sessão do painel');
  check(viewerPrefs.sandbox === true && viewerPrefs.contextIsolation === true && viewerPrefs.nodeIntegration === false
    && !viewerPrefs.preload, 'a janela interna não está isolada (sandbox, contextIsolation, sem preload)');
  viewer.destroy();
  check(ctx.isOAuthHost('accounts.google.com') && ctx.isOAuthHost('www.facebook.com') && ctx.isOAuthHost('www.tiktok.com')
    && !ctx.isOAuthHost('www.youtube.com'), 'lista de endereços de autorização inesperada');
  steps.push('links externos: janela interna isolada; só a autorização de contas vai ao navegador padrão');

  const page = await wc.executeJavaScript(PAGE_PROBE, true);
  check(page && page.present, 'window.clipador não existe na página');
  check(page.isDesktop === true, `window.clipador.isDesktop é ${JSON.stringify(page.isDesktop)}, esperado true`);
  steps.push('window.clipador.isDesktop === true');
  check(page.version === ctx.version, `window.clipador.version é "${page.version}", esperado "${ctx.version}"`);
  const missing = API_METHODS.filter((name) => !page.keys.includes(name));
  check(!missing.length, `faltam métodos em window.clipador: ${missing.join(', ')}`);
  steps.push(`window.clipador com os ${API_METHODS.length} métodos do contrato, versão ${page.version}`);
  check(page.htmlClass, 'a classe is-desktop não foi aplicada ao <html>');
  steps.push('classe is-desktop no <html>');

  const state = page.state;
  check(state && state.port === ctx.port, `getState().port é ${state && state.port}, esperado ${ctx.port}`);
  check(samePath(state.dataDir, ctx.dataDir), `getState().dataDir é ${state.dataDir}, esperado ${ctx.dataDir}`);
  check(samePath(state.logsDir, path.join(ctx.dataDir, 'logs')), 'getState().logsDir fora da pasta de dados');
  check(samePath(state.envFile, path.join(ctx.dataDir, 'config.env')), 'getState().envFile fora da pasta de dados');
  check(typeof state.packaged === 'boolean' && typeof state.autoStart === 'boolean'
    && typeof state.closeToTray === 'boolean', 'getState() com campos booleanos ausentes');
  check(state.gpu && typeof state.gpu.installed === 'boolean' && typeof state.gpu.dir === 'string'
    && state.gpu.installing === false, 'getState().gpu incompleto');
  steps.push('getState() pelo IPC com o formato do contrato');

  check(page.memoryFilePath === '', 'getPathForFile deveria devolver "" para um arquivo criado em memória');
  check(page.unsubscribeType === 'function', 'onNavigate não devolveu a função de cancelamento');
  check(page.badPort && /1024/.test(page.badPort), `setPort(80) deveria ser recusado (resposta: ${page.badPort})`);
  check(page.badUrl, 'openExternal aceitou um endereço file://');
  check(page.badKind, 'openPath aceitou um tipo de pasta desconhecido');
  check(page.badFlag, 'setCloseToTray aceitou um valor que não é booleano');
  steps.push('argumentos inválidos recusados no processo principal');

  // Janela de abertura e de erro: os botoes dela ("Tentar de novo", "Trocar porta"...) dependem do IPC, que
  // so atende a propria pagina da janela. Aberta oculta, porque o teste nunca passa pela tela de erro.
  const splashWindow = ctx.openSplash();
  const splashView = await waitForPage(splashWindow.webContents,
    `window.splash ? window.splash.getState().then((s) => (s && s.view) || 'sem estado', (e) => 'erro: ' + e.message) : null`,
    'a janela de abertura carregar');
  ctx.closeSplash();
  check(splashView === 'loading', `a janela de abertura não conseguiu falar com o programa (${splashView})`);
  steps.push('janela de abertura: IPC atendido para a própria página');

  // Bandeja e notificacoes usam o fetch da sessao; sem login a API responde 401.
  const anonymous = await ctx.notifier.pollOnce();
  check(anonymous.status === 401 || anonymous.status === 200,
    `consulta de notificações pelo processo principal respondeu ${anonymous.status}`);

  // Cria o administrador na pasta temporaria para confirmar que o cookie de login acompanha as chamadas.
  // Com CLIPADOR_SMOKE_DATA_DIR (pasta de dados de teste ja existente) e CLIPADOR_SMOKE_LOGIN="usuario:senha",
  // entra com esse usuario em vez de criar um: serve para capturar telas com dados de verdade.
  const login = process.env.CLIPADOR_SMOKE_LOGIN || '';
  const [loginUser, ...loginRest] = login.split(':');
  const password = login ? loginRest.join(':') : crypto.randomBytes(18).toString('base64url');
  const authPath = login ? '/api/auth/login' : '/api/auth/setup';
  const authCall = (route) => wc.executeJavaScript(`fetch(${JSON.stringify(route)}, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: ${JSON.stringify(login ? loginUser : 'smoke')}, password: ${JSON.stringify(password)} }),
  }).then((r) => r.status).catch((e) => 'erro: ' + e.message)`, true);
  let setup = await authCall(authPath);
  // pasta de dados de teste nova (modo de live real): o usuario informado ainda nao existe e e criado com ela
  if (login && setup !== 200 && (process.env.CLIPADOR_SMOKE_LIVE_URL || process.env.CLIPADOR_SMOKE_LINK_URL)) {
    setup = await authCall('/api/auth/setup');
  }
  if (setup === 200 && linkCfg) {
    // modo link com uma live real: so o login importa; as outras verificacoes com login sao puladas
    steps.push(`login na pasta de dados ${ctx.dataDir}`);
    steps.push(...await checkLinkUrl(ctx, linkCfg));
    return { steps, title: page.title };
  }
  if (setup === 200 && liveCfg) {
    // modo de live real: so o login importa; as outras verificacoes com login sao puladas
    steps.push(`login na pasta de dados ${ctx.dataDir}`);
    steps.push(...await checkLiveUrl(ctx, liveCfg));
    return { steps, title: page.title };
  }
  if (setup === 200) {
    const logged = await ctx.notifier.pollOnce();
    check(logged.status === 200, `com login, a consulta de notificações respondeu ${logged.status} (o cookie não foi enviado?)`);
    steps.push('notificações consultadas com o cookie da janela (200)');

    // A bandeja le o interruptor da automacao; o teste o inverte e devolve como estava, para a pasta de dados
    // (CLIPADOR_SMOKE_DATA_DIR) servir para a execucao seguinte.
    await ctx.tray.refreshAutomation();
    const wasPaused = ctx.tray.isPaused();
    const stored = await ctx.api.request('/api/automation').then(async (r) => (r.status === 200 ? (await r.json()).paused : null));
    check(typeof wasPaused === 'boolean' && wasPaused === stored,
      `a bandeja não leu o estado da automação (bandeja: ${wasPaused}, backend: ${stored})`);
    let labels = [];
    let flipError = null;
    try {
      const flipped = await ctx.api.sendJson('PUT', '/api/automation', { paused: !wasPaused });
      check(flipped.status === 200, `${wasPaused ? 'retomar' : 'pausar'} a automação pelo processo principal respondeu ${flipped.status}`);
      await ctx.tray.refreshAutomation();
      check(ctx.tray.isPaused() === !wasPaused, `a bandeja não refletiu a automação ${wasPaused ? 'retomada' : 'pausada'}`);
      labels = ctx.tray.buildMenu().items.filter((item) => item.type !== 'separator').map((item) => item.label);
      const wanted = wasPaused ? 'Pausar automação' : 'Retomar automação';
      check(labels.includes(wanted), `menu da bandeja inesperado: ${labels.join(' | ')}`);
    } catch (err) {
      flipError = err;
    }
    // devolve o interruptor mesmo com a checagem acima falhando; a falha dela continua sendo o motivo relatado
    let restored;
    try {
      restored = await ctx.api.sendJson('PUT', '/api/automation', { paused: wasPaused });
    } catch (err) {
      if (!flipError) throw err;
      flipError.message += ` (e devolver a automação ao estado inicial também falhou: ${err.message})`;
    }
    if (flipError) throw flipError;
    check(restored.status === 200, `devolver a automação ao estado inicial respondeu ${restored.status}`);
    await ctx.tray.refreshAutomation();
    check(ctx.tray.isPaused() === wasPaused, 'a bandeja não refletiu a automação de volta ao estado inicial');
    steps.push(`bandeja: ${labels.join(' · ')} (automação ${wasPaused ? 'pausada' : 'ativa'} de volta ao fim)`);

    const probe = await wc.executeJavaScript(BACKEND_PROBE, true);
    const settings = probe.settings.body || {};
    check(probe.settings.status === 200, `GET /api/settings respondeu ${probe.settings.status}`);
    check(settings.desktop === true, 'o backend não está no modo desktop (CLIPADOR_DESKTOP não chegou)');
    check(settings.base_url === ctx.origin, `base_url do backend é ${settings.base_url}, esperado ${ctx.origin}`);
    check(settings.gpu && typeof settings.gpu.cuda_libs === 'boolean' && samePath(settings.gpu.gpu_dir, state.gpu.dir),
      `gpu.gpu_dir do backend é ${settings.gpu && settings.gpu.gpu_dir}, esperado ${state.gpu.dir}`);
    const form = probe.integrations.body || {};
    check(probe.integrations.status === 200, `GET /api/settings/integrations respondeu ${probe.integrations.status}`);
    check(samePath(form.env_file, state.envFile), `o backend grava as chaves em ${form.env_file}, esperado ${state.envFile}`);
    check(form.writable === true && Array.isArray(form.groups) && form.groups.length > 0,
      'o formulário de chaves veio sem grupos ou sem permissão de escrita');
    steps.push('backend no modo desktop, com base_url, config.env e pasta da GPU passados pelo Electron');
    check(probe.callback.status === 400 && probe.callback.contentType.startsWith('text/html'),
      `o retorno do OAuth respondeu ${probe.callback.status} (${probe.callback.contentType}), esperado uma página HTML`);
    steps.push('retorno do OAuth responde com página HTML, sem redirecionar');

    // Bandeja e avisos pedem uma rota. A pagina ainda mostra a tela de acesso (o login acima foi feito por
    // fora), entao quem navega e o preload; com o painel montado, quem atende e o proprio painel, sem recarregar.
    wc.send(NAVIGATE_CHANNEL, '/tarefas');
    await waitForPage(wc, `location.pathname === '/tarefas' && !!document.querySelector('.app > .titlebar')`,
      'o painel abrir em /tarefas a pedido do processo principal');
    await wc.executeJavaScript('window.__smokeSamePage = true', true);
    wc.send(NAVIGATE_CHANNEL, '/configuracoes');
    await waitForPage(wc, `location.pathname === '/configuracoes' && window.__smokeSamePage === true`,
      'o painel atender onNavigate sem recarregar a página');
    steps.push('onNavigate: /tarefas pelo preload e /configuracoes pelo painel, sem recarregar');

    const bar = await wc.executeJavaScript(TITLEBAR_PROBE, true);
    check(bar && Math.round(bar.height) === 40, `a barra de título tem ${bar && bar.height} px, esperado 40`);
    check(bar.region === 'drag', `a barra de título não é região de arrasto (app-region: "${bar.region}")`);
    await waitForPage(wc, `document.body.innerText.includes(${JSON.stringify(state.dataDir)})`,
      'a seção Programa mostrar a pasta de dados lida pelo IPC');
    steps.push('painel logado: barra de título de 40 px arrastável e seção Programa com o estado do app');

    // Ctrl+clique (ou Shift, ou o botao do meio) num link do painel pede uma nova aba. O programa nao tem
    // abas: o pedido vira troca de rota dentro do painel. Recarregar a pagina perderia um corte nao salvo.
    const linkPoint = await wc.executeJavaScript(SIDEBAR_LINK_PROBE('/tarefas'), true);
    check(linkPoint, 'o link Tarefas da coluna lateral não está visível');
    let moved = false;
    for (let attempt = 0; attempt < 8 && !moved; attempt += 1) {
      await delay(500); // a janela oculta pode ignorar um clique enviado cedo demais; o seguinte entra
      ctrlClick(wc, linkPoint);
      moved = await waitForPage(wc, `location.pathname === '/tarefas'`, 'a rota mudar', 2000).catch(() => false);
    }
    check(moved, 'o Ctrl+clique num link do painel não abriu a rota');
    check(await wc.executeJavaScript('window.__smokeSamePage === true', true),
      'o Ctrl+clique num link do painel recarregou a página (alterações não salvas seriam perdidas)');
    steps.push('Ctrl+clique num link do painel: troca de rota sem recarregar');

    // Prova de que a politica esta ativa e de que o registro acima enxerga os bloqueios: uma imagem de uma
    // origem que nao esta na lista tem de ser recusada (a recusa acontece antes de qualquer acesso a rede).
    await wc.executeJavaScript(`new Promise((resolve) => {
      const img = new Image();
      img.onload = img.onerror = () => resolve(true);
      img.src = 'https://bloqueado.invalid/x.png';
    })`, true);
    const refused = (message) => message.includes('bloqueado.invalid');
    for (let i = 0; i < 20 && !blocked.some(refused); i += 1) await delay(150);
    check(blocked.some(refused), 'a política de conteúdo não está ativa na janela: uma imagem de fora não foi recusada');
    const unexpected = blocked.filter((message) => !refused(message));
    check(!unexpected.length, `a política de conteúdo bloqueou recursos do painel: ${unexpected.join(' | ')}`);
    steps.push('política de conteúdo ativa, sem bloquear nenhum recurso do painel');

    if (process.env.CLIPADOR_SMOKE_SKIP_RECORDING !== '1') steps.push(...await checkRecording(ctx, wc));
    if (process.env.CLIPADOR_SMOKE_LONG_RECORD) steps.push(...await checkLongRecording(ctx, wc));
  } else {
    steps.push(`(aviso) não foi possível criar o usuário de teste (resposta ${setup}); checagem com login pulada`);
  }

  // Opcional: CLIPADOR_SMOKE_SHOTS=<pasta> grava capturas de algumas telas (para conferir o visual no Electron).
  const shotsDir = process.env.CLIPADOR_SMOKE_SHOTS;
  if (shotsDir && setup === 200) {
    const fs = require('node:fs');
    fs.mkdirSync(shotsDir, { recursive: true });
    ctx.win.setSize(1360, 860);
    ctx.win.showInactive(); // janela oculta nao e pintada no Windows
    const routes = (process.env.CLIPADOR_SMOKE_ROUTES || '/,/biblioteca,/configuracoes,/contas').split(',');
    let retried = 0;
    for (const route of routes) {
      // "rota|Botão A>Botão B": clica nesses botões (pelo texto) antes de capturar, para telas em diálogo
      const [target, clicks = ''] = route.trim().split('|');
      await wc.loadURL(ctx.origin + target);
      await new Promise((resolve) => setTimeout(resolve, 2500));
      // "@nome" roda um trecho de CLIPADOR_SMOKE_SCRIPTS (JSON { nome: código }) em vez de clicar
      const scripts = JSON.parse(process.env.CLIPADOR_SMOKE_SCRIPTS || '{}');
      for (const label of clicks.split('>').map((t) => t.trim()).filter(Boolean)) {
        if (label.startsWith('@')) {
          await wc.executeJavaScript(String(scripts[label.slice(1)] || ''), true);
          await new Promise((resolve) => setTimeout(resolve, 2500));
          continue;
        }
        await wc.executeJavaScript(`(() => {
          const want = ${JSON.stringify(label)};
          const all = [...document.querySelectorAll('button')].filter((b) => b.offsetParent && b.textContent.trim() === want);
          const btn = all[all.length - 1];
          if (btn) btn.click();
          return Boolean(btn);
        })()`, true);
        await new Promise((resolve) => setTimeout(resolve, 900));
      }
      const image = await capturePageRetrying(wc, (err, attempt) => {
        retried += 1;
        console.log(`[smoke] captura de ${target}: tentativa ${attempt} falhou (${err.message}); tentando de novo`);
      });
      const name = (route.trim().replace(/[^a-z0-9]+/gi, '_').replace(/^_|_$/g, '') || 'painel') + '.png';
      fs.writeFileSync(path.join(shotsDir, name), image.toPNG());
    }
    steps.push(`capturas gravadas em ${shotsDir}: ${routes.length}${retried ? ` (${retried} nova(s) tentativa(s) do compositor)` : ''}`);
  }

  return { steps, title: page.title };
}

module.exports = { runChecks };
