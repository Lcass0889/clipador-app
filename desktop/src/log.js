'use strict';
// Registro simples do processo principal: console + <pasta de dados>\logs\desktop.log.
// Nunca lanca erro: se a pasta nao existir ou estiver bloqueada, fica so no console.

const fs = require('node:fs');
const path = require('node:path');

const MAX_BYTES = 1024 * 1024;
let file = null;

function setDir(logsDir) {
  try {
    fs.mkdirSync(logsDir, { recursive: true });
    const target = path.join(logsDir, 'desktop.log');
    try {
      if (fs.statSync(target).size > MAX_BYTES) fs.truncateSync(target, 0);
    } catch { /* ainda nao existe */ }
    file = target;
  } catch {
    file = null;
  }
}

function write(level, parts) {
  const text = parts
    .map((p) => (p instanceof Error ? (p.stack || p.message) : typeof p === 'string' ? p : JSON.stringify(p)))
    .join(' ');
  const line = `${new Date().toISOString()} ${level} ${text}`;
  if (level === 'ERROR') console.error(line);
  else console.log(line);
  if (!file) return;
  try {
    fs.appendFileSync(file, line + '\n', 'utf8');
  } catch { /* disco cheio ou pasta removida: segue sem arquivo */ }
}

module.exports = {
  setDir,
  info: (...parts) => write('INFO', parts),
  warn: (...parts) => write('WARN', parts),
  error: (...parts) => write('ERROR', parts),
};
