// Navegacao pedida por codigo (bandeja, notificacao, arquivo solto na janela) nao passa pelos links
// da pagina. Uma tela com alteracoes nao salvas registra aqui um guarda para poder perguntar antes de sair.

type Guard = (proceed: () => void) => void;
let guard: Guard | null = null;

/** Registra o guarda da tela atual; devolve a funcao que o remove. */
export function setNavGuard(next: Guard): () => void {
  guard = next;
  return () => {
    if (guard === next) guard = null;
  };
}

/** Executa `go` na hora, ou entrega ao guarda registrado para ele decidir. */
export function guardedNavigate(go: () => void) {
  if (guard) guard(go);
  else go();
}
