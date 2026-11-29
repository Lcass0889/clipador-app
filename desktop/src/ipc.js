'use strict';
// Canais IPC. Cada metodo de window.clipador (contrato, secao 5) tem um canal proprio; os argumentos sao
// validados aqui, no processo principal, e o remetente precisa ser a janela certa na origem do app.
// A resposta e sempre { ok, value } ou { ok: false, error } para a mensagem chegar limpa ao painel.

const { ipcMain } = require('electron');
const log = require('./log');
const config = require('./config');
const { UserError } = require('./errors');
const { parseLiveUrl } = require('./link-source');

const GENERIC = 'Algo deu errado no aplicativo. Veja a pasta de logs para mais detalhes.';
const PATH_KINDS = new Set(['data', 'logs', 'exports', 'env', 'ready']);

function failure(channel, err) {
  if (err && err.userFacing) return { ok: false, error: err.message };
  log.error(`erro em ${channel}:`, err);
  return { ok: false, error: GENERIC };
}

function requireBoolean(value) {
  if (typeof value !== 'boolean') throw new UserError('Valor inválido: era esperado verdadeiro ou falso.');
  return value;
}

function requirePort(value) {
  if (!config.isValidPort(value)) {
    throw new UserError(`Escolha uma porta entre ${config.PORT_MIN} e ${config.PORT_MAX}.`);
  }
  return value;
}

function requireHttpUrl(value) {
  if (typeof value !== 'string' || value.length > 2048) throw new UserError('Endereço inválido.');
  let url;
  try {
    url = new URL(value);
  } catch {
    throw new UserError('Endereço inválido.');
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') {
    throw new UserError('Só é possível abrir endereços http ou https.');
  }
  return url.toString();
}

const QUALITIES = new Set(['720p30', '1080p30', '1080p60']);

function requireInt(value, min, max, what) {
  if (!Number.isInteger(value) || value < min || value > max) throw new UserError(`${what} inválido.`);
  return value;
}

// Pedido de gravacao vindo do painel: so os campos esperados, nos limites do backend (clipador/live.py).
// A fonte e uma tela ou janela (sourceId) ou o link da live (sourceUrl, modo link): exatamente uma das duas.
function requireRecording(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new UserError('Pedido de gravação inválido.');
  const { sessionId, sourceId, sourceUrl, sourceName, title, segmentSeconds, overlapSeconds, quality, crop } = value;
  const hasId = sourceId !== undefined && sourceId !== null && sourceId !== '';
  const hasUrl = sourceUrl !== undefined && sourceUrl !== null && sourceUrl !== '';
  if (hasId === hasUrl) throw new UserError('Escolha uma tela ou janela, ou cole o link da live (só um dos dois).');
  if (hasId) requireSourceId(sourceId);
  // o link e conferido e normalizado aqui (https, so Twitch, YouTube e Kick); o gravador confere de novo
  const link = hasUrl ? parseLiveUrl(sourceUrl) : null;
  if (link && crop != null) throw new UserError('Gravando pelo link da live não há área para escolher: a imagem já é só a live.');
  if (!QUALITIES.has(quality)) throw new UserError('Qualidade de gravação inválida.');
  const text = (v, max) => (typeof v === 'string' ? v.slice(0, max) : '');
  const segment = requireInt(segmentSeconds, 120, 1800, 'Tamanho do trecho');
  const overlap = requireInt(overlapSeconds, 30, 300, 'Sobreposição');
  // dois trechos sobrepostos no maximo: a sobreposicao tem de ser menor que meio trecho
  if (overlap >= segment / 2) throw new UserError('A sobreposição tem de ser menor que metade do trecho.');
  return {
    sessionId: requireInt(sessionId, 1, 2 ** 31, 'Número da gravação'),
    ...(link ? { sourceUrl: link.url } : { sourceId }),
    sourceName: text(sourceName, 300),
    title: text(title, 200),
    segmentSeconds: segment,
    overlapSeconds: overlap,
    quality,
    crop: link || crop == null ? null : requireCrop(crop),
  };
}

const MARK_PRESETS = new Set(['mark', 'short', 'long']);

