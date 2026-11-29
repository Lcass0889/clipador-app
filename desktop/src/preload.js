'use strict';
// Preload da janela principal: expoe window.clipador (contrato, secao 5).
// Roda isolado (contextIsolation + sandbox), por isso e um arquivo unico, sem require de arquivos locais.
// O ipcRenderer nunca e exposto: cada metodo fala com um canal fixo e o processo principal valida tudo.

const { contextBridge, ipcRenderer, webUtils } = require('electron');

// Classe is-desktop no <html> antes do primeiro quadro (o painel reserva a faixa da barra de titulo).
(function markDesktop() {
  const apply = () => {
    const root = document.documentElement;
    if (!root) return false;
    root.classList.add('is-desktop');
    return true;
  };
  if (apply()) return;
  const observer = new MutationObserver(() => {
    if (apply()) observer.disconnect();
  });
  observer.observe(document, { childList: true });
  document.addEventListener('DOMContentLoaded', () => {
    apply();
    observer.disconnect();
  }, { once: true });
})();

function argument(name) {
  const prefix = `--${name}=`;
  const hit = process.argv.find((arg) => typeof arg === 'string' && arg.startsWith(prefix));
  return hit ? hit.slice(prefix.length) : '';
}

async function call(channel, ...args) {
  const reply = await ipcRenderer.invoke(channel, ...args);
  if (reply && reply.ok) return reply.value;
  throw new Error((reply && reply.error) || 'O aplicativo não respondeu.');
}

// Assinatura de um canal de eventos (so textos). Devolve a funcao que cancela a assinatura.
function eventChannel(channel, whenNobodyListens) {
  const callbacks = new Set();
  ipcRenderer.on(channel, (_event, value) => {
    if (typeof value !== 'string') return;
    if (!callbacks.size) {
      if (whenNobodyListens) whenNobodyListens(value);
      return;
    }
    for (const callback of [...callbacks]) {
      try {
        callback(value);
      } catch (err) {
        console.error(err);
      }
    }
  });
  return (callback) => {
    if (typeof callback !== 'function') return () => {};
    callbacks.add(callback);
    return () => {
      callbacks.delete(callback);
    };
  };
}

// So o painel servido pelo backend local recebe a API.
const isPanel = location.protocol === 'http:' && (location.hostname === 'localhost' || location.hostname === '127.0.0.1');

if (isPanel) {
  const onGpuProgress = eventChannel('clipador:gpu-progress');
  const onRecording = eventChannel('clipador:recording');
  // Se o painel ainda nao assinou onNavigate, navega do jeito simples (o backend serve o painel em qualquer rota).
  const onNavigate = eventChannel('clipador:navigate', (route) => {
    if (/^\/(?!\/)/.test(route)) location.assign(route);
  });

  contextBridge.exposeInMainWorld('clipador', {
    isDesktop: true,
    version: argument('clipador-version'),
    getState: () => call('clipador:get-state'),
    setAutoStart: (enabled) => call('clipador:set-auto-start', enabled),
    setCloseToTray: (enabled) => call('clipador:set-close-to-tray', enabled),
    chooseDataDir: () => call('clipador:choose-data-dir'),
    setPort: (port) => call('clipador:set-port', port),
    openPath: (kind) => call('clipador:open-path', kind),
    openExternal: (url) => call('clipador:open-external', url),
    pickVideoFiles: () => call('clipador:pick-video-files'),
    getPathForFile: (file) => {
      try {
        return webUtils.getPathForFile(file) || '';
      } catch {
        return '';
      }
    },
    restartBackend: () => call('clipador:restart-backend'),
    installGpuPack: () => call('clipador:install-gpu-pack'),
    onGpuProgress: (callback) => onGpuProgress(callback),
    onNavigate: (callback) => onNavigate(callback),
    listCaptureSources: () => call('clipador:list-capture-sources'),
    capturePreview: (sourceId) => call('clipador:capture-preview', sourceId),
    startRecording: (options) => call('clipador:start-recording', options),
    stopRecording: () => call('clipador:stop-recording'),
    // continua uma gravacao interrompida (ou troca a fonte durante a reconexao)
    resumeRecording: (options) => call('clipador:resume-recording', options),
    // opts: { preset?: 'mark' | 'short' | 'long', label?: string }
    markMoment: (options) => call('clipador:mark-moment', options === undefined ? null : options),
    undoMark: () => call('clipador:undo-mark'),
    getRecording: () => call('clipador:get-recording'),
    // o estado chega como JSON (o canal de eventos so leva textos)
    onRecording: (callback) => onRecording((text) => {
      try {
        callback(JSON.parse(text));
      } catch { /* aviso malformado: ignorado */ }
    }),
  });
}
