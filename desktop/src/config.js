'use strict';
// desktop-config.json em app.getPath("userData"): porta, pasta de dados, bandeja e posicao da janela.
// Um arquivo corrompido ou com valores estranhos nunca derruba o app: cada campo invalido volta ao padrao.

const fs = require('node:fs');
const path = require('node:path');
const log = require('./log');
const { defaultDataDir } = require('./paths');

const FILE_NAME = 'desktop-config.json';
const PORT_MIN = 1024;
const PORT_MAX = 65535;
const WINDOW_DEFAULT = Object.freeze({ width: 1360, height: 860, maximized: false });
const WINDOW_MIN = Object.freeze({ width: 1040, height: 680 });

let file = null;
let persist = true;
let data = defaults();

function defaults() {
  return {
    port: 8000,
    dataDir: defaultDataDir(),
    closeToTray: true,
    firstCloseHandled: false,
    // "Iniciar com o Windows" e ligado uma vez sozinho (sem o app aberto nada e postado); depois vale a escolha
    autoStartDefaulted: false,
    window: { ...WINDOW_DEFAULT },
  };
}

function isValidPort(value) {
  return Number.isInteger(value) && value >= PORT_MIN && value <= PORT_MAX;
}

function isValidDataDir(value) {
  return typeof value === 'string' && value.length > 2 && value.length <= 240 && !value.includes('\0')
    && path.isAbsolute(value);
}

function sanitizeWindow(raw) {
  const out = { ...WINDOW_DEFAULT };
  if (!raw || typeof raw !== 'object') return out;
  const int = (v) => (Number.isFinite(v) ? Math.round(v) : null);
  const width = int(raw.width);
  const height = int(raw.height);
  if (width !== null && width >= WINDOW_MIN.width && width <= 16384) out.width = width;
  if (height !== null && height >= WINDOW_MIN.height && height <= 16384) out.height = height;
  const x = int(raw.x);
  const y = int(raw.y);
  if (x !== null && y !== null && Math.abs(x) < 100000 && Math.abs(y) < 100000) {
    out.x = x;
    out.y = y;
  }
  out.maximized = raw.maximized === true;
  return out;
}

// Campo invalido volta ao valor de `base` (os padroes ao ler o arquivo; os valores atuais ao atualizar).
function sanitize(raw, base = defaults()) {
  const out = { ...base, window: { ...base.window } };
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return out;
  if (isValidPort(raw.port)) out.port = raw.port;
  if (isValidDataDir(raw.dataDir)) out.dataDir = path.normalize(raw.dataDir);
  if (typeof raw.closeToTray === 'boolean') out.closeToTray = raw.closeToTray;
  if (typeof raw.firstCloseHandled === 'boolean') out.firstCloseHandled = raw.firstCloseHandled;
  if (typeof raw.autoStartDefaulted === 'boolean') out.autoStartDefaulted = raw.autoStartDefaulted;
  out.window = sanitizeWindow(raw.window);
  return out;
}

// `overrides` vale so para esta execucao (teste de fumaca); com `persist: false` nada e gravado.
function init(userDataDir, options = {}) {
  file = path.join(userDataDir, FILE_NAME);
  persist = options.persist !== false;
  let raw = null;
  try {
    raw = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (err) {
    if (err.code !== 'ENOENT') {
      log.warn('desktop-config.json ilegivel; usando os valores padrao.', err.message);
      try {
        fs.renameSync(file, file + '.invalido');
      } catch { /* sem permissao para renomear: sera sobrescrito no proximo salvamento */ }
    }
  }
  data = sanitize({ ...sanitize(raw), ...(options.overrides || {}) });
  return get();
}

function get() {
  return { ...data, window: { ...data.window } };
}

function save() {
  if (!persist || !file) return;
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    const tmp = file + '.tmp';
    fs.writeFileSync(tmp, JSON.stringify(data, null, 2) + '\n', 'utf8');
    fs.renameSync(tmp, file);
  } catch (err) {
    log.warn('não foi possível salvar desktop-config.json:', err.message);
  }
}

function update(patch) {
  data = sanitize({ ...data, ...patch }, data);
  save();
  return get();
}

module.exports = { init, get, update, isValidPort, isValidDataDir, PORT_MIN, PORT_MAX, WINDOW_DEFAULT, WINDOW_MIN };
