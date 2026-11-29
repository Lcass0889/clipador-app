'use strict';
// Ciclo de vida do backend (python -m clipador.main): iniciar, esperar /api/health, registrar a saida,
// reiniciar em caso de queda e encerrar a arvore de processos ao sair. Contrato, secoes 1 a 3.

const { spawn, spawnSync, execFile } = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const log = require('./log');
const { BackendError } = require('./errors');

const HEALTH_TIMEOUT_MS = 90_000;
const HEALTH_INTERVAL_MS = 400;
const MAX_RESTARTS = 3;
const STABLE_AFTER_MS = 10 * 60 * 1000;
const LOG_MAX_BYTES = 5 * 1024 * 1024;
const LOG_KEEP_BYTES = 256 * 1024;
const TAIL_LINES = 200;

const SYSTEM32 = path.join(process.env.SystemRoot || process.env.windir || 'C:\\Windows', 'System32');
const TASKKILL = path.join(SYSTEM32, 'taskkill.exe');
const POWERSHELL = path.join(SYSTEM32, 'WindowsPowerShell', 'v1.0', 'powershell.exe');

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// ------------------------------------------------------------------ sondagem da porta
// 'clipador' = /api/health respondeu como o Clipador; 'other' = ha algo escutando que nao e o Clipador;
// 'free' = ninguem aceitou a conexao.
function probe(port, host = '127.0.0.1', timeoutMs = 1500) {
  return new Promise((resolve) => {
    let connected = false;
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      resolve(result);
    };
    const req = http.get(
      { host, port, path: '/api/health', agent: false, timeout: timeoutMs, headers: { Accept: 'application/json' } },
      (res) => {
        connected = true;
        let body = '';
        res.setEncoding('utf8');
        res.on('data', (chunk) => {
          if (body.length < 65536) body += chunk;
        });
        res.on('error', () => finish('other'));
        res.on('end', () => {
          if (res.statusCode !== 200) return finish('other');
          try {
            const json = JSON.parse(body);
            finish(json && json.status === 'ok' && typeof json.version === 'string' ? 'clipador' : 'other');
          } catch {
            finish('other');
          }
        });
      },
    );
    req.on('socket', (socket) => socket.once('connect', () => { connected = true; }));
    req.on('timeout', () => {
      req.destroy();
      finish(connected ? 'other' : 'free');
    });
    req.on('error', () => finish(connected ? 'other' : 'free'));
  });
}

// ------------------------------------------------------------------ processos
function isAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err.code === 'EPERM';
  }
}

function killTree(pid) {
  return new Promise((resolve) => {
    execFile(TASKKILL, ['/PID', String(pid), '/T', '/F'], { windowsHide: true }, () => resolve());
  });
}

