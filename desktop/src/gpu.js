'use strict';
// Pacote opcional de aceleracao NVIDIA (bibliotecas CUDA usadas na transcricao), instalado com
// `pip install --target` em CLIPADOR_GPU_DIR. O instalador do app nao inclui essas bibliotecas (~2 GB).

const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const log = require('./log');

const PACKAGES = ['nvidia-cublas-cu12', 'nvidia-cudnn-cu12>=9,<10'];

function isInstalled(gpuDir) {
  return fs.existsSync(path.join(gpuDir, 'nvidia', 'cublas', 'bin'))
    && fs.existsSync(path.join(gpuDir, 'nvidia', 'cudnn', 'bin'));
}

function megabytes(bytes) {
  return `${Math.round(bytes / (1024 * 1024))} MB`;
}

function pipEnv() {
  const dropped = new Set(['PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONPATH']);
  const env = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!dropped.has(key.toUpperCase())) env[key] = value;
  }
  Object.assign(env, { PYTHONNOUSERSITE: '1', PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8', PYTHONUNBUFFERED: '1' });
  return env;
}

class GpuInstaller {
  constructor() {
    this.installing = false;
    this._child = null;
  }

  // Roda um comando e entrega cada linha de saida a onLine. Resolve com { code, lines } (ultimas linhas).
  _run(command, args, onLine) {
    return new Promise((resolve) => {
      const lines = [];
      let lastProgress = 0;
      let lastPercent = -1;
      const handle = (raw) => {
        const line = raw.trim();
        if (!line) return;
        // `--progress-bar raw` do pip: "Progress <baixado> of <total>"
        const m = /^Progress (\d+) of (\d+)$/.exec(line);
        if (m) {
          const done = Number(m[1]);
          const total = Number(m[2]);
          if (!total) return;
          const percent = Math.floor((done / total) * 100);
          const now = Date.now();
          if (percent === lastPercent || (now - lastProgress < 1000 && percent < 100)) return;
          lastPercent = percent;
          lastProgress = now;
          onLine(`Baixando… ${percent}% (${megabytes(done)} de ${megabytes(total)})`);
          return;
        }
        lastPercent = -1;
        lines.push(line);
        if (lines.length > 30) lines.shift();
        onLine(line.length > 500 ? line.slice(0, 500) + '…' : line);
      };

      let child;
      try {
        child = spawn(command, args, { windowsHide: true, env: pipEnv(), stdio: ['ignore', 'pipe', 'pipe'] });
      } catch (err) {
        resolve({ code: -1, lines: [err.message] });
        return;
      }
      this._child = child;
      for (const stream of [child.stdout, child.stderr]) {
        let pending = '';
        stream.setEncoding('utf8');
        stream.on('data', (chunk) => {
          pending += chunk;
          const parts = pending.split(/\r?\n|\r/);
          pending = parts.pop();
          parts.forEach(handle);
        });
        stream.on('end', () => handle(pending));
      }
      child.on('error', (err) => {
        this._child = null;
        resolve({ code: -1, lines: [...lines, err.message] });
      });
      child.on('close', (code) => {
        this._child = null;
        resolve({ code: code ?? -1, lines });
      });
    });
  }

  async _pip(python, gpuDir, onLine, progressBar) {
    return this._run(python, [
      '-m', 'pip', 'install', '--upgrade', '--target', gpuDir,
      '--only-binary=:all:', '--no-cache-dir', '--disable-pip-version-check', '--no-input',
      '--progress-bar', progressBar, ...PACKAGES,
    ], onLine);
  }

  // Instala as bibliotecas em gpuDir. Devolve { ok, message } em portugues.
  async install({ python, gpuDir, packaged, onLine }) {
    if (this.installing) return { ok: false, message: 'A instalação da aceleração NVIDIA já está em andamento.' };
    this.installing = true;
    try {
      fs.mkdirSync(gpuDir, { recursive: true });
      onLine('Baixando as bibliotecas da NVIDIA (cerca de 2 GB). Isso pode levar vários minutos.');

      let result = await this._pip(python, gpuDir, onLine, 'raw');
      const text = () => result.lines.join('\n');
      if (result.code !== 0 && /invalid choice: '?raw/i.test(text())) {
        result = await this._pip(python, gpuDir, onLine, 'off'); // pip antigo, sem o modo "raw"
      }
      if (result.code !== 0 && !packaged && /No module named pip/i.test(text())) {
        // Ambientes criados com `uv venv` nao trazem pip: em desenvolvimento, usa o proprio uv.
        onLine('Este ambiente não tem pip; usando o uv.');
        result = await this._run('uv', ['pip', 'install', '--python', python, '--upgrade', '--target', gpuDir, ...PACKAGES], onLine);
      }

      if (result.code !== 0) {
        log.warn('instalação do pacote NVIDIA falhou:', text());
        const last = result.lines.filter((l) => /error|erro|could not|no matching|failed/i.test(l)).pop()
          || result.lines[result.lines.length - 1] || '';
        return {
          ok: false,
          message: 'Não foi possível instalar a aceleração NVIDIA. Confira a conexão com a internet e o espaço '
            + `em disco e tente de novo.${last ? ` Detalhe: ${last.slice(0, 300)}` : ''}`,
        };
      }
      if (!isInstalled(gpuDir)) {
        return { ok: false, message: `A instalação terminou, mas as bibliotecas não apareceram em ${gpuDir}.` };
      }
      return { ok: true, message: 'Aceleração NVIDIA instalada.' };
    } catch (err) {
      log.error('instalação do pacote NVIDIA:', err);
      return { ok: false, message: `Não foi possível instalar a aceleração NVIDIA: ${err.message}` };
    } finally {
      this.installing = false;
    }
  }

  // Ao sair do app com a instalacao em andamento.
  kill() {
    const child = this._child;
    if (child && child.pid) {
      try {
        child.kill();
      } catch { /* ja terminou */ }
    }
  }
}

module.exports = { GpuInstaller, isInstalled, PACKAGES };
