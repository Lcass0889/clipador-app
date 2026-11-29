'use strict';
// Clipador para Windows: processo principal do Electron.
// Aqui nao ha logica de negocio: janela, ciclo de vida do backend e integracao com o Windows
// (bandeja, avisos, inicio com o sistema). Contrato em docs/desktop-contrato.md.

const { app, BrowserWindow, Menu, dialog, nativeTheme, screen, session, shell } = require('electron');
const { spawnSync } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const log = require('./log');
const config = require('./config');
const paths = require('./paths');
const { BackendManager, probe } = require('./backend');
const { GpuInstaller, isInstalled: gpuInstalled } = require('./gpu');
const { createApi } = require('./api');
const { Notifier } = require('./notifier');
const { createTray } = require('./tray');
const { LiveRecorder } = require('./recorder');
const { registerPanelIpc, registerSplashIpc } = require('./ipc');
const { UserError, BackendError } = require('./errors');

const APP_ID = 'com.clipador.app';
const ARGS = process.argv.slice(1);
const SMOKE = ARGS.includes('--smoke');
const START_HIDDEN = ARGS.includes('--hidden') && !SMOKE; // inicio com o Windows: abre direto na bandeja
// CLIPADOR_SMOKE_PROFILE troca o nome da pasta: permite mais de um teste ao mesmo tempo (gravar várias lives)
const SMOKE_DIR = path.join(os.tmpdir(), `clipador-smoke${/^[\w-]{1,40}$/.test(process.env.CLIPADOR_SMOKE_PROFILE || '') ? `-${process.env.CLIPADOR_SMOKE_PROFILE}` : ''}`);
// Porta do teste de fumaca; CLIPADOR_SMOKE_PORT troca quando a 8011 estiver ocupada.
const SMOKE_PORT = config.isValidPort(Number(process.env.CLIPADOR_SMOKE_PORT))
  ? Number(process.env.CLIPADOR_SMOKE_PORT)
  : 8011;
// inclui ~3 min gravando (tela e janela de padrao de teste), derrubando o backend e esperando ele remontar os
// trechos; CLIPADOR_SMOKE_TIMEOUT_S aumenta (teste longo de gravacao)
const SMOKE_TIMEOUT_MS = Math.max(600, Number(process.env.CLIPADOR_SMOKE_TIMEOUT_S) || 0) * 1000;

const TITLEBAR_HEIGHT = 40;
const THEME = {
  dark: { bg: '#0e0f11', symbol: '#eceef1' },
  light: { bg: '#e2e5e9', symbol: '#1a1c20' },
};
// Unicas permissoes concedidas, e so ao proprio painel: copiar texto e video em tela cheia.
const ALLOWED_PERMISSIONS = new Set(['clipboard-sanitized-write', 'fullscreen']);
const VIDEO_EXTENSIONS = ['mp4', 'mov', 'mkv', 'webm', 'avi', 'm4v', 'flv', 'ts'];
const SPLASH_FILE = path.join(__dirname, 'splash', 'splash.html');
const SPLASH_SIZE = { loading: [420, 260], error: [700, 540] };

// Segredo desta abertura do programa. O backend so responde a pedidos que o trazem (cabecalho abaixo),
// entao o painel nao abre num navegador comum: tudo acontece dentro do Clipador (contrato, secao 10).
const DESKTOP_TOKEN = crypto.randomBytes(24).toString('hex');
const DESKTOP_HEADER = 'X-Clipador-Desktop';
// Unicos enderecos que vao para o navegador padrao: a tela de autorizacao de cada plataforma.
// Google, Meta e TikTok nao permitem login dentro de janelas embutidas; o resto abre numa janela do programa.
const OAUTH_HOSTS = new Set(['accounts.google.com', 'www.facebook.com', 'facebook.com', 'www.tiktok.com', 'tiktok.com']);
// Paineis de desenvolvedor onde o app de cada plataforma e criado: pedem login na conta do usuario (o Google
// recusa login em janela embutida), entao tambem vao para o navegador padrao.
const DEV_CONSOLE_HOSTS = new Set(['console.cloud.google.com', 'developers.facebook.com', 'developers.tiktok.com']);
const VIEWER_PARTITION = 'clipador-visualizador'; // sem "persist:": nada do que e visto ali fica gravado

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

let backend = null;
let viewerWindow = null;
let viewerSessionReady = false;
let gpu = null;
let api = null;
let notifier = null;
let tray = null;
let recorder = null; // gravacao de live (recorder.js)
let mainWindow = null;
let splash = null;
let splashState = { view: 'loading', text: 'Iniciando o Clipador…' };
let phase = 'starting'; // starting | ready | error
let booting = null;
let quitting = false;
let askingFirstClose = false;
let retryNote = ''; // "Tentando de novo (1 de 3)…" enquanto o backend e reiniciado na abertura
let revealOnReady = !START_HIDDEN;
let smokeRunDir = null;
let smokeTimer = null;
let smokeDone = false;
let contentProtected = false; // a janela principal fora da captura (gravando a tela inteira)
let testPattern = null; // janela "Clipador · padrao de teste" (so no teste de fumaca)

// O teste de fumaca usa um perfil proprio: nao toca na configuracao nem nos dados de verdade.
if (SMOKE) app.setPath('userData', path.join(SMOKE_DIR, 'userData'));
// Fora do instalador nao existe atalho com o AppUserModelID; o caminho do executavel faz os avisos funcionarem.
app.setAppUserModelId(app.isPackaged ? APP_ID : process.execPath);
// O backend so escuta em 127.0.0.1, mas "localhost" tambem resolve para ::1 e o Chromium tenta esse primeiro:
// outro programa que abrisse [::1]:<porta> depois da partida receberia os pedidos da janela, com o cookie de
// login e o segredo desta abertura. Com a regra abaixo o nome vai sempre para 127.0.0.1; a origem continua
// http://localhost:<porta>, entao cookies, a checagem de origem e os enderecos do OAuth nao mudam.
// Tem de ser definida antes de o app ficar pronto.
app.commandLine.appendSwitch('host-resolver-rules', 'MAP localhost 127.0.0.1');

// ------------------------------------------------------------------ utilidades
function appOrigin() {
  return `http://localhost:${config.get().port}`;
}

