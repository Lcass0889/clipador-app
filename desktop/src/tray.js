'use strict';
// Bandeja do Windows (contrato, secao 8):
// Abrir · Pausar/retomar automacao · Abrir pasta de dados · Iniciar com o Windows · Sair.
// Durante a gravacao de live (gravacao-contrato-v2, secao 4): icone por estado (vermelho gravando, amarelo com
// aviso, cinza encerrando), dica com tempo e momentos, marcar com os tres tipos, desfazer e parar com confirmacao.

const { Menu, Tray, dialog, nativeImage } = require('electron');
const log = require('./log');
const { recordingIcons, iconVariant } = require('./icons');

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const TOOLTIP_MAX = 127; // limite do Windows
// Marcar e rotular de uma vez (os mesmos botoes da tela de gravacao); `shortcut` e o nome do atalho global, se houver.
const QUICK_LABELS = Object.freeze([
  { text: 'Primeira vez' }, { text: 'Bug', shortcut: 'bug' }, { text: 'Polícia', shortcut: 'police' },
  { text: 'Reação' }, { text: 'Engraçado' }, { text: 'Desabafo' }, { text: 'Aparição' },
]);

function clock(seconds) {
  const t = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const s = String(t % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

// ctx: { iconPath, api, showWindow(), openDataDir(), getAutoStart(), setAutoStart(bool), quit(), notify({title, body}),
//        recording: { open(), mark(preset, label?), undo(), stop() }, onIcon(variant) }
function createTray(ctx) {
  const icons = (() => {
    try {
      return recordingIcons(ctx.iconPath);
    } catch (err) {
      log.warn('ícones da gravação indisponíveis:', err.message);
      const base = nativeImage.createFromPath(ctx.iconPath);
      return { tray: { idle: base, recording: base, warning: base, stopping: base, flash: base }, overlay: {} };
    }
  })();
  const tray = new Tray(icons.tray.idle);
  tray.setToolTip('Clipador');

  // null = ainda nao sabemos (backend fora do ar ou sem login): o item fica desabilitado.
  let paused = null;
  let recording = { status: 'idle' }; // estado do gravador de live (recorder.js)
  let variant = 'idle'; // icone mostrado agora
  let flashTimer = null;
  let flashing = false;
  let confirming = false;

  function showIcon(name) {
    if (tray.isDestroyed()) return;
    const image = icons.tray[name] || icons.tray.idle;
    tray.setImage(image);
    variant = name;
    if (ctx.onIcon) ctx.onIcon(name, icons.overlay[name] || null);
  }

  function tooltip() {
    const r = recording;
    if (r.status === 'idle') return 'Clipador';
    if (r.status === 'starting') return 'Clipador · começando a gravar…';
    if (r.status === 'stopping') return 'Clipador · encerrando a gravação…';
    const marks = Number(r.marks) || 0;
    const parts = [
      r.status === 'reconnecting' ? 'Reconectando' : 'Gravando',
      r.title ? `${r.title}`.slice(0, 50) : 'a live',
    ];
    let text = `${parts[0]} ${parts[1]} · ${clock(r.elapsed)} · ${marks} ${marks === 1 ? 'momento' : 'momentos'}`;
    const warnings = r.health && Array.isArray(r.health.warnings) ? r.health.warnings : [];
    if (warnings.length) text += `\n⚠ ${warnings[0]}`;
    return text.length > TOOLTIP_MAX ? text.slice(0, TOOLTIP_MAX - 1) + '…' : text;
  }

  function setRecording(state) {
    recording = state || { status: 'idle' };
    if (tray.isDestroyed()) return;
    if (recording.status === 'idle' && flashing) {
      // a gravacao acabou no meio da piscada: volta direto ao icone normal
      clearTimeout(flashTimer);
      flashing = false;
    }
    tray.setToolTip(tooltip());
    const next = iconVariant(recording);
    if (!flashing && next !== variant) showIcon(next);
  }

  // A marca entrou: o icone pisca em verde (com a tela inteira na captura, e a unica confirmacao).
  function flash() {
    if (tray.isDestroyed() || recording.status === 'idle') return;
    clearTimeout(flashTimer);
    flashing = true;
    let step = 0;
    const blink = () => {
      if (tray.isDestroyed()) return;
      if (step >= 6) {
        flashing = false;
        showIcon(iconVariant(recording));
        return;
      }
      showIcon(step % 2 === 0 ? 'flash' : iconVariant(recording));
      step += 1;
      flashTimer = setTimeout(blink, 250);
    };
    blink();
  }

  // Parar pela bandeja pede confirmacao (o foco fica em "Continuar gravando").
  async function confirmStop() {
    if (confirming) return false;
    confirming = true;
    try {
      const { response } = await dialog.showMessageBox({
        type: 'warning',
        title: 'Clipador',
        message: 'Parar a gravação da live?',
        detail: `${recording.title ? `"${recording.title}" · ` : ''}${clock(recording.elapsed)} gravados. `
          + 'O que já foi gravado continua sendo cortado.',
        buttons: ['Continuar gravando', 'Parar gravação'],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      });
      if (response !== 1) return false;
      ctx.recording.stop();
      return true;
    } finally {
      confirming = false;
    }
  }

  function recordingItems() {
    if (recording.status === 'idle' || !ctx.recording) return [];
    const live = recording.status === 'recording';
    const canMark = live || recording.status === 'reconnecting'; // o lance de antes da queda ja foi gravado
    const keys = recording.shortcuts || {};
    const key = (name) => (keys[name] ? `\t${keys[name]}` : '');
    let head = 'Encerrando a gravação…';
    if (recording.status === 'starting') head = 'Começando a gravar…';
    else if (live) head = `● Gravando${recording.title ? `: ${recording.title}` : ' a live'} · ${clock(recording.elapsed)}`;
    else if (recording.status === 'reconnecting') {
      const attempt = recording.reconnect && recording.reconnect.attempt;
      head = `Reconectando a captura…${attempt ? ` (tentativa ${attempt})` : ''}`;
    }
    const items = [{ label: head, click: () => ctx.recording.open() }];
    const warnings = recording.health && Array.isArray(recording.health.warnings) ? recording.health.warnings : [];
    if (warnings.length) items.push({ label: `⚠ ${warnings[0]}`.slice(0, 120), enabled: false });
    items.push(
      { type: 'separator' },
      { label: `Marcar momento (1 min antes)${key('mark')}`, enabled: canMark, click: () => ctx.recording.mark('mark') },
      { label: `Marcar lance curto (30 s antes)${key('short')}`, enabled: canMark, click: () => ctx.recording.mark('short') },
      { label: `Marcar lance longo (3 min antes)${key('long')}`, enabled: canMark, click: () => ctx.recording.mark('long') },
      {
        // marcar e rotular de uma vez: o rotulo vai para a marca e chega ao Claude como dica do lance
        label: 'Marcar com rótulo',
        enabled: canMark,
        submenu: QUICK_LABELS.map(({ text, shortcut }) => ({
          label: `${text}${shortcut ? key(shortcut) : ''}`,
          enabled: canMark,
          click: () => ctx.recording.mark('mark', text),
        })),
      },
      { label: `Desfazer última marca${key('undo')}`, enabled: recording.canUndo === true, click: () => ctx.recording.undo() },
      { type: 'separator' },
      { label: 'Parar gravação…', enabled: live || recording.status === 'reconnecting',
        click: () => { confirmStop().catch((err) => log.warn('confirmar parada:', err.message)); } },
      { type: 'separator' },
    );
    return items;
  }

  async function refreshAutomation() {
    try {
      // rota leve, propria para a bandeja (/api/settings testa NVENC e GPU e pode demorar na primeira vez)
      const res = await ctx.api.request('/api/automation');
      paused = res.status === 200 ? (await res.json()).paused === true : null;
    } catch {
      paused = null;
    }
  }

  async function toggleAutomation() {
    const target = paused !== true;
    try {
      const res = await ctx.api.sendJson('PUT', '/api/automation', { paused: target });
      if (res.status === 401) {
        paused = null;
        ctx.showWindow();
        return;
      }
      if (res.status !== 200) throw new Error(`HTTP ${res.status}`);
      paused = target;
      ctx.notify(target
        ? { title: 'Automação pausada', body: 'Nada será publicado até você retomar.' }
        : { title: 'Automação retomada', body: 'As publicações agendadas voltam a sair nos horários marcados.' });
    } catch (err) {
      log.warn('não foi possível alterar a automação pela bandeja:', err.message);
      ctx.notify({ title: 'Não foi possível alterar a automação', body: 'Abra o Clipador e tente de novo.' });
    }
  }

  function buildMenu() {
    return Menu.buildFromTemplate([
      ...recordingItems(),
      { label: 'Abrir o Clipador', click: () => ctx.showWindow() },
      { type: 'separator' },
      {
        label: paused === true ? 'Retomar automação' : 'Pausar automação',
        enabled: paused !== null,
        click: () => { toggleAutomation(); },
      },
      { label: 'Abrir pasta de dados', click: () => ctx.openDataDir() },
      {
        label: 'Iniciar com o Windows',
        type: 'checkbox',
        checked: ctx.getAutoStart(),
        click: (item) => ctx.setAutoStart(item.checked),
      },
      { type: 'separator' },
      { label: 'Sair', click: () => ctx.quit() },
    ]);
  }

  tray.on('click', () => ctx.showWindow());
  tray.on('double-click', () => ctx.showWindow());
  // O menu e montado na hora do clique para refletir o estado atual da automacao.
  tray.on('right-click', async () => {
    await Promise.race([refreshAutomation(), delay(300)]);
    if (!tray.isDestroyed()) tray.popUpContextMenu(buildMenu());
  });

  return {
    refreshAutomation,
    buildMenu,
    setRecording,
    flash,
    confirmStop,
    iconState: () => variant,
    tooltip: () => tooltip(),
    isPaused: () => paused,
    destroy: () => {
      clearTimeout(flashTimer);
      if (!tray.isDestroyed()) tray.destroy();
    },
  };
}

module.exports = { createTray };
