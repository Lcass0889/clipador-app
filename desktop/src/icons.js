'use strict';
// Icones da bandeja e da barra de tarefas durante a gravacao (C9): o icone do Clipador com um ponto colorido
// no canto (vermelho gravando, amarelo com aviso, cinza encerrando, verde piscando quando uma marca entra) e o
// ponto sozinho como sobreposicao no botao da barra de tarefas. Desenhados aqui, sem arquivos novos.

const { nativeImage } = require('electron');

const COLORS = Object.freeze({
  recording: [229, 72, 77], // vermelho
  warning: [245, 165, 36], // amarelo
  stopping: [139, 141, 152], // cinza
  flash: [48, 164, 108], // verde: marca aceita
});

// Pinta um circulo (com borda escura para aparecer em qualquer fundo) num bitmap BGRA pre-multiplicado,
// o formato de toBitmap()/createFromBitmap() no Windows.
function paintDot(buffer, width, height, cx, cy, radius, [r, g, b]) {
  const ring = Math.max(1, radius * 0.22);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const d = Math.hypot(x + 0.5 - cx, y + 0.5 - cy);
      const cover = Math.max(0, Math.min(1, radius + 0.5 - d)); // borda suavizada
      if (cover <= 0) continue;
      const inner = Math.max(0, Math.min(1, radius - ring + 0.5 - d));
      // dentro: a cor; no anel: quase preto
      const cr = r * inner + 24 * (1 - inner);
      const cg = g * inner + 24 * (1 - inner);
      const cb = b * inner + 28 * (1 - inner);
      const i = (y * width + x) * 4;
      buffer[i] = Math.round(cb * cover + buffer[i] * (1 - cover));
      buffer[i + 1] = Math.round(cg * cover + buffer[i + 1] * (1 - cover));
      buffer[i + 2] = Math.round(cr * cover + buffer[i + 2] * (1 - cover));
      buffer[i + 3] = Math.round(255 * cover + buffer[i + 3] * (1 - cover));
    }
  }
}

function withDot(base, scale, color) {
  const size = base.getSize(scale);
  const buffer = Buffer.from(base.toBitmap({ scaleFactor: scale }));
  // getSize(escala) devolve pixels ou DIPs conforme a versao: vale o que bater com o tamanho do bitmap
  let width = size.width;
  let height = size.height;
  if (buffer.length !== width * height * 4) {
    width = Math.round(size.width * scale);
    height = Math.round(size.height * scale);
  }
  if (!width || buffer.length !== width * height * 4) return null;
  const radius = width * 0.26;
  paintDot(buffer, width, height, width - radius - 0.5, height - radius - 0.5, radius, color);
  return { width, height, buffer };
}

function composeTray(base, color) {
  const one = withDot(base, 1, color);
  if (!one) return base;
  const image = nativeImage.createFromBitmap(one.buffer, { width: one.width, height: one.height, scaleFactor: 1 });
  const two = withDot(base, 2, color);
  if (two) image.addRepresentation({ scaleFactor: 2, width: two.width, height: two.height, buffer: two.buffer });
  return image;
}

function dotOnly(size, color) {
  const buffer = Buffer.alloc(size * size * 4);
  paintDot(buffer, size, size, size / 2, size / 2, size / 2 - 0.5, color);
  return nativeImage.createFromBitmap(buffer, { width: size, height: size, scaleFactor: 1 });
}

// Devolve { tray: {idle, recording, warning, stopping, flash}, overlay: {recording, warning, stopping, flash} }.
function recordingIcons(trayPath) {
  const base = nativeImage.createFromPath(trayPath);
  const tray = { idle: base };
  const overlay = {};
  for (const [name, color] of Object.entries(COLORS)) {
    try {
      tray[name] = base.isEmpty() ? base : composeTray(base, color);
      overlay[name] = dotOnly(16, color);
    } catch {
      tray[name] = base; // sem o ponto, mas a bandeja continua funcionando
      overlay[name] = null;
    }
  }
  return { tray, overlay };
}

// Variante do icone para um estado do gravador.
function iconVariant(state) {
  const status = state && state.status;
  if (!status || status === 'idle') return 'idle';
  if (status === 'starting' || status === 'stopping') return 'stopping';
  if (status === 'reconnecting') return 'warning';
  const warnings = state.health && Array.isArray(state.health.warnings) ? state.health.warnings : [];
  return warnings.length ? 'warning' : 'recording';
}

module.exports = { recordingIcons, iconVariant };