function isAppUrl(url) {
  try {
    return new URL(url).origin === appOrigin();
  } catch {
    return false;
  }
}

function alive(win) {
  return !!win && !win.isDestroyed();
}

function theme() {
  return nativeTheme.shouldUseDarkColors ? THEME.dark : THEME.light;
}

// Caminho de verdade (sem atalhos de pasta nem nomes curtos), mesmo que o final ainda nao exista.
function realPath(target) {
  const full = path.resolve(target);
  try {
    return fs.realpathSync.native(full);
  } catch { /* ainda nao existe: resolve a parte que existe */ }
  const parent = path.dirname(full);
  return parent === full ? full : path.join(realPath(parent), path.basename(full));
}

// A pasta e a de instalacao do programa, ou fica dentro dela? O instalador esvazia essa pasta ao atualizar
// e ao desinstalar, entao a pasta de dados nunca pode ficar ali. Em desenvolvimento nao ha instalacao.
function insideInstallDir(dir) {
  if (!app.isPackaged) return false;
  const rel = path.relative(realPath(path.dirname(process.execPath)), realPath(dir)); // nao diferencia maiusculas
  return rel === '' || (rel !== '..' && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel));
}

// Pedido para o backend local deste programa (qualquer um dos dois nomes da maquina, na porta configurada)?
function isBackendRequest(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' && (parsed.hostname === 'localhost' || parsed.hostname === '127.0.0.1')
      && parsed.port === String(config.get().port);
  } catch {
    return false;
  }
}

// Endereco da internet que pode ser mostrado na janela interna: http(s) e fora desta maquina.
function viewableUrl(url) {
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    const host = parsed.hostname.toLowerCase();
    if (host === 'localhost' || host === '[::1]' || host === '0.0.0.0' || host.endsWith('.localhost')
      || host.startsWith('127.')) return null;
    return parsed.toString();
  } catch {
    return null;
  }
}

// Links de fora do painel (video de referencia, post publicado, documentacao) abrem numa janela do proprio
// programa: isolada do painel (outra sessao, sem cookies do Clipador, sem permissoes, sem downloads).
function openInViewer(url) {
  const target = viewableUrl(url);
  if (!target) {
    log.warn('link recusado:', String(url).slice(0, 200));
    return false;
  }
  const ses = session.fromPartition(VIEWER_PARTITION);
  if (!viewerSessionReady) {
    viewerSessionReady = true;
    ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
    ses.setPermissionCheckHandler(() => false);
    ses.setDevicePermissionHandler(() => false);
    ses.on('will-download', (event) => event.preventDefault());
  }
  if (!alive(viewerWindow)) {
    viewerWindow = new BrowserWindow({
      width: 1120,
      height: 780,
      minWidth: 640,
      minHeight: 480,
      show: false,
      title: 'Clipador',
      icon: paths.asset('icon.png'),
      backgroundColor: theme().bg,
      autoHideMenuBar: true,
      webPreferences: {
        session: ses,
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
        webviewTag: false,
        spellcheck: false,
      },
    });
    viewerWindow.setMenuBarVisibility(false);
    const wc = viewerWindow.webContents;
    const stay = (event, next) => {
      if (!viewableUrl(event.url || next)) event.preventDefault();
    };
    wc.on('will-navigate', stay);
    wc.on('will-redirect', stay);
    // "abrir em nova aba" dentro da janela interna: continua na mesma janela.
    wc.setWindowOpenHandler(({ url: next }) => {
      const ok = viewableUrl(next);
      if (ok) {
        setImmediate(() => {
          if (alive(viewerWindow)) wc.loadURL(ok).catch(() => {});
        });
      }
      return { action: 'deny' };
    });
    viewerWindow.once('ready-to-show', () => {
      if (alive(viewerWindow)) viewerWindow.show();
    });
    viewerWindow.on('closed', () => {
      viewerWindow = null;
    });
  }
  viewerWindow.loadURL(target).catch((err) => log.warn('a janela interna não carregou o endereço:', err.message));
  if (viewerWindow.isMinimized()) viewerWindow.restore();
  if (viewerWindow.isVisible()) viewerWindow.focus();
  return true;
}

// Pasta onde os cortes prontos aparecem sozinhos (Videos\Clipador). Com a "Protecao contra ransomware" do
// Windows (acesso controlado a pastas) ligada, programas desconhecidos nao gravam em Videos: ai a pasta e
// <usuario>\Cortes do Clipador. No teste de fumaca fica dentro da pasta de dados do teste.
let readyDirCache = null;
function canWrite(dir) {
  if (process.platform === 'win32') {
    // A Protecao contra ransomware do Windows pode deixar a gravacao em Videos parada, sem erro (visto em
    // 26/11/2026: o app abria sem janela e o backend nunca subia). O teste roda num processo a parte, com prazo.
    const probe = path.join(dir, '.clipador-teste');
    const r = spawnSync(process.env.ComSpec || 'cmd.exe',
      ['/d', '/s', '/c', `"mkdir "${dir}" 2>nul & type nul > "${probe}" && del "${probe}""`],
      { timeout: 4000, windowsHide: true, windowsVerbatimArguments: true, stdio: 'ignore' });
    return !r.error && r.status === 0;
  }
  try {
    fs.mkdirSync(dir, { recursive: true });
    const probe = path.join(dir, '.clipador-teste');
    fs.writeFileSync(probe, '');
    fs.unlinkSync(probe);
    return true;
  } catch {
    return false;
  }
}
function readyDir() {
  if (SMOKE) return path.join(paths.dataPaths(config.get().dataDir).dataDir, 'cortes-prontos');
  if (readyDirCache) return readyDirCache;
  const preferred = path.join(app.getPath('videos'), 'Clipador');
  const fallback = path.join(app.getPath('home'), 'Cortes do Clipador');
  readyDirCache = canWrite(preferred) ? preferred : fallback;
  if (readyDirCache === fallback) log.warn(`sem permissão para gravar em ${preferred}; os cortes prontos vão para ${fallback}`);
  return readyDirCache;
}

