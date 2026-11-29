// Barra de titulo do app desktop (contrato, secao 6): faixa de 40 px no topo da janela, regiao de arrasto.
// Os botoes de minimizar, maximizar e fechar sao os nativos do Windows, desenhados por cima do canto direito;
// aqui so se reserva o espaco deles. No navegador (modo web) esta barra nao e renderizada.
import { createContext, useContext, useEffect, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Icon } from "./Icon";

export interface TitlebarBack {
  to: string;
  label: string;
}

/** Deixa o cabecalho da pagina entregar o "voltar" para a barra de titulo (so existe no desktop). */
export const TitlebarBackContext = createContext<((back: TitlebarBack | null) => void) | null>(null);

/**
 * Publica o "voltar" da pagina na barra de titulo. Devolve true quando a barra assumiu o link,
 * para o cabecalho nao mostrar o mesmo link duas vezes.
 */
export function useTitlebarBack(back: TitlebarBack | undefined): boolean {
  const setBack = useContext(TitlebarBackContext);
  const to = back?.to;
  const label = back?.label;
  useEffect(() => {
    if (!setBack) return;
    setBack(to && label ? { to, label } : null);
    return () => setBack(null);
  }, [setBack, to, label]);
  return setBack != null;
}

interface Props {
  /** Nome da secao aberta. */
  section?: string;
  back?: TitlebarBack | null;
  /** Sem a coluna lateral por baixo (login, carregamento, erro). */
  plain?: boolean;
  /** Controles extras a direita, antes do espaco dos botoes nativos. */
  children?: ReactNode;
  /** Pilulas de estado (tarefas em andamento, automacao pausada), logo depois do nome da secao. */
  status?: ReactNode;
}

export function Titlebar({ section, back, plain, children, status }: Props) {
  return (
    <header className={`titlebar ${plain ? "titlebar-plain" : ""}`}>
      <div className="titlebar-brand">
        <span className="brand-mark" aria-hidden="true" />
        Clipador
      </div>
      <div className="titlebar-main">
        {back && (
          <>
            <Link to={back.to} className="titlebar-back" title={`Voltar para ${back.label}`}>
              <Icon name="chevron-left" size={15} />
              <span>{back.label}</span>
            </Link>
            <span className="titlebar-sep" aria-hidden="true">
              /
            </span>
          </>
        )}
        {section && <span className={`titlebar-section ${back ? "is-current" : ""}`}>{section}</span>}
        {status && <div className="titlebar-status">{status}</div>}
      </div>
      {children && <div className="titlebar-actions">{children}</div>}
    </header>
  );
}
