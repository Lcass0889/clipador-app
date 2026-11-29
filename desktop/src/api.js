'use strict';
// Chamadas a API do backend feitas pelo processo principal (bandeja e notificacoes).
// Usa o fetch da sessao da janela, entao o cookie de login do painel vai junto.

const { session } = require('electron');

// getHeaders: cabecalhos fixos de todo pedido (o segredo que identifica o programa para o backend).
function createApi(getOrigin, getHeaders = () => ({})) {
  function request(pathname, init = {}) {
    return session.defaultSession.fetch(getOrigin() + pathname, {
      credentials: 'include',
      cache: 'no-store',
      signal: AbortSignal.timeout(10_000),
      ...init,
      headers: { ...getHeaders(), ...(init.headers || {}) },
    });
  }

  function sendJson(method, pathname, body) {
    return request(pathname, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  }

  return { request, sendJson };
}

module.exports = { createApi };