function backendSettings() {
  const cfg = config.get();
  const data = paths.dataPaths(cfg.dataDir);
  return {
    readyDir: readyDir(),
    port: cfg.port,
    dataDir: data.dataDir,
    dataDirInInstall: insideInstallDir(data.dataDir),
    logsDir: data.logsDir,
    envFile: data.envFile,
    gpuDir: paths.gpuDir(),
    runtime: paths.resolveRuntime(),
    token: DESKTOP_TOKEN,
  };
}

// ------------------------------------------------------------------ sessao: permissoes e downloads
function hardenSession() {
  const ses = session.defaultSession;

  // Todo pedido da janela ao backend local leva o segredo desta abertura; e ele que prova que o pedido
  // vem do programa e nao de um navegador.
  ses.webRequest.onBeforeSendHeaders((details, callback) => {
    const requestHeaders = details.requestHeaders;
    if (isBackendRequest(details.url)) requestHeaders[DESKTOP_HEADER] = DESKTOP_TOKEN;
    callback({ requestHeaders });
  });

  ses.setPermissionRequestHandler((wc, permission, callback, details) => {
    const fromPanel = alive(mainWindow) && wc === mainWindow.webContents
      && details.isMainFrame !== false && isAppUrl(details.requestingUrl);
    callback(fromPanel && ALLOWED_PERMISSIONS.has(permission));
  });
  ses.setPermissionCheckHandler((_wc, permission, requestingOrigin) => (
    ALLOWED_PERMISSIONS.has(permission) && isAppUrl(requestingOrigin)
  ));
  ses.setDevicePermissionHandler(() => false);

  // O Electron mostra o dialogo "Salvar como"; ao terminar, um aviso nativo leva ate o arquivo.
  ses.on('will-download', (_event, item) => {
    item.once('done', (_e, state) => {
      if (state === 'completed') {
        const file = item.getSavePath();
        notifier.show({
          title: 'Download concluído',
          body: path.basename(file),
          onClick: () => shell.showItemInFolder(file),
        });
      } else if (state === 'interrupted') {
        notifier.show({ title: 'O download não terminou', body: item.getFilename() });
      }
    });
  });
}

// Padrao para qualquer conteudo web: nada de <webview> nem de janelas novas.
app.on('web-contents-created', (_event, contents) => {
  contents.on('will-attach-webview', (event) => event.preventDefault());
  contents.setWindowOpenHandler(() => ({ action: 'deny' }));
});