function killTreeSync(pid) {
  try {
    spawnSync(TASKKILL, ['/PID', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore', timeout: 10_000 });
  } catch { /* o processo ja saiu */ }
}

// Caminho do executavel e linha de comando de um PID (para confirmar que um processo antigo e mesmo o nosso).
function describeProcess(pid) {
  return new Promise((resolve) => {
    const script = `$p = Get-CimInstance Win32_Process -Filter 'ProcessId = ${Number(pid)}'; `
      + 'if ($p) { [Console]::Out.WriteLine($p.ExecutablePath); [Console]::Out.WriteLine($p.CommandLine) }';
    execFile(
      POWERSHELL,
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', script],
      { windowsHide: true, timeout: 10_000 },
      (err, stdout) => {
        if (err) return resolve(null);
        const [exe, ...rest] = String(stdout).split(/\r?\n/);
        resolve(exe && exe.trim() ? { exe: exe.trim(), commandLine: rest.join(' ') } : null);
      },
    );
  });
}

// ------------------------------------------------------------------ arquivo de log
// Escrita sincrona de proposito: o volume e pequeno e assim o corte do arquivo nunca se mistura com
// linhas ainda na fila (com streams, o que estava pendente reaparecia depois do corte).
class LogSink {
  constructor(file) {
    this.file = file;
    this.size = 0;
    this.fd = null;
  }

  get isOpen() {
    return this.fd !== null;
  }

  open() {
    try {
      fs.mkdirSync(path.dirname(this.file), { recursive: true });
      let size = 0;
      try {
        size = fs.statSync(this.file).size;
      } catch { /* ainda nao existe */ }
      if (size > LOG_MAX_BYTES) size = this._keepTail(size);
      // Sem o modo "append": no Windows um arquivo aberto so para acrescentar nao pode ser cortado depois.
      this.fd = fs.openSync(this.file, fs.constants.O_WRONLY | fs.constants.O_CREAT);
      this.size = size;
    } catch (err) {
      log.warn('não foi possível abrir o log do backend:', err.message);
      this.fd = null;
    }
  }

  // Arquivo grande demais ao abrir: guarda so o final.
  _keepTail(size) {
    const fd = fs.openSync(this.file, 'r');
    const buf = Buffer.alloc(LOG_KEEP_BYTES);
    let read = 0;
    try {
      read = fs.readSync(fd, buf, 0, LOG_KEEP_BYTES, size - LOG_KEEP_BYTES);
    } finally {
      fs.closeSync(fd);
    }
    const header = Buffer.from(`--- log encurtado em ${new Date().toISOString()} (passou de 5 MB) ---\n`);
    fs.writeFileSync(this.file, Buffer.concat([header, buf.subarray(0, read)]));
    return header.length + read;
  }

  write(text) {
    if (this.fd === null) return;
    try {
      if (this.size + Buffer.byteLength(text) > LOG_MAX_BYTES) {
        // Passou do limite com o app aberto: recomeca o arquivo.
        fs.ftruncateSync(this.fd, 0);
        this.size = 0;
        this._append(`--- log reiniciado em ${new Date().toISOString()} (passou de 5 MB) ---\n`);
      }
      this._append(text);
    } catch {
      this.close(); // disco cheio ou pasta removida: o app segue sem o arquivo
    }
  }

  // Sempre no fim do arquivo (a posicao e a propria contagem de bytes).
  _append(text) {
    this.size += fs.writeSync(this.fd, text, this.size, 'utf8');
  }

  close() {
    if (this.fd === null) return;
    try {
      fs.closeSync(this.fd);
    } catch { /* ja fechado */ }
    this.fd = null;
  }
}

// ------------------------------------------------------------------ ambiente do processo
function buildEnv(s) {
  const dropped = new Set(['PYTHONHOME', 'PYTHONSTARTUP']);
  const env = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!dropped.has(key.toUpperCase())) env[key] = value;
  }
  // No Windows os nomes nao diferenciam maiusculas: remove variantes antes de definir.
  const set = (name, value) => {
    for (const key of Object.keys(env)) {
      if (key !== name && key.toUpperCase() === name) delete env[key];
    }
    env[name] = value;
  };
  set('CLIPADOR_DESKTOP', '1');
  set('CLIPADOR_HOST', '127.0.0.1');
  set('CLIPADOR_PORT', String(s.port));
  set('CLIPADOR_BASE_URL', `http://localhost:${s.port}`);
  set('CLIPADOR_DATA_DIR', s.dataDir);
  set('CLIPADOR_ENV_FILE', s.envFile);
  set('CLIPADOR_GPU_DIR', s.gpuDir);
  if (s.readyDir) set('CLIPADOR_EXPORT_DIR', s.readyDir);
  set('CLIPADOR_EMBED_WORKER', '1');
  // segredo desta abertura: com ele o backend so responde a janela do programa
  if (s.token) set('CLIPADOR_DESKTOP_TOKEN', s.token);
  if (s.runtime.ffmpeg) set('CLIPADOR_FFMPEG_PATH', s.runtime.ffmpeg);
  if (s.runtime.ffprobe) set('CLIPADOR_FFPROBE_PATH', s.runtime.ffprobe);
  if (s.runtime.pythonPath) set('PYTHONPATH', s.runtime.pythonPath);
  set('PYTHONNOUSERSITE', '1');
  set('PYTHONUTF8', '1');
  set('PYTHONIOENCODING', 'utf-8');
  set('PYTHONUNBUFFERED', '1'); // as linhas chegam ao log na hora, sem esperar o buffer encher
  set('HF_HUB_DISABLE_SYMLINKS_WARNING', '1');
  return env;
}

