'use strict';
// Janela "Clipador · padrao de teste" (roteiro 2.0): fonte sintetica para o teste de fumaca gravar de verdade
// sem depender do que esta na tela. Visivel (o Windows so captura janela visivel), pequena, no canto da tela,
// sem roubar o foco. Desenha um contador de quadros e um relogio; a cor das duas faixas da esquerda codifica o
// segundo (unidade e dezena), para conferir o tempo no arquivo gravado sem OCR. Toca um tom de 19 kHz (inaudivel) com rajadas de
// chiado acima de 18 kHz a cada 10 s (no segundo 5). O teste controla pela pagina: window.pattern.{setSilent, freeze, black, info}.

const { BrowserWindow, screen } = require('electron');
const path = require('node:path');

const TITLE = 'Clipador · padrão de teste';
const PAGE = path.join(__dirname, 'testpattern', 'testpattern.html');

function createTestPattern({ width = 640, height = 360 } = {}) {
  const area = screen.getPrimaryDisplay().workArea;
  const win = new BrowserWindow({
    x: area.x + area.width - width - 24,
    y: area.y + area.height - height - 24,
    width,
    height,
    useContentSize: true,
    frame: false, // sem barra de titulo: o quadro capturado e so o padrao (a deteccao de tela preta precisa)
    show: false,
    title: TITLE,
    backgroundColor: '#000000',
    autoHideMenuBar: true,
    resizable: true,
    minimizable: true,
    webPreferences: {
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webviewTag: false,
      spellcheck: false,
      backgroundThrottling: false,
      autoplayPolicy: 'no-user-gesture-required', // o oscilador toca sem clique
    },
  });
  win.setMenuBarVisibility(false);
  win.on('page-title-updated', (event) => event.preventDefault()); // o titulo e como o gravador acha a janela
  win.webContents.on('will-navigate', (event) => event.preventDefault());
  win.ready = win.loadFile(PAGE).then(() => {
    if (!win.isDestroyed()) win.showInactive();
  });
  return win;
}

module.exports = { createTestPattern, TITLE };