// ------------------------------------------------------------------ janela de abertura e de erro
function createSplash() {
  const [width, height] = SPLASH_SIZE[splashState.view === 'error' ? 'error' : 'loading'];
  const options = {
    width,
    height,
    center: true,
    show: false,
    frame: false,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    title: 'Clipador',
    backgroundColor: THEME.dark.bg,
    webPreferences: {
      preload: path.join(__dirname, 'splash-preload.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webviewTag: false,
      spellcheck: false,
      devTools: !app.isPackaged,
    },
  };
  if (!app.isPackaged) options.icon = paths.asset('icon.png');
  const win = new BrowserWindow(options);
  win.webContents.on('will-navigate', (event) => event.preventDefault());
  win.once('ready-to-show', () => {
    if (alive(win) && !SMOKE) win.show(); // o teste de fumaca abre esta janela oculta
  });
  win.on('closed', () => {
    if (splash === win) splash = null;
    // Fechar a janela de abertura ou de erro pelo teclado encerra o app.
    if (!win.closedByApp && !quitting && phase !== 'ready') quit();
  });
  // Endereco com que a pagina foi de fato carregada: e com ele que isTrustedSplash compara. Montar o endereco
  // a partir do caminho nao serve: o Chromium escreve a letra do disco em maiuscula e nao codifica [ ] ~ %.
  win.webContents.once('did-navigate', (_event, url) => {
    win.loadedUrl = url;
  });
  win.loadFile(SPLASH_FILE).catch((err) => log.error('a janela de abertura não carregou:', err));
  return win;
}

// Mostra a abertura ou o erro. Com create=false so atualiza uma janela ja existente.
function showSplash(state, { create = true } = {}) {
  splashState = state;
  if (SMOKE) return;
  if (!alive(splash)) {
    if (create) splash = createSplash();
    return;
  }
  const [width, height] = SPLASH_SIZE[state.view === 'error' ? 'error' : 'loading'];
  const [currentWidth, currentHeight] = splash.getSize();
  if (currentWidth !== width || currentHeight !== height) {
    splash.setResizable(true);
    splash.setSize(width, height);
    splash.setResizable(false);
    splash.center();
  }
  splash.webContents.send('splash:state', state);
  if (create && !splash.isVisible()) splash.show();
}

function closeSplash() {
  if (!alive(splash)) return;
  splash.closedByApp = true;
  splash.destroy();
  splash = null;
}

function showError(err) {
  if (quitting) return;
  phase = 'error';
  revealOnReady = true;
  if (notifier) notifier.stop();
  log.error('o backend falhou:', err && err.kind ? `[${err.kind}]` : '', err && err.message);
  if (alive(mainWindow)) mainWindow.hide();
  showSplash({
    view: 'error',
    kind: (err && err.kind) || 'unknown',
    title: (err && err.title) || 'O Clipador não conseguiu iniciar',
    message: err && err.userFacing
      ? err.message
      : 'Aconteceu um erro inesperado. Veja a pasta de logs para mais detalhes.',
    log: backend.tail(60),
    port: config.get().port,
  });
}

function onBackendStatus(status) {
  if (phase !== 'starting' || splashState.view !== 'loading') return;
  if (status.phase === 'restarting') retryNote = `Tentando de novo (${status.attempt} de ${status.max})…`;
  let text = 'Iniciando o Clipador…';
  if (retryNote) {
    text = `O serviço não iniciou de primeira. ${retryNote}`;
  } else if (status.phase === 'waiting' && status.elapsedMs > 12_000) {
    text = 'Carregando os componentes. A primeira abertura pode levar até um minuto.';
  }
  if (text !== splashState.text) showSplash({ view: 'loading', text }, { create: false });
}

// ------------------------------------------------------------------ janela principal
function restoreBounds(saved) {
  const bounds = { width: saved.width, height: saved.height };
  if (!Number.isInteger(saved.x) || !Number.isInteger(saved.y)) return bounds;
  const rect = { x: saved.x, y: saved.y, width: saved.width, height: saved.height };
  // So reaproveita a posicao se a janela ainda aparece em algum monitor.
  const visible = screen.getAllDisplays().some(({ workArea: area }) => {
    const overlapX = Math.min(rect.x + rect.width, area.x + area.width) - Math.max(rect.x, area.x);
    const overlapY = Math.min(rect.y + rect.height, area.y + area.height) - Math.max(rect.y, area.y);
    return overlapX >= 200 && overlapY >= 120;
  });
  return visible ? rect : bounds;
}

function debounce(fn, ms) {
  let timer = null;
  return () => {
    clearTimeout(timer);
    timer = setTimeout(fn, ms);
  };
}

function installShortcuts(win) {
  const wc = win.webContents;
  const zoomBy = (step) => wc.setZoomLevel(Math.max(-3, Math.min(3, wc.getZoomLevel() + step)));
  // Sem menu de aplicativo nao ha atalhos padrao: recarregar e zoom ficam aqui.
  wc.on('before-input-event', (event, input) => {
    if (input.type !== 'keyDown' || input.alt || input.meta) return;
    const key = input.key;
    let handled = true;
    if (input.control && key.toLowerCase() === 'r') {
      if (input.shift) wc.reloadIgnoringCache();
      else wc.reload();
    } else if (!input.control && key === 'F5') wc.reload();
    else if (input.control && (key === '+' || key === '=')) zoomBy(0.5);
    else if (input.control && (key === '-' || key === '_')) zoomBy(-0.5);
    else if (input.control && key === '0') wc.setZoomLevel(0);
    else if (!app.isPackaged && key === 'F12') wc.toggleDevTools();
    else handled = false;
    if (handled) event.preventDefault();
  });
}

// A janela nunca sai do painel: qualquer outro endereco abre na janela interna do programa.
// (A autorizacao das contas e a unica coisa que vai para o navegador padrao, por openExternal.)
function guardNavigation(win) {
  const wc = win.webContents;
  const block = (event, url) => {
    const target = event.url || url;
    if (isAppUrl(target)) return;
    event.preventDefault();
    openInViewer(target);
  };
  wc.on('will-navigate', block);
  wc.on('will-redirect', block);
  wc.setWindowOpenHandler(({ url }) => {
    if (isAppUrl(url)) {
      // Link interno pedindo nova aba ou janela (Ctrl, Shift ou botao do meio): abre na propria janela.
      // Paginas do painel trocam de rota pelo mesmo canal da bandeja, sem recarregar: assim o painel pergunta
      // antes de descartar alteracoes nao salvas. So o que nao e pagina do painel (API, downloads) e carregado.
      const { pathname, search, hash } = new URL(url);
      if (/^\/(?!\/)/.test(pathname) && !pathname.startsWith('/api/')) {
        wc.send('clipador:navigate', pathname + search + hash);
      } else {
        setImmediate(() => {
          if (alive(win)) wc.loadURL(url).catch(() => {});
        });
      }
    } else {
      openInViewer(url);
    }
    return { action: 'deny' };
  });
}

function createMainWindow() {
  const cfg = config.get();
  const colors = theme();
  const options = {
    ...restoreBounds(cfg.window),
    minWidth: config.WINDOW_MIN.width,
    minHeight: config.WINDOW_MIN.height,
    show: false,
    title: 'Clipador',
    backgroundColor: colors.bg,
    titleBarStyle: 'hidden',
    titleBarOverlay: { color: colors.bg, symbolColor: colors.symbol, height: TITLEBAR_HEIGHT },
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      additionalArguments: [`--clipador-version=${app.getVersion()}`],
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webviewTag: false,
      spellcheck: false,
      devTools: !app.isPackaged,
    },
  };
  if (!app.isPackaged) options.icon = paths.asset('icon.png');
  const win = new BrowserWindow(options);
  win.painted = new Promise((resolve) => win.once('ready-to-show', resolve));

  guardNavigation(win);
  installShortcuts(win);

  const saveBounds = debounce(() => {
    if (!alive(win) || win.isMinimized() || win.isFullScreen()) return;
    config.update({ window: { ...win.getNormalBounds(), maximized: win.isMaximized() } });
  }, 500);
  for (const event of ['resize', 'move', 'maximize', 'unmaximize']) win.on(event, saveBounds);

  win.on('close', (event) => {
    if (quitting || SMOKE) return;
    const current = config.get();
    if (current.firstCloseHandled && !current.closeToTray) {
      // "Encerrar ao fechar": a janela fecha normalmente e o app sai logo depois. Chamar app.quit() daqui
      // de dentro, com o fechamento cancelado, faria o Electron desistir de sair.
      quitting = true;
      setImmediate(() => app.quit());
      return;
    }
    event.preventDefault();
    if (current.firstCloseHandled) win.hide();
    else askFirstClose(win);
  });
  win.on('closed', () => {
    if (mainWindow === win) mainWindow = null;
  });
  // Desligar ou sair da sessao do Windows: o backend nao pode ficar para tras.
  win.on('session-end', () => {
    quitting = true;
    if (recorder) recorder.emergencyStop('fim da sessão do Windows');
    if (backend) backend.stopSync();
  });
  win.webContents.on('render-process-gone', (_event, details) => {
    if (quitting || details.reason === 'clean-exit') return;
    log.warn('o processo da janela caiu:', details.reason);
    setTimeout(() => {
      if (alive(win) && phase === 'ready') win.webContents.reload();
    }, 800);
  });
  return win;
}

// Na primeira vez que a janela e fechada, pergunta uma unica vez e guarda a resposta.
async function askFirstClose(win) {
  if (askingFirstClose) return;
  askingFirstClose = true;
  try {
    const { response } = await dialog.showMessageBox(win, {
      type: 'question',
      title: 'Clipador',
      message: 'Manter o Clipador em segundo plano para publicar nos horários agendados?',
      detail: 'Em segundo plano, o Clipador fica na bandeja do Windows, perto do relógio, e continua processando '
        + 'e publicando. Você pode mudar isso depois nas configurações.',
      buttons: ['Manter em segundo plano', 'Encerrar ao fechar'],
      defaultId: 0,
      cancelId: -1, // Esc ou fechar o dialogo: nao decide nada e a janela continua aberta
      noLink: true,
    });
    if (response === 0) {
      config.update({ closeToTray: true, firstCloseHandled: true });
      if (alive(win)) win.hide();
    } else if (response === 1) {
      config.update({ closeToTray: false, firstCloseHandled: true });
      quit();
    }
  } finally {
    askingFirstClose = false;
  }
}