// ------------------------------------------------------------------ mensagens de erro
function makeError(kind, s, extra = {}) {
  const port = s ? s.port : '';
  switch (kind) {
    case 'python-missing':
      return new BackendError(kind, 'Arquivos do Clipador não encontrados', s.runtime.packaged
        ? `O Python que acompanha o Clipador não está em ${s.runtime.python}. Reinstale o aplicativo.`
        : `O ambiente Python não foi encontrado em ${s.runtime.python}. Rode scripts\\instalar.ps1 e tente de novo.`);
    case 'data-dir':
      return new BackendError(kind, 'Não foi possível usar a pasta de dados',
        `O Clipador não conseguiu criar ou gravar em ${s.dataDir}. Confira se o disco está conectado e se você `
        + 'tem permissão nessa pasta, ou escolha outra pasta de dados.');
    case 'data-dir-install':
      // Mesmo tipo de 'data-dir': a tela de erro oferece "Escolher outra pasta".
      return new BackendError('data-dir', 'A pasta de dados está dentro da instalação',
        `A pasta de dados (${s.dataDir}) fica dentro da pasta onde o Clipador está instalado, e o que está ali `
        + 'pode ser apagado ao atualizar ou desinstalar o programa. Para manter seus dados, feche o Clipador, '
        + 'mova essa pasta para fora da pasta de instalação e abra o programa de novo; então use “Escolher '
        + 'outra pasta” e indique o novo lugar. Escolher outra pasta não copia nem move nada.');
    case 'port-in-use-other':
      return new BackendError(kind, `A porta ${port} já está em uso`,
        `Outro programa neste computador está usando a porta ${port}. Feche esse programa e tente de novo, `
        + 'ou troque a porta do Clipador.');
    case 'port-in-use-clipador':
      return new BackendError(kind, `Já existe um Clipador aberto na porta ${port}`,
        'Outra cópia do Clipador (por exemplo, o modo web aberto pelo navegador) já está rodando nesta porta. '
        + 'Feche essa cópia e tente de novo, ou troque a porta.');
    case 'timeout':
      return new BackendError(kind, 'O Clipador demorou demais para iniciar',
        'O serviço interno não respondeu em 90 segundos. Tente de novo; se continuar, veja a pasta de logs.');
    case 'crashed':
      return new BackendError(kind, 'O Clipador parou de funcionar',
        `O serviço interno caiu e não voltou depois de ${MAX_RESTARTS} tentativas. `
        + 'As últimas linhas do log estão abaixo.');
    case 'stopped':
      return new BackendError(kind, 'Início cancelado', 'O início do Clipador foi cancelado.');
    default:
      return new BackendError('exited', 'O Clipador não conseguiu iniciar',
        `O serviço interno parou logo ao iniciar${extra.code != null ? ` (código ${extra.code})` : ''}. `
        + 'As últimas linhas do log estão abaixo.');
  }
}

// ------------------------------------------------------------------ gerenciador
class BackendManager extends EventEmitter {
  // getSettings() -> { port, dataDir, dataDirInInstall, logsDir, envFile, gpuDir, runtime } (lido a cada inicio)
  // pidFile: onde anotar o PID, para limpar um backend orfao se o app tiver sido encerrado a forca
  // allowReuse: aceita um Clipador ja rodando na porta (so em desenvolvimento)
  constructor({ getSettings, pidFile, allowReuse }) {
    super();
    this._getSettings = getSettings;
    this._pidFile = pidFile;
    this._allowReuse = allowReuse === true;
    this._queue = Promise.resolve();
    this._settings = null;
    this._sink = null;
    this._tail = [];
    this._restarts = 0;
    this._stableTimer = null;
    this._expectedExit = false;
    this._aborted = false;
    this.child = null;
    this.state = 'stopped'; // stopped | starting | running | external | failed
    this.lastError = null;
  }

  // ---------------------------------------------------------------- API
  start() {
    return this._enqueue(() => this._start());
  }

  stop() {
    return this._enqueue(() => this._stop());
  }

  restart() {
    return this._enqueue(async () => {
      await this._stop();
      await this._start();
    });
  }

  // Ao sair do app: mata a arvore de processos na hora, sem esperar a fila.
  stopSync() {
    this._aborted = true;
    clearTimeout(this._stableTimer);
    const child = this.child;
    if (child && !child.exited && child.pid) killTreeSync(child.pid);
    this._removePid();
    if (this._sink) this._sink.close();
  }

  isUp() {
    return this.state === 'running' || this.state === 'external';
  }

  tail(count = 40) {
    return this._tail.slice(-count);
  }

  // ---------------------------------------------------------------- interno
  _enqueue(task) {
    const run = this._queue.then(task);
    this._queue = run.catch(() => {});
    return run;
  }

  _setState(state) {
    if (this.state === state) return;
    this.state = state;
    this.emit('state', state);
  }

