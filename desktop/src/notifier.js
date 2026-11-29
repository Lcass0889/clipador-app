'use strict';
// Avisos nativos do Windows (contrato, secao 8): a cada 30 s consulta as notificacoes nao lidas do painel
// e mostra as novas de nivel "action" ou "warning". Clicar abre a janela na rota do aviso.
// Durante a gravacao de live (C3): avisos sempre sem som; gravando a tela inteira, nenhum balao (entraria no
// video). Os avisos do painel esperam a gravacao acabar; o menu da bandeja e os avisos do Windows nao ficam
// protegidos da captura.

const { Notification, nativeImage } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const log = require('./log');

const POLL_MS = 30_000;
const FIRST_POLL_MS = 6_000;
const MAX_REMEMBERED = 500;
const MAX_PER_POLL = 3;
const LEVELS = new Set(['action', 'warning']);

function clip(text, max) {
  const value = String(text || '').replace(/\s+/g, ' ').trim();
  return value.length > max ? value.slice(0, max - 1) + '…' : value;
}

class Notifier {
  // api: createApi(); storeFile: onde lembrar os avisos ja mostrados; getDataKey: identifica o banco atual
  // (os ids recomecam quando a pasta de dados muda); onOpen(link): foca a janela e navega.
  // quietMode(): 'none' | 'silent' (sem som) | 'hidden' (nenhum balao), decidido pelo gravador.
  constructor({ api, storeFile, getDataKey, iconPath, onOpen, muted, quietMode }) {
    this._api = api;
    this._storeFile = storeFile;
    this._getDataKey = getDataKey;
    this._icon = nativeImage.createFromPath(iconPath);
    this._onOpen = onOpen;
    this._muted = muted === true;
    this._quietMode = typeof quietMode === 'function' ? quietMode : () => 'none';
    this.shown = 0; // contador de avisos mostrados (o teste de fumaca confere)
    this._seen = new Set();
    this._seenKey = null;
    this._live = new Set();
    this._timer = null;
    this._first = null;
    this._busy = false;
  }

  start() {
    this.stop();
    if (this._muted) return; // teste de fumaca: as consultas sao feitas na mao
    this._first = setTimeout(() => this.pollOnce(), FIRST_POLL_MS);
    this._timer = setInterval(() => this.pollOnce(), POLL_MS);
  }

  stop() {
    clearTimeout(this._first);
    clearInterval(this._timer);
    this._first = null;
    this._timer = null;
  }

  quietMode() {
    try {
      const mode = this._quietMode();
      return mode === 'silent' || mode === 'hidden' ? mode : 'none';
    } catch {
      return 'none';
    }
  }

  // Aviso nativo generico. onClick e opcional; silent tira o som.
  show({ title, body, onClick, silent }) {
    const mode = this.quietMode();
    if (mode === 'hidden') return false;
    if (this._muted || !Notification.isSupported()) return false;
    try {
      const toast = new Notification({ title: clip(title, 120) || 'Clipador', body: clip(body, 240), icon: this._icon,
        silent: silent === true || mode === 'silent' });
      // Guarda a referencia enquanto o aviso estiver visivel; sem isso o clique se perde.
      this._live.add(toast);
      if (this._live.size > 20) this._live.delete(this._live.values().next().value);
      toast.on('click', () => {
        this._live.delete(toast);
        if (onClick) onClick();
      });
      toast.on('close', () => this._live.delete(toast));
      toast.on('failed', (_event, error) => {
        this._live.delete(toast);
        log.warn('aviso nativo falhou:', String(error));
      });
      toast.show();
      this.shown += 1;
      return true;
    } catch (err) {
      log.warn('não foi possível mostrar o aviso nativo:', err.message);
      return false;
    }
  }

  // Uma consulta. Devolve { status, fresh } (status 0 = backend fora do ar; 401 = sem login; -2 = adiada).
  async pollOnce() {
    if (this._busy) return { status: -1, fresh: 0 };
    // gravando a tela inteira: os avisos ficam para depois (continuam nao lidos no painel)
    if (this.quietMode() === 'hidden') return { status: -2, fresh: 0 };
    this._busy = true;
    try {
      let res;
      try {
        res = await this._api.request('/api/notifications?unread=true');
      } catch {
        return { status: 0, fresh: 0 };
      }
      if (res.status !== 200) return { status: res.status, fresh: 0 };
      let list;
      try {
        list = await res.json();
      } catch {
        return { status: res.status, fresh: 0 };
      }
      if (!Array.isArray(list)) return { status: res.status, fresh: 0 };

      this._loadSeen();
      const fresh = list
        .filter((n) => n && Number.isInteger(n.id) && LEVELS.has(n.level) && !this._seen.has(n.id))
        .sort((a, b) => a.id - b.id);
      if (!fresh.length) return { status: res.status, fresh: 0 };
      for (const n of fresh) this._seen.add(n.id);
      this._saveSeen();

      if (fresh.length > MAX_PER_POLL) {
        this.show({
          title: `${fresh.length} avisos novos no Clipador`,
          body: fresh.slice(-3).map((n) => clip(n.title, 70)).join(' · '),
          onClick: () => this._onOpen('/notificacoes'),
        });
      } else {
        for (const n of fresh) {
          this.show({ title: n.title, body: n.body, onClick: () => this._onOpen(this._link(n.link)) });
        }
      }
      return { status: res.status, fresh: fresh.length };
    } finally {
      this._busy = false;
    }
  }

  // So rotas internas do painel; qualquer outra coisa cai na lista de notificacoes.
  _link(link) {
    return typeof link === 'string' && /^\/(?!\/)[^\s\\]{0,300}$/.test(link) ? link : '/notificacoes';
  }

  _loadSeen() {
    const key = this._getDataKey();
    if (this._seenKey === key) return;
    this._seenKey = key;
    this._seen = new Set();
    try {
      const saved = JSON.parse(fs.readFileSync(this._storeFile, 'utf8'));
      if (saved && saved.key === key && Array.isArray(saved.ids)) {
        for (const id of saved.ids) if (Number.isInteger(id)) this._seen.add(id);
      }
    } catch { /* primeira vez ou arquivo ilegivel: comeca vazio */ }
  }

  _saveSeen() {
    const ids = [...this._seen].sort((a, b) => a - b).slice(-MAX_REMEMBERED);
    this._seen = new Set(ids);
    try {
      fs.mkdirSync(path.dirname(this._storeFile), { recursive: true });
      fs.writeFileSync(this._storeFile, JSON.stringify({ key: this._seenKey, ids }), 'utf8');
    } catch (err) {
      log.warn('não foi possível gravar a lista de avisos mostrados:', err.message);
    }
  }
}

module.exports = { Notifier };