function applyTheme() {
  if (!alive(mainWindow)) return;
  const colors = theme();
  mainWindow.setBackgroundColor(colors.bg);
  mainWindow.setTitleBarOverlay({ color: colors.bg, symbolColor: colors.symbol, height: TITLEBAR_HEIGHT });
}

async function loadPanel() {
  const win = mainWindow;
  const url = `${appOrigin()}/`;
  for (let attempt = 1; ; attempt += 1) {
    try {
      await win.loadURL(url);
      return;
    } catch (err) {
      if (quitting || !alive(win)) return;
      if (err && err.code === 'ERR_ABORTED') return; // outra navegacao tomou o lugar desta
      if (attempt >= 3 || !backend.isUp()) throw err;
      await delay(700);
    }
  }
}

function revealMain() {
  closeSplash();
  if (SMOKE || !alive(mainWindow)) return;
  if (!revealOnReady) {
    revealOnReady = true; // iniciou com o Windows: fica na bandeja ate o usuario abrir
    return;
  }
  if (!mainWindow.isVisible() && config.get().window.maximized) mainWindow.maximize();
  mainWindow.show();
  mainWindow.focus();
}

function showMainWindow() {
  if (phase === 'ready' && alive(mainWindow)) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
    return;
  }
  revealOnReady = true;
  if (alive(splash)) {
    if (splash.isMinimized()) splash.restore();
    splash.show();
    splash.focus();
  } else {
    showSplash(splashState);
  }
}

// Bandeja e avisos pedem uma rota do painel.
function navigate(route) {
  showMainWindow();
  if (phase === 'ready' && alive(mainWindow) && typeof route === 'string' && /^\/(?!\/)/.test(route)) {
    mainWindow.webContents.send('clipador:navigate', route);
  }
}

// Gravando a tela inteira, a janela do Clipador fica fora da captura (WDA_EXCLUDEFROMCAPTURE no Windows 10 2004+):
// o painel aberto nao entra no corte. Gravando so uma janela, nao precisa.
function applyContentProtection(state) {
  const protect = !!state && state.status !== 'idle' && state.sourceKind === 'screen';
  if (protect === contentProtected || !alive(mainWindow)) return;
  try {
    mainWindow.setContentProtection(protect);
    contentProtected = protect;
  } catch (err) {
    log.warn('não foi possível proteger a janela da captura:', err.message);
  }
}

// Ponto colorido no botao da barra de tarefas enquanto grava (o mesmo do icone da bandeja).
function applyOverlay(variant, image) {
  if (!alive(mainWindow)) return;
  try {
    if (variant === 'idle' || !image) mainWindow.setOverlayIcon(null, '');
    else mainWindow.setOverlayIcon(image, variant === 'warning' ? 'Gravando com aviso' : 'Gravando a live');
  } catch (err) {
    log.warn('ícone da barra de tarefas:', err.message);
  }
}

// ------------------------------------------------------------------ partida
async function enterReady() {
  phase = 'ready';
  if (!alive(mainWindow)) mainWindow = createMainWindow();
  const win = mainWindow;
  try {
    await loadPanel();
  } catch (err) {
    showError(new BackendError('load', 'O painel não abriu',
      `A janela não conseguiu carregar o painel do Clipador (${(err && err.code) || 'erro de rede'}).`));
    return false;
  }
  if (quitting || phase !== 'ready' || !alive(win)) return false;
  await Promise.race([win.painted, delay(3000)]);
  revealMain();
  notifier.start();
  return true;
}

// Inicia (ou reinicia) o backend e abre o painel. Uma partida por vez.
function boot(startBackend = () => backend.start()) {
  if (booting) return booting;
  booting = (async () => {
    phase = 'starting';
    retryNote = '';
    if (notifier) notifier.stop();
    showSplash({ view: 'loading', text: 'Iniciando o Clipador…' }, { create: revealOnReady });
    try {
      await startBackend();
    } catch (err) {
      showError(err);
      return false;
    }
    if (quitting) return false;
    return enterReady();
  })().finally(() => {
    booting = null;
  });
  return booting;
}

// Reinicia o backend com a janela aberta (porta ou pasta de dados novas, pedido do painel).
async function restartBackend({ reload }) {
  notifier.stop();
  try {
    await backend.restart();
  } catch (err) {
    showError(err);
    throw err;
  }
  if (quitting) return;
  phase = 'ready';
  if (reload) return void (await enterReady());
  notifier.start();
}

function quit() {
  quitting = true;
  app.quit();
}

// ------------------------------------------------------------------ operacoes pedidas pelo painel
// Entrada de "iniciar com o Windows". O nome da entrada e o AppUserModelID (padrao do Electron), que e
// tambem por onde getLoginItemSettings confere se ela existe.
function loginItem() {
  // Em desenvolvimento o executavel e o proprio Electron: o caminho do app vai como argumento.
  return app.isPackaged
    ? { path: process.execPath, args: ['--hidden'] }
    : { path: process.execPath, args: [`"${app.getAppPath()}"`, '--hidden'] };
}

function getAutoStart() {
  const { path: exe, args } = loginItem();
  return app.getLoginItemSettings({ path: exe, args }).openAtLogin === true;
}

function setAutoStart(enabled) {
  app.setLoginItemSettings({ openAtLogin: enabled, ...loginItem() });
  config.update({ autoStartDefaulted: true });
  return getState();
}