  async _start() {
    if (this.isUp()) return;
    if (this._aborted) throw makeError('stopped');
    this._restarts = 0;
    this.lastError = null;
    this._setState('starting');
    const s = this._getSettings();
    this._settings = s;
    try {
      // O instalador esvazia a pasta de instalacao ao atualizar e ao desinstalar: os dados nao podem ficar la.
      // Vem antes de tudo: nenhum outro conserto (reinstalar, por exemplo) pode ser sugerido com os dados ali.
      if (s.dataDirInInstall) throw makeError('data-dir-install', s);
      if (!fs.existsSync(s.runtime.python)) throw makeError('python-missing', s);
      try {
        fs.mkdirSync(s.logsDir, { recursive: true });
        fs.accessSync(s.dataDir, fs.constants.W_OK);
      } catch {
        throw makeError('data-dir', s);
      }
      await this.killStale();
      this.emit('status', { phase: 'checking' });
      const [v4, v6] = await Promise.all([probe(s.port, '127.0.0.1', 3000), probe(s.port, '::1', 1500)]);
      if (v4 === 'clipador') {
        if (!this._allowReuse) throw makeError('port-in-use-clipador', s);
        log.info(`backend já estava rodando na porta ${s.port}; reutilizando (desenvolvimento).`);
        this._setState('external');
        return;
      }
      // "localhost" tambem resolve para ::1: algo escutando la receberia as chamadas do painel.
      if (v4 === 'other' || v6 !== 'free') throw makeError('port-in-use-other', s);
      await this._launchUntilHealthy(s);
    } catch (err) {
      this.lastError = err;
      this._setState('failed');
      throw err;
    }
  }

  async _launchUntilHealthy(s) {
    for (;;) {
      const child = this._spawn(s);
      const result = await this._waitHealthy(child, s.port);
      if (result === 'ok') {
        this._setState('running');
        log.info(`backend pronto na porta ${s.port} (pid ${child.pid}).`);
        clearTimeout(this._stableTimer);
        this._stableTimer = setTimeout(() => { this._restarts = 0; }, STABLE_AFTER_MS);
        return;
      }
      if (result === 'stopped' || this._aborted) throw makeError('stopped', s);
      if (result === 'timeout') {
        this._expectedExit = true;
        try {
          await killTree(child.pid);
          await this._waitExit(child, 5000);
        } finally {
          this._expectedExit = false;
        }
        throw makeError('timeout', s);
      }
      // Saiu antes de responder.
      if (this._sawBindError()) throw makeError('port-in-use-other', s);
      if (this._restarts >= MAX_RESTARTS) throw makeError('exited', s, { code: child.exitCode });
      this._restarts += 1;
      this.emit('status', { phase: 'restarting', attempt: this._restarts, max: MAX_RESTARTS });
      log.warn(`backend saiu ao iniciar (código ${child.exitCode}); tentativa ${this._restarts} de ${MAX_RESTARTS}.`);
      await delay(1500);
      if (this._aborted) throw makeError('stopped', s);
    }
  }

