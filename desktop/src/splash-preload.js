'use strict';
// Preload da janela de abertura/erro. Arquivo unico (sandbox), com canais fixos.

const { contextBridge, ipcRenderer } = require('electron');

async function call(channel, ...args) {
  const reply = await ipcRenderer.invoke(channel, ...args);
  if (reply && reply.ok) return reply.value;
  throw new Error((reply && reply.error) || 'O aplicativo não respondeu.');
}

contextBridge.exposeInMainWorld('splash', {
  getState: () => call('splash:get-state'),
  onState: (callback) => {
    if (typeof callback !== 'function') return;
    ipcRenderer.on('splash:state', (_event, state) => callback(state));
  },
  retry: () => call('splash:retry'),
  openLogs: () => call('splash:open-logs'),
  setPort: (port) => call('splash:set-port', port),
  chooseDataDir: () => call('splash:choose-data-dir'),
  quit: () => call('splash:quit'),
});