// As postagens agendadas so saem com o Clipador aberto. Desligar o PC e ligar de novo sem abrir o app fazia o
// dia inteiro passar sem post (28/11/2026). Por isso, na primeira vez, o app passa a iniciar com o Windows,
// direto na bandeja; se a pessoa desligar isso depois (Configuracoes ou bandeja), a escolha dela vale.
function ensureAutoStartDefault() {
  if (SMOKE || !app.isPackaged || config.get().autoStartDefaulted) return;
  try {
    if (!getAutoStart()) {
      app.setLoginItemSettings({ openAtLogin: true, ...loginItem() });
      log.info('iniciar com o Windows ligado (padrão), para as postagens agendadas saírem com o PC ligado.');
    }
    config.update({ autoStartDefaulted: true });
  } catch (err) {
    log.warn('não foi possível ligar o início com o Windows:', err.message);
  }
}

function getState() {
  const cfg = config.get();
  const data = paths.dataPaths(cfg.dataDir);
  const gpuDir = paths.gpuDir();
  return {
    packaged: app.isPackaged,
    dataDir: data.dataDir,
    logsDir: data.logsDir,
    envFile: data.envFile,
    port: cfg.port,
    autoStart: getAutoStart(),
    closeToTray: cfg.closeToTray,
    gpu: { installed: gpuInstalled(gpuDir), dir: gpuDir, installing: gpu.installing },
  };
}

function setCloseToTray(enabled) {
  config.update({ closeToTray: enabled, firstCloseHandled: true });
  return getState();
}

async function assertPortFree(port) {
  const [v4, v6] = await Promise.all([probe(port, '127.0.0.1', 1500), probe(port, '::1', 1000)]);
  if (v4 !== 'free' || v6 !== 'free') {
    throw new UserError(`A porta ${port} já está em uso por outro programa. Escolha outra.`);
  }
}

// Dialogo de pasta + checagens. Devolve a pasta escolhida ou null se nada mudou. Nao ha uma segunda
// pergunta aqui: o painel explica as consequencias e pede a confirmacao antes de chamar chooseDataDir,
// e na tela de erro a troca e o proprio conserto.
async function pickDataDir(parent) {
  const current = config.get().dataDir;
  const picked = await dialog.showOpenDialog(parent, {
    title: 'Escolher a pasta de dados do Clipador',
    buttonLabel: 'Usar esta pasta',
    defaultPath: current,
    properties: ['openDirectory', 'createDirectory'],
  });
  if (picked.canceled || !picked.filePaths.length) return null;
  const dir = path.normalize(picked.filePaths[0]);
  if (insideInstallDir(dir)) {
    throw new UserError('Essa pasta fica dentro da pasta onde o Clipador está instalado e pode ser apagada ao '
      + 'atualizar ou desinstalar o programa. Escolha outra.');
  }
  if (dir.toLowerCase() === path.normalize(current).toLowerCase()) return null;
  if (path.parse(dir).root === dir) throw new UserError('Escolha uma pasta, não a raiz do disco.');
  if (!config.isValidDataDir(dir)) throw new UserError('O caminho dessa pasta é longo demais. Escolha outra.');
  try {
    const marker = path.join(dir, `.clipador-teste-${process.pid}`);
    fs.writeFileSync(marker, '');
    fs.unlinkSync(marker);
  } catch {
    throw new UserError('O Clipador não consegue gravar nessa pasta. Escolha outra.');
  }
  return dir;
}

function applyDataDir(dir) {
  config.update({ dataDir: dir });
  log.setDir(paths.dataPaths(dir).logsDir);
}

// Trocar a porta ou a pasta, instalar o pacote da GPU ou reiniciar o motor derrubaria a gravacao no meio.
function assertNotRecording(what) {
  if (recorder && recorder.isActive()) throw new UserError(`Pare a gravação antes de ${what}.`);
}

async function chooseDataDir() {
  assertNotRecording('trocar a pasta de dados');
  const dir = await pickDataDir(mainWindow);
  if (!dir) return { changed: false, state: getState() };
  applyDataDir(dir);
  await restartBackend({ reload: true });
  return { changed: true, state: getState() };
}

async function setPort(port) {
  if (port === config.get().port) return getState();
  assertNotRecording('trocar a porta');
  await assertPortFree(port);
  config.update({ port });
  await restartBackend({ reload: true });
  return getState();
}

async function openPath(kind) {
  const data = paths.dataPaths(config.get().dataDir);
  if (kind === 'env' && fs.existsSync(data.envFile)) {
    shell.showItemInFolder(data.envFile); // o arquivo de chaves aparece selecionado na pasta
    return;
  }
  const dir = kind === 'logs' ? data.logsDir : kind === 'exports' ? data.exportsDir : kind === 'ready' ? readyDir() : data.dataDir;
  try {
    fs.mkdirSync(dir, { recursive: true });
  } catch { /* se nao der para criar, o erro aparece ao abrir */ }
  const problem = await shell.openPath(dir);
  if (problem) throw new UserError(`Não foi possível abrir a pasta ${dir}.`);
}

// O painel so pede isto para conectar contas. Telas de autorizacao vao para o navegador padrao (exigencia
// das plataformas); qualquer outro endereco fica dentro do programa.
async function openExternal(url) {
  let host = '';
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch { /* validado no IPC; aqui so por seguranca */ }
  if (OAUTH_HOSTS.has(host) || (DEV_CONSOLE_HOSTS.has(host) && url.startsWith('https://'))) {
    await shell.openExternal(url);
    return;
  }
  if (!openInViewer(url)) throw new UserError('Não foi possível abrir este endereço.');
}

async function pickVideoFiles() {
  const picked = await dialog.showOpenDialog(mainWindow, {
    title: 'Adicionar vídeos',
    buttonLabel: 'Adicionar',
    properties: ['openFile', 'multiSelections'],
    filters: [
      { name: 'Vídeos', extensions: VIDEO_EXTENSIONS },
      { name: 'Todos os arquivos', extensions: ['*'] },
    ],
  });
  return picked.canceled ? [] : picked.filePaths;
}