  _spawn(s) {
    const target = path.join(s.logsDir, 'backend-stdout.log');
    if (!this._sink || this._sink.file !== target) {
      if (this._sink) this._sink.close();
      this._sink = new LogSink(target);
    }
    if (!this._sink.isOpen) this._sink.open();
    this._tail = [];

    const child = spawn(s.runtime.python, ['-m', 'clipador.main'], {
      cwd: s.runtime.cwd,
      env: buildEnv(s),
      windowsHide: true,
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    child.exited = false;
    this.child = child;
    this._note(`--- ${new Date().toISOString()} iniciando o backend (pid ${child.pid ?? '?'}, porta ${s.port}) ---`);

    child.on('error', (err) => {
      child.exited = true;
      this._note(`[desktop] não foi possível iniciar o Python: ${err.message}`);
      this._onExit(child);
    });
    child.on('exit', (code, signal) => {
      child.exited = true;
      this._note(`[desktop] o backend encerrou (código ${code ?? signal}).`);
      this._onExit(child);
    });
    this._capture(child.stdout);
    this._capture(child.stderr);
    if (child.pid) this._writePid(child.pid, s);
    return child;
  }

  _capture(stream) {
    if (!stream) return;
    stream.setEncoding('utf8');
    let pending = '';
    stream.on('data', (chunk) => {
      if (this._sink) this._sink.write(chunk);
      pending += chunk;
      const lines = pending.split(/\r?\n/);
      pending = lines.pop();
      for (const line of lines) this._pushTail(line);
      if (pending.length > 8192) {
        this._pushTail(pending);
        pending = '';
      }
    });
    stream.on('end', () => {
      if (pending) this._pushTail(pending);
    });
    stream.on('error', () => {});
  }

  _pushTail(line) {
    this._tail.push(line.length > 2000 ? line.slice(0, 2000) + '…' : line);
    if (this._tail.length > TAIL_LINES) this._tail.splice(0, this._tail.length - TAIL_LINES);
  }

  _note(line) {
    if (this._sink) this._sink.write(line + '\n');
    this._pushTail(line);
  }

  _sawBindError() {
    return /\b(10048|10013)\b|address already in use|error while attempting to bind/i.test(this._tail.join('\n'));
  }

  async _waitHealthy(child, port) {
    const started = Date.now();
    while (Date.now() - started < HEALTH_TIMEOUT_MS) {
      if (this._aborted) return 'stopped';
      if (child.exited) return 'exit';
      if ((await probe(port)) === 'clipador' && !child.exited) return 'ok';
      this.emit('status', { phase: 'waiting', elapsedMs: Date.now() - started });
      await delay(HEALTH_INTERVAL_MS);
    }
    return child.exited ? 'exit' : 'timeout';
  }

  _waitExit(child, timeoutMs) {
    if (child.exited) return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, timeoutMs);
      child.once('exit', () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }

  _onExit(child) {
    if (child !== this.child) return;
    this.child = null;
    this._removePid();
    if (this._aborted || this._expectedExit) return;
    if (this.state !== 'running') return; // saida durante a partida: quem trata e o laco de partida
    // Queda com o app aberto: tenta voltar sozinho.
    clearTimeout(this._stableTimer);
    this._setState('starting');
    this._enqueue(() => this._recover()).catch(() => {});
  }

  async _recover() {
    if (this._aborted || this.isUp()) return;
    const s = this._settings;
    try {
      if (this._restarts >= MAX_RESTARTS) throw makeError('crashed', s);
      this._restarts += 1;
      log.warn(`o backend caiu; reiniciando (tentativa ${this._restarts} de ${MAX_RESTARTS}).`);
      this.emit('status', { phase: 'restarting', attempt: this._restarts, max: MAX_RESTARTS });
      await delay(1000);
      await this._launchUntilHealthy(s);
      this.emit('recovered');
    } catch (err) {
      if (err.kind === 'stopped') return;
      const failure = err.kind === 'exited' ? makeError('crashed', s) : err;
      this.lastError = failure;
      this._setState('failed');
      this.emit('failed', failure);
    }
  }

  async _stop() {
    clearTimeout(this._stableTimer);
    const child = this.child;
    if (child && !child.exited && child.pid) {
      this._expectedExit = true;
      try {
        await killTree(child.pid);
        await this._waitExit(child, 5000);
      } finally {
        this._expectedExit = false;
      }
    }
    this.child = null;
    this._removePid();
    this._setState('stopped');
  }

  // ---------------------------------------------------------------- arquivo de PID
  _writePid(pid, s) {
    try {
      fs.mkdirSync(path.dirname(this._pidFile), { recursive: true });
      fs.writeFileSync(this._pidFile, JSON.stringify({ pid, port: s.port, python: s.runtime.python }), 'utf8');
    } catch { /* sem o arquivo so perdemos a limpeza de orfaos */ }
  }

  _removePid() {
    try {
      fs.unlinkSync(this._pidFile);
    } catch { /* ja removido */ }
  }

  // Se o app foi encerrado a forca, o backend antigo pode ter ficado rodando e segurando a porta.
  async killStale() {
    let info = null;
    try {
      info = JSON.parse(fs.readFileSync(this._pidFile, 'utf8'));
    } catch {
      return;
    }
    const pid = info && info.pid;
    if (Number.isInteger(pid) && pid > 4 && typeof info.python === 'string' && isAlive(pid)) {
      const proc = await describeProcess(pid);
      const ours = proc
        && path.normalize(proc.exe).toLowerCase() === path.normalize(info.python).toLowerCase()
        && /clipador\.main/.test(proc.commandLine);
      if (ours) {
        log.warn(`encerrando um backend antigo que ficou aberto (pid ${pid}).`);
        await killTree(pid);
        await delay(500);
      }
    }
    this._removePid();
  }
}

module.exports = { BackendManager, LogSink, probe, MAX_RESTARTS, LOG_MAX_BYTES };