// Marca pedida pelo painel: so o tipo (pre/pos definidos no gravador) e um rotulo curto.
function requireMarkOptions(value) {
  if (value == null) return {};
  if (typeof value !== 'object' || Array.isArray(value)) throw new UserError('Pedido de marca inválido.');
  const out = {};
  if (value.preset !== undefined) {
    if (!MARK_PRESETS.has(value.preset)) throw new UserError('Tipo de marca desconhecido.');
    out.preset = value.preset;
  }
  if (value.label !== undefined && value.label !== null) {
    if (typeof value.label !== 'string') throw new UserError('Rótulo da marca inválido.');
    out.label = value.label.replace(/\s+/g, ' ').trim().slice(0, 80);
  }
  return out;
}

// Area da live dentro da fonte, em fracoes da imagem; pelo menos 10% de cada lado.
function requireCrop(value) {
  const ok = value && typeof value === 'object' && ['x', 'y', 'w', 'h'].every((k) => Number.isFinite(value[k]));
  if (!ok) throw new UserError('Área da live inválida.');
  const { x, y, w, h } = value;
  if (x < 0 || y < 0 || w < 0.1 || h < 0.1 || x + w > 1.001 || y + h > 1.001) throw new UserError('Área da live inválida.');
  return { x, y, w: Math.min(w, 1 - x), h: Math.min(h, 1 - y) };
}

function requireSourceId(value) {
  if (typeof value !== 'string' || !/^(screen|window):[\w:.-]{1,180}$/.test(value)) {
    throw new UserError('Escolha uma tela ou janela para gravar.');
  }
  return value;
}

function register(channel, arity, isTrusted, handler) {
  ipcMain.handle(channel, async (event, ...args) => {
    try {
      if (!isTrusted(event)) throw new UserError('Pedido recusado.');
      if (args.length !== arity) throw new UserError('Pedido inválido.');
      return { ok: true, value: await handler(...args) };
    } catch (err) {
      return failure(channel, err);
    }
  });
}

// app: as operacoes de verdade, implementadas em main.js.
function registerPanelIpc(app) {
  const on = (channel, arity, handler) => register(channel, arity, app.isTrustedPanel, handler);

  on('clipador:get-state', 0, () => app.getState());
  on('clipador:set-auto-start', 1, (enabled) => app.setAutoStart(requireBoolean(enabled)));
  on('clipador:set-close-to-tray', 1, (enabled) => app.setCloseToTray(requireBoolean(enabled)));
  on('clipador:choose-data-dir', 0, () => app.chooseDataDir());
  on('clipador:set-port', 1, (port) => app.setPort(requirePort(port)));
  on('clipador:open-path', 1, (kind) => {
    if (typeof kind !== 'string' || !PATH_KINDS.has(kind)) throw new UserError('Pasta desconhecida.');
    return app.openPath(kind);
  });
  on('clipador:open-external', 1, (url) => app.openExternal(requireHttpUrl(url)));
  on('clipador:pick-video-files', 0, () => app.pickVideoFiles());
  on('clipador:restart-backend', 0, () => app.restartBackend());
  on('clipador:install-gpu-pack', 0, () => app.installGpuPack());
  on('clipador:list-capture-sources', 0, () => app.listCaptureSources());
  on('clipador:capture-preview', 1, (sourceId) => app.capturePreview(requireSourceId(sourceId)));
  on('clipador:start-recording', 1, (opts) => app.startRecording(requireRecording(opts)));
  on('clipador:stop-recording', 0, () => app.stopRecording());
  on('clipador:resume-recording', 1, (opts) => app.resumeRecording(requireRecording(opts)));
  on('clipador:mark-moment', 1, (opts) => app.markMoment(requireMarkOptions(opts)));
  on('clipador:undo-mark', 0, () => app.undoMark());
  on('clipador:get-recording', 0, () => app.getRecording());
}

// Janela de abertura e de erro.
function registerSplashIpc(app) {
  const on = (channel, arity, handler) => register(channel, arity, app.isTrustedSplash, handler);

  on('splash:get-state', 0, () => app.getSplashState());
  on('splash:retry', 0, () => app.retryStart());
  on('splash:open-logs', 0, () => app.openPath('logs'));
  on('splash:set-port', 1, (port) => app.setPortFromSplash(requirePort(port)));
  on('splash:choose-data-dir', 0, () => app.chooseDataDirFromSplash());
  on('splash:quit', 0, () => app.quit());
}

module.exports = { registerPanelIpc, registerSplashIpc };