async function installGpuPack() {
  assertNotRecording('instalar a aceleração NVIDIA');
  if (gpu.installing) return { ok: false, message: 'A instalação da aceleração NVIDIA já está em andamento.' };
  const runtime = paths.resolveRuntime();
  const gpuDir = paths.gpuDir();
  const send = (line) => {
    if (alive(mainWindow)) mainWindow.webContents.send('clipador:gpu-progress', line);
  };
  // Reinstalacao: as bibliotecas antigas podem estar em uso pelo backend, e arquivo em uso nao se troca.
  if (gpuInstalled(gpuDir) && backend.state === 'running') {
    send('Parando o serviço do Clipador para atualizar as bibliotecas…');
    await backend.stop();
  }
  const result = await gpu.install({ python: runtime.python, gpuDir, packaged: runtime.packaged, onLine: send });
  if (quitting) return result;
  if (result.ok || !backend.isUp()) {
    send('Reiniciando o serviço do Clipador…');
    try {
      await restartBackend({ reload: false });
    } catch (err) {
      return { ok: false, message: err && err.userFacing ? err.message : 'O Clipador não conseguiu reiniciar.' };
    }
    if (result.ok) {
      return { ok: true, message: 'Aceleração NVIDIA instalada. O Clipador já está usando a placa de vídeo.' };
    }
  }
  return result;
}

const panelApp = {
  isTrustedPanel(event) {
    try {
      const frame = event.senderFrame;
      return alive(mainWindow) && event.sender === mainWindow.webContents
        && !!frame && frame === mainWindow.webContents.mainFrame && isAppUrl(frame.url);
    } catch {
      return false;
    }
  },
  getState,
  setAutoStart,
  setCloseToTray,
  chooseDataDir,
  setPort,
  openPath,
  openExternal,
  pickVideoFiles,
  restartBackend: () => {
    assertNotRecording('reiniciar o motor');
    return restartBackend({ reload: false });
  },
  installGpuPack,
  listCaptureSources: () => recorder.listSources(),
  capturePreview: (sourceId) => recorder.preview(sourceId),
  startRecording: (opts) => recorder.start(opts),
  resumeRecording: (opts) => recorder.resumeRecording(opts),
  stopRecording: () => recorder.stop('stopped'),
  // pelo painel: o proprio painel mostra a confirmacao (sem aviso nativo)
  markMoment: (opts) => recorder.markMoment({ ...opts, source: 'panel' }),
  undoMark: () => recorder.undoMark(),
  getRecording: () => recorder.state(),
};

const splashApp = {
  isTrustedSplash(event) {
    try {
      const frame = event.senderFrame;
      // A janela nunca sai da pagina de abertura (will-navigate e cancelado e nao ha janelas novas).
      return alive(splash) && event.sender === splash.webContents
        && !!frame && frame === splash.webContents.mainFrame
        && !!splash.loadedUrl && frame.url === splash.loadedUrl;
    } catch {
      return false;
    }
  },
  getSplashState: () => splashState,
  openPath,
  quit,
  // As partidas abaixo nao sao aguardadas: a propria janela acompanha o andamento pelo estado.
  retryStart() {
    boot(() => backend.restart());
  },
  async setPortFromSplash(port) {
    if (port !== config.get().port) {
      await assertPortFree(port);
      config.update({ port });
    }
    boot(() => backend.restart());
  },
  async chooseDataDirFromSplash() {
    const dir = await pickDataDir(splash);
    if (!dir) return;
    applyDataDir(dir);
    boot(() => backend.restart());
  },
};

