'use strict';
// Tela de abertura e de erro. O estado vem do processo principal:
//   { view: 'loading', text }
//   { view: 'error', kind, title, message, log: [linhas], port }

(function () {
  const api = window.splash;
  const el = (id) => document.getElementById(id);

  const loading = el('loading');
  const error = el('error');
  const status = el('status');
  const feedback = el('feedback');
  const portForm = el('port-form');
  const portInput = el('port-input');
  const buttons = ['retry', 'open-logs', 'change-port', 'change-data-dir', 'quit'].map(el);

  function setBusy(busy) {
    for (const button of buttons) button.disabled = busy;
    for (const control of portForm.elements) control.disabled = busy;
  }

  function showFeedback(text) {
    feedback.textContent = text || '';
    feedback.hidden = !text;
  }

  function closePortForm() {
    portForm.hidden = true;
    el('change-port').hidden = false;
  }

  function render(state) {
    if (!state || typeof state !== 'object') return;
    setBusy(false);
    if (state.view !== 'error') {
      status.textContent = state.text || 'Iniciando o Clipador…';
      error.hidden = true;
      loading.hidden = false;
      return;
    }
    el('error-title').textContent = state.title || 'O Clipador não conseguiu iniciar';
    el('error-message').textContent = state.message || '';
    const log = el('error-log');
    log.textContent = Array.isArray(state.log) ? state.log.join('\n') : '';
    el('change-data-dir').hidden = state.kind !== 'data-dir';
    if (Number.isInteger(state.port)) portInput.value = String(state.port);
    showFeedback('');
    closePortForm();
    loading.hidden = true;
    error.hidden = false;
    log.scrollTop = log.scrollHeight;
    el('retry').focus();
  }

  // Roda uma acao do processo principal; em caso de falha, mostra a mensagem e libera os botoes.
  async function run(action) {
    showFeedback('');
    setBusy(true);
    try {
      await action();
    } catch (err) {
      showFeedback(err && err.message ? err.message : 'Não foi possível concluir.');
    }
    setBusy(false);
  }

  el('retry').addEventListener('click', () => run(() => api.retry()));
  el('open-logs').addEventListener('click', () => run(() => api.openLogs()));
  el('change-data-dir').addEventListener('click', () => run(() => api.chooseDataDir()));
  el('quit').addEventListener('click', () => run(() => api.quit()));

  el('change-port').addEventListener('click', () => {
    showFeedback('');
    portForm.hidden = false;
    el('change-port').hidden = true;
    portInput.focus();
    portInput.select();
  });
  el('port-cancel').addEventListener('click', () => {
    closePortForm();
    el('change-port').focus();
  });
  portForm.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      closePortForm();
      el('change-port').focus();
    }
  });
  portForm.addEventListener('submit', (event) => {
    event.preventDefault();
    const port = Number(portInput.value);
    if (!Number.isInteger(port) || port < 1024 || port > 65535) {
      showFeedback('Escolha uma porta entre 1024 e 65535.');
      portInput.focus();
      return;
    }
    run(() => api.setPort(port));
  });

  if (!api) return;
  api.onState(render);
  api.getState().then(render).catch(() => {});
})();
