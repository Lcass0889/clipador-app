'use strict';
// Preload da janela oculta do gravador (recorder.js). Roda isolado e so expoe tres funcoes de canal fixo:
// receber comandos, mandar eventos e mandar os pedacos de video. O processo principal confere o remetente.

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('gravador', {
  onCommand(callback) {
    ipcRenderer.on('gravador:command', (_event, command) => {
      if (command && typeof command === 'object') callback(command);
    });
  },
  event(type, data) {
    ipcRenderer.send('gravador:event', String(type), data === undefined ? null : data);
  },
  chunk(index, bytes) {
    ipcRenderer.send('gravador:chunk', index, bytes);
  },
});