// ------------------------------------------------------------------ teste de fumaca (npm run smoke)
async function finishSmoke(ok, lines) {
  if (smokeDone) return;
  smokeDone = true;
  clearTimeout(smokeTimer);
  quitting = true;
  const tail = ok || !backend ? [] : backend.tail(40);
  const report = { ok, at: new Date().toISOString(), electron: process.versions.electron, lines, backendLog: tail };
  try {
    fs.mkdirSync(SMOKE_DIR, { recursive: true });
    fs.writeFileSync(path.join(SMOKE_DIR, 'smoke-result.json'), JSON.stringify(report, null, 2), 'utf8');
  } catch { /* o resultado tambem sai no console */ }
  for (const line of lines) console.log(`[smoke] ${line}`);
  if (tail.length) console.log(`[smoke] últimas linhas do backend:\n${tail.join('\n')}`);
  console.log(ok ? '[smoke] OK' : '[smoke] FALHOU');
  if (notifier) notifier.stop();
  if (alive(testPattern)) testPattern.destroy();
  if (backend) backend.stopSync();
  if (tray) tray.destroy();
  await delay(600); // o Windows leva um instante para soltar os arquivos do backend
  try {
    if (smokeRunDir) fs.rmSync(smokeRunDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
  } catch { /* fica na pasta temporaria; a proxima execucao limpa */ }
  app.exit(ok ? 0 : 1);
}

async function runSmoke() {
  smokeTimer = setTimeout(() => {
    finishSmoke(false, [`tempo esgotado: o teste não terminou em ${SMOKE_TIMEOUT_MS / 1000} s (fase: ${phase})`]);
  }, SMOKE_TIMEOUT_MS);
  try {
    // Restos de uma execucao anterior interrompida.
    await backend.killStale();
    for (const name of fs.readdirSync(SMOKE_DIR)) {
      const old = path.join(SMOKE_DIR, name);
      if (name.startsWith('run-') && old !== smokeRunDir) fs.rmSync(old, { recursive: true, force: true });
    }
    const cfg = config.get();
    const lines = [`backend em ${appOrigin()} com dados em ${cfg.dataDir}`];
    const started = await boot();
    if (!started) throw new Error(`${splashState.title || 'o backend não iniciou'}: ${splashState.message || ''}`);
    lines.push('backend respondeu em /api/health');
    const { runChecks } = require('./smoke');
    const result = await runChecks({
      win: mainWindow,
      origin: appOrigin(),
      port: cfg.port,
      dataDir: cfg.dataDir,
      version: app.getVersion(),
      notifier,
      api,
      tray,
      recorder,
      backend,
      isContentProtected: () => contentProtected,
      // janela "Clipador · padrao de teste" (2.0): a fonte sintetica gravada pelo proprio gravador
      openTestPattern: (options) => {
        const { createTestPattern } = require('./test-pattern');
        if (alive(testPattern)) testPattern.destroy();
        testPattern = createTestPattern(options);
        return testPattern;
      },
      openInViewer,
      viewerWindow: () => viewerWindow,
      isOAuthHost: (host) => OAUTH_HOSTS.has(host),
      // A janela de abertura nao aparece no teste (showSplash nao a cria); aqui ela e aberta oculta.
      openSplash: () => {
        if (!alive(splash)) splash = createSplash();
        return splash;
      },
      closeSplash,
    });
    await finishSmoke(true, [...lines, ...result.steps, `título da página: ${result.title}`]);
  } catch (err) {
    await finishSmoke(false, [`motivo: ${err && err.message ? err.message : String(err)}`]);
  }
}

// ------------------------------------------------------------------ inicio do app
async function onReady() {
  Menu.setApplicationMenu(null);
  const userData = app.getPath('userData');

  if (SMOKE) {
    smokeRunDir = path.join(SMOKE_DIR, `run-${Date.now()}`);
    paths.setGpuDir(path.join(smokeRunDir, 'gpu'));
    config.init(userData, {
      persist: false,
      // CLIPADOR_SMOKE_DATA_DIR: usa uma pasta de dados de teste existente (capturas de tela com dados reais)
      overrides: {
        port: SMOKE_PORT,
        dataDir: process.env.CLIPADOR_SMOKE_DATA_DIR || path.join(smokeRunDir, 'data'),
        firstCloseHandled: true,
      },
    });
  } else {
    config.init(userData);
  }
  log.setDir(paths.dataPaths(config.get().dataDir).logsDir);
  log.info(`Clipador ${app.getVersion()} · Electron ${process.versions.electron} · `
    + `${app.isPackaged ? 'empacotado' : 'desenvolvimento'}${SMOKE ? ' · teste de fumaça' : ''}`);

  backend = new BackendManager({
    getSettings: backendSettings,
    pidFile: path.join(userData, 'backend.pid'),
    allowReuse: !app.isPackaged && !SMOKE, // conveniencia de desenvolvimento
  });
  backend.on('status', onBackendStatus);
  backend.on('recovered', () => {
    log.info('o backend voltou depois de uma queda.');
    // a gravacao continuou: os trechos e as marcas que o backend perdeu vao de novo
    if (recorder) recorder.resync();
  });
  backend.on('failed', showError);

  gpu = new GpuInstaller();
  api = createApi(appOrigin, () => ({ [DESKTOP_HEADER]: DESKTOP_TOKEN }));
  notifier = new Notifier({
    api,
    storeFile: path.join(userData, 'avisos-mostrados.json'),
    getDataKey: () => config.get().dataDir,
    iconPath: paths.asset('icon.png'),
    onOpen: navigate,
    muted: SMOKE,
    quietMode: () => (recorder ? recorder.noticeMode() : 'none'),
  });
  recorder = new LiveRecorder({
    api,
    getDataDir: () => config.get().dataDir,
    notify: (notice) => notifier.show(notice),
    flash: () => {
      if (tray) tray.flash();
    },
    ffprobe: paths.resolveRuntime().ffprobe || 'ffprobe',
    onChange: (state) => {
      if (alive(mainWindow)) mainWindow.webContents.send('clipador:recording', JSON.stringify(state));
      applyContentProtection(state);
      if (tray) tray.setRecording(state);
    },
  });
  // A placa de video reiniciou: o gravador confere se a captura continua e, se nao, reconecta.
  app.on('child-process-gone', (_event, details) => {
    if (details && details.type === 'GPU') recorder.onGpuGone(details);
  });
  tray = createTray({
    iconPath: paths.asset('tray.png'),
    api,
    onIcon: applyOverlay,
    recording: {
      open: () => navigate('/gravar'),
      mark: (preset, label) => recorder.markMoment({ preset, label, source: 'tray' })
        .catch((err) => notifier.show({ title: 'Não foi possível marcar', body: err.message })),
      undo: () => recorder.undoMark()
        .catch((err) => notifier.show({ title: 'Não foi possível desfazer', body: err.message })),
      stop: () => recorder.stop('stopped').catch((err) => log.warn('parar a gravação pela bandeja:', err.message)),
    },
    showWindow: showMainWindow,
    openDataDir: () => openPath('data').catch((err) => log.warn(err.message)),
    getAutoStart,
    setAutoStart,
    quit,
    notify: (notice) => notifier.show(notice),
  });

  registerPanelIpc(panelApp);
  registerSplashIpc(splashApp);
  hardenSession();
  nativeTheme.on('updated', applyTheme);

  // O painel muda a cada versao do app; sem o cache HTTP a janela nunca fica com um index.html antigo.
  await session.defaultSession.clearCache().catch(() => {});

  if (SMOKE) await runSmoke();
  else {
    ensureAutoStartDefault();
    await boot();
  }
}

process.on('uncaughtException', (err) => {
  log.error('erro não tratado no processo principal:', err);
  if (SMOKE) finishSmoke(false, [`erro não tratado: ${err && err.message}`]);
});
process.on('unhandledRejection', (reason) => {
  log.error('promessa rejeitada sem tratamento:', reason instanceof Error ? reason : String(reason));
});

if (!app.requestSingleInstanceLock()) {
  // Ja existe um Clipador aberto: ele recebe o evento second-instance e mostra a janela.
  if (SMOKE) {
    console.log('[smoke] FALHOU\n[smoke] motivo: já existe um teste de fumaça em execução.');
    app.exit(1);
  } else {
    app.quit();
  }
} else {
  app.on('second-instance', () => showMainWindow());
  app.on('before-quit', (event) => {
    quitting = true;
    // Sair no meio de uma live: fecha os trechos e avisa o backend antes de desligar tudo.
    if (recorder && recorder.isActive()) {
      event.preventDefault();
      recorder.stop('stopped').catch((err) => log.warn('parar a gravação ao sair:', err.message))
        .finally(() => app.quit());
    }
  });
  app.on('will-quit', () => {
    if (notifier) notifier.stop();
    if (gpu) gpu.kill();
    if (backend) backend.stopSync();
    if (tray) tray.destroy();
  });
  // O app continua na bandeja com a janela fechada; so sai por "Sair" ou "Encerrar ao fechar".
  app.on('window-all-closed', () => {});
  app.whenReady().then(onReady).catch((err) => {
    log.error('falha ao iniciar:', err);
    if (backend) backend.stopSync();
    app.exit(1);
  });
}
