'use strict';
// Erros cuja mensagem (em portugues) pode ser mostrada ao usuario como esta.

class UserError extends Error {
  constructor(message) {
    super(message);
    this.name = 'UserError';
    this.userFacing = true;
  }
}

// Falha ao iniciar ou manter o backend. `kind` decide o que a tela de erro oferece.
class BackendError extends Error {
  constructor(kind, title, message) {
    super(message);
    this.name = 'BackendError';
    this.kind = kind;
    this.title = title;
    this.userFacing = true;
  }
}

module.exports = { UserError, BackendError };
