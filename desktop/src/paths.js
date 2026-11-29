'use strict';
// Onde ficam o Python, o backend e as pastas do usuario (contrato, secoes 2 e 3).

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { app } = require('electron');

const overrides = { gpuDir: null };

function localAppData() {
  return process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local');
}

function defaultDataDir() {
  return path.join(localAppData(), 'Clipador', 'data');
}

function gpuDir() {
  return overrides.gpuDir || path.join(localAppData(), 'Clipador', 'gpu');
}

function setGpuDir(dir) {
  overrides.gpuDir = dir;
}

function existing(file) {
  return fs.existsSync(file) ? file : null;
}

// Empacotado: tudo em resources\ (runtime\python, runtime\site-packages, runtime\ffmpeg, app\backend).
// Desenvolvimento: backend\.venv e a raiz do repositorio no lugar de resources\app.
function resolveRuntime() {
  if (app.isPackaged) {
    const res = process.resourcesPath;
    const runtime = path.join(res, 'runtime');
    const backendDir = path.join(res, 'app', 'backend');
    return {
      packaged: true,
      python: path.join(runtime, 'python', 'python.exe'),
      cwd: backendDir,
      pythonPath: [path.join(runtime, 'site-packages'), backendDir].join(path.delimiter),
      ffmpeg: existing(path.join(runtime, 'ffmpeg', 'ffmpeg.exe')),
      ffprobe: existing(path.join(runtime, 'ffmpeg', 'ffprobe.exe')),
    };
  }
  const backendDir = path.resolve(__dirname, '..', '..', 'backend');
  return {
    packaged: false,
    python: path.join(backendDir, '.venv', 'Scripts', 'python.exe'),
    cwd: backendDir,
    pythonPath: null,
    ffmpeg: null,
    ffprobe: null,
  };
}

function dataPaths(dataDir) {
  return {
    dataDir,
    logsDir: path.join(dataDir, 'logs'),
    exportsDir: path.join(dataDir, 'clips'),
    envFile: path.join(dataDir, 'config.env'),
  };
}

function asset(name) {
  return path.join(__dirname, '..', 'assets', name);
}

module.exports = { defaultDataDir, gpuDir, setGpuDir, resolveRuntime, dataPaths, asset };
