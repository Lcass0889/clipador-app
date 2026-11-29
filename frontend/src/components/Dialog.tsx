import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./Icon";

interface Props {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  size?: "sm" | "md" | "lg";
  /** Quando true, clicar fora e Esc não fecham (ex.: requisição em andamento). */
  locked?: boolean;
  /** "alertdialog" para confirmações que pedem uma resposta antes de continuar. */
  role?: "dialog" | "alertdialog";
}

const FOCUSABLE =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
let openCount = 0;

/** Janela modal: prende o foco, fecha com Esc ou clique fora e devolve o foco ao fechar. */
export function Dialog({ title, onClose, children, footer, size = "md", locked, role = "dialog" }: Props) {
  const boxRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const lockedRef = useRef(locked);
  lockedRef.current = locked;
  // Quem tinha o foco antes de abrir. Guardado na primeira renderização: um botão com autoFocus dentro da
  // janela já teria tomado o foco quando o efeito abaixo roda, e o foco não voltaria para quem abriu.
  const [opener] = useState(() => document.activeElement as HTMLElement | null);

  useEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    const previous = opener && !box.contains(opener) ? opener : (document.activeElement as HTMLElement | null);
    if (!box.contains(document.activeElement)) {
      const first = box.querySelector<HTMLElement>(
        ".dialog-body input:not([disabled]), .dialog-body select:not([disabled]), .dialog-body textarea:not([disabled])",
      );
      (first ?? box).focus();
    }
    openCount += 1;
    document.body.classList.add("has-dialog");
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        if (!lockedRef.current) onCloseRef.current();
        return;
      }
      if (e.key !== "Tab") return;
      const items = Array.from(box.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => el.offsetParent !== null);
      if (items.length === 0) {
        e.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      if (e.shiftKey && (document.activeElement === first || document.activeElement === box)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    box.addEventListener("keydown", onKey);
    return () => {
      box.removeEventListener("keydown", onKey);
      openCount -= 1;
      if (openCount === 0) document.body.classList.remove("has-dialog");
      // só devolve o foco quando a janela saiu mesmo da página (a remontagem de teste do React em
      // desenvolvimento roda esta limpeza com a janela ainda aberta, e tiraria o foco do botão inicial)
      if (!box.isConnected) previous?.focus?.();
    };
  }, []);

  return createPortal(
    <div
      className="dialog-overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !locked) onClose();
      }}
    >
      <div ref={boxRef} className={`dialog dialog-${size}`} role={role} aria-modal="true" aria-label={title} tabIndex={-1}>
        <header className="dialog-head">
          <h2>{title}</h2>
          <button type="button" className="icon-btn" onClick={onClose} disabled={locked} aria-label="Fechar">
            <Icon name="x" size={16} />
          </button>
        </header>
        <div className="dialog-body">{children}</div>
        {footer && <footer className="dialog-foot">{footer}</footer>}
      </div>
    </div>,
    document.body,
  );
}
