// Controles básicos da interface. Todo campo tem rótulo visível; botões ficam desabilitados durante a requisição.
import {
  useEffect,
  useId,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type KeyboardEvent,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";
import { Link, useLocation } from "react-router-dom";
import type { Tone } from "../format";
import { Icon, type IconName } from "./Icon";
import { useTitlebarBack } from "./Titlebar";

type Variant = "default" | "primary" | "ghost" | "danger";

function btnClass(variant: Variant, size: "sm" | "md", extra?: string) {
  return ["btn", `btn-${variant}`, size === "sm" ? "btn-sm" : "", extra ?? ""].filter(Boolean).join(" ");
}

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: Variant;
  size?: "sm" | "md";
  busy?: boolean;
  icon?: IconName;
}
export function Button({ variant = "default", size = "md", busy, icon, children, className, disabled, type = "button", ...rest }: ButtonProps) {
  return (
    <button type={type} className={btnClass(variant, size, className)} disabled={disabled || busy} aria-busy={busy || undefined} {...rest}>
      {busy ? <span className="spinner" aria-hidden="true" /> : icon ? <Icon name={icon} size={size === "sm" ? 14 : 16} /> : null}
      {children != null && <span>{children}</span>}
    </button>
  );
}

interface ButtonLinkProps {
  to?: string;
  href?: string;
  download?: boolean;
  external?: boolean;
  variant?: Variant;
  size?: "sm" | "md";
  icon?: IconName;
  children: ReactNode;
  className?: string;
  title?: string;
}
/** Mesma aparência de botão para navegação interna (to) ou arquivos/links externos (href). */
export function ButtonLink({ to, href, download, external, variant = "default", size = "md", icon, children, className, title }: ButtonLinkProps) {
  const cls = btnClass(variant, size, className);
  const inner = (
    <>
      {icon && <Icon name={icon} size={size === "sm" ? 14 : 16} />}
      <span>{children}</span>
    </>
  );
  if (to) {
    return (
      <Link to={to} className={cls} title={title}>
        {inner}
      </Link>
    );
  }
  return (
    <a href={href} className={cls} title={title} download={download || undefined} {...(external ? { target: "_blank", rel: "noreferrer" } : {})}>
      {inner}
    </a>
  );
}

export function IconButton({
  icon,
  label,
  className,
  size = "md",
  ...rest
}: { icon: IconName; label: string; size?: "sm" | "md" } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      className={["icon-btn", size === "sm" ? "icon-btn-sm" : "", className ?? ""].filter(Boolean).join(" ")}
      aria-label={label}
      title={label}
      {...rest}
    >
      <Icon name={icon} size={size === "sm" ? 14 : 16} />
    </button>
  );
}

/** Tecla de atalho, como em "Ctrl" + "S". */
export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="kbd">{children}</kbd>;
}

// ---------------------------------------------------------------------------- campos
export function Field({ label, hint, children, className }: { label: ReactNode; hint?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <label className={`field ${className ?? ""}`}>
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  );
}

interface TextInputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "onChange" | "value"> {
  value: string;
  onChange: (value: string) => void;
}
export function TextInput({ value, onChange, className, ...rest }: TextInputProps) {
  return <input className={`input ${className ?? ""}`} value={value} onChange={(e) => onChange(e.target.value)} {...rest} />;
}

interface NumberInputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, "onChange" | "value" | "min" | "max" | "step"> {
  value: number | null | undefined;
  onChange: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
}
const parseNum = (text: string) => {
  const n = Number(text.replace(",", "."));
  return text.trim() === "" || !Number.isFinite(n) ? null : n;
};
/** Campo numérico que aceita digitação parcial e só limita a faixa ao sair do campo. */
export function NumberInput({ value, onChange, min, max, step = 1, className, ...rest }: NumberInputProps) {
  const [text, setText] = useState(value == null || Number.isNaN(value) ? "" : String(value));
  useEffect(() => {
    setText((current) => (parseNum(current) === value ? current : value == null || Number.isNaN(value) ? "" : String(value)));
  }, [value]);
  const limit = (n: number) => Math.min(max ?? Infinity, Math.max(min ?? -Infinity, n));
  return (
    <input
      className={`input input-num ${className ?? ""}`}
      type="number"
      inputMode="decimal"
      value={text}
      min={min}
      max={max}
      step={step}
      onChange={(e) => {
        setText(e.target.value);
        const n = parseNum(e.target.value);
        if (n != null && n === limit(n)) onChange(n);
      }}
      onBlur={() => {
        const n = parseNum(text);
        if (n == null) {
          setText(value == null ? "" : String(value));
        } else if (n !== limit(n)) {
          setText(String(limit(n)));
          onChange(limit(n));
        }
      }}
      {...rest}
    />
  );
}

interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "onChange" | "value"> {
  value: string;
  onChange: (value: string) => void;
  options?: { value: string; label: string; disabled?: boolean }[];
}
export function Select({ value, onChange, options, children, className, ...rest }: SelectProps) {
  return (
    <select className={`input select ${className ?? ""}`} value={value} onChange={(e) => onChange(e.target.value)} {...rest}>
      {options?.map((o) => (
        <option key={o.value} value={o.value} disabled={o.disabled}>
          {o.label}
        </option>
      ))}
      {children}
    </select>
  );
}

interface TextareaProps extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "onChange" | "value"> {
  value: string;
  onChange: (value: string) => void;
}
export function Textarea({ value, onChange, className, rows = 3, ...rest }: TextareaProps) {
  return <textarea className={`input textarea ${className ?? ""}`} rows={rows} value={value} onChange={(e) => onChange(e.target.value)} {...rest} />;
}

export function Checkbox({
  label,
  checked,
  onChange,
  disabled,
  hint,
}: {
  label: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  hint?: ReactNode;
}) {
  return (
    <label className={`check ${disabled ? "is-disabled" : ""}`}>
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>
        {label}
        {hint && <span className="field-hint">{hint}</span>}
      </span>
    </label>
  );
}

export function Switch({
  label,
  checked,
  onChange,
  disabled,
  hint,
  big,
}: {
  label: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  hint?: ReactNode;
  big?: boolean;
}) {
  return (
    <label className={`switch ${big ? "switch-big" : ""} ${disabled ? "is-disabled" : ""}`}>
      <input type="checkbox" role="switch" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="switch-track" aria-hidden="true" />
      <span>
        <span className="switch-label">{label}</span>
        {hint && <span className="field-hint">{hint}</span>}
      </span>
    </label>
  );
}

export function RangeField({
  label,
  value,
  onChange,
  min,
  max,
  step,
  format,
  hint,
  disabled,
}: {
  label: ReactNode;
  value: number;
  onChange: (value: number) => void;
  min: number;
  max: number;
  step: number;
  format?: (value: number) => string;
  hint?: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label className="field">
      <span className="field-label field-label-row">
        <span>{label}</span>
        <output className="num">{format ? format(value) : value}</output>
      </span>
      <input type="range" className="range" value={value} min={min} max={max} step={step} disabled={disabled} onChange={(e) => onChange(Number(e.target.value))} />
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  );
}

const HEX = /^#[0-9a-fA-F]{6}$/;
export function ColorField({ label, value, onChange, allowEmpty }: { label: string; value: string; onChange: (value: string) => void; allowEmpty?: boolean }) {
  const [text, setText] = useState(value);
  useEffect(() => setText(value), [value]);
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      <span className="color-field">
        <input type="color" aria-label={`${label}: escolher cor`} value={HEX.test(value) ? value : "#000000"} onChange={(e) => onChange(e.target.value.toUpperCase())} />
        <input
          className="input"
          aria-label={`${label}: código hexadecimal`}
          value={text}
          placeholder={allowEmpty ? "padrão" : "#FFFFFF"}
          maxLength={7}
          onChange={(e) => {
            const v = e.target.value.trim();
            setText(v);
            if (HEX.test(v)) onChange(v.toUpperCase());
            else if (allowEmpty && v === "") onChange("");
          }}
          onBlur={() => setText(value)}
        />
      </span>
    </div>
  );
}

/** Lista de itens curtos (palavras, hashtags, horários) com adicionar e remover. */
export function ChipsInput({
  label,
  values,
  onChange,
  placeholder,
  hint,
  normalize,
  inputType = "text",
  addLabel = "Adicionar",
}: {
  label: string;
  values: string[];
  onChange: (values: string[]) => void;
  placeholder?: string;
  hint?: ReactNode;
  normalize?: (raw: string) => string | null;
  inputType?: "text" | "time";
  addLabel?: string;
}) {
  const [draft, setDraft] = useState("");
  const inputId = useId();
  const add = () => {
    const parts = inputType === "time" ? [draft] : draft.split(",");
    const next = [...values];
    for (const part of parts) {
      const v = normalize ? normalize(part) : part.trim();
      if (v && !next.includes(v)) next.push(v);
    }
    if (next.length !== values.length) onChange(next);
    setDraft("");
  };
  return (
    <div className="field">
      <label className="field-label" htmlFor={inputId}>
        {label}
      </label>
      {values.length > 0 && (
        <ul className="chips">
          {values.map((v) => (
            <li key={v} className="chip">
              <span>{v}</span>
              <button type="button" onClick={() => onChange(values.filter((x) => x !== v))} aria-label={`Remover ${v}`}>
                <Icon name="x" size={12} />
              </button>
            </li>
          ))}
        </ul>
      )}
      <span className="chips-add">
        <input
          id={inputId}
          className="input"
          type={inputType}
          value={draft}
          placeholder={placeholder}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              add();
            }
          }}
        />
        <Button size="sm" onClick={add} disabled={!draft.trim()}>
          {addLabel}
        </Button>
      </span>
      {hint && <span className="field-hint">{hint}</span>}
    </div>
  );
}

// ---------------------------------------------------------------------------- exibição
/** Etiqueta. Estados: info (em andamento), warn (espera você), ok, danger. "outline" é para atributos, não estados. */
export function Badge({ tone = "neutral", children, title, className }: { tone?: Tone; children: ReactNode; title?: string; className?: string }) {
  return (
    <span className={`badge badge-${tone}${className ? ` ${className}` : ""}`} title={title}>
      {children}
    </span>
  );
}

/** Barra de progresso em forma de trilha da linha do tempo. `value` de 0 a 1; sem valor = indeterminada. */
export function Progress({ value, label, tone = "accent" }: { value?: number | null; label?: string; tone?: "accent" | "ok" | "warn" | "danger" }) {
  const known = value != null && Number.isFinite(value);
  const pct = known ? Math.round(Math.min(1, Math.max(0, value!)) * 100) : undefined;
  return (
    <div
      className={`track track-${tone} ${known ? "" : "track-indeterminate"}`}
      role="progressbar"
      aria-label={label ?? "Progresso"}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
    >
      {/* a largura vem do CSS (100%); o valor entra como escala, que nao refaz o layout */}
      <div className="track-fill" style={known ? { transform: `scaleX(${(pct ?? 0) / 100})` } : undefined} />
    </div>
  );
}

export function Meter({ value, max, label, caption }: { value: number; max: number; label: string; caption: string }) {
  const frac = max > 0 ? value / max : 0;
  return (
    <div className="meter">
      <div className="meter-head">
        <span>{label}</span>
        <span className="num muted">{caption}</span>
      </div>
      <Progress value={frac} label={label} tone={frac >= 0.95 ? "danger" : frac >= 0.8 ? "warn" : "accent"} />
    </div>
  );
}

/**
 * Estado vazio, alinhado à esquerda. `compact` vira uma linha de texto (para dentro de painéis), com o
 * título e o texto na mesma frase e sem ícone.
 */
export function Empty({
  title,
  children,
  action,
  icon,
  compact,
}: {
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  icon?: IconName;
  compact?: boolean;
}) {
  if (compact) {
    return (
      <div className="empty-inline">
        <p>
          <span className="empty-inline-title">{title}</span>
          {children && <> {children}</>}
        </p>
        {action && <div className="empty-action">{action}</div>}
      </div>
    );
  }
  return (
    <div className={`empty ${icon ? "has-icon" : ""}`}>
      {icon && <Icon name={icon} size={20} />}
      <p className="empty-title">{title}</p>
      {children && <div className="empty-text">{children}</div>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  );
}

type SkeletonVariant = "cards" | "clips" | "rows" | "stats" | "review";
const SKEL_LINES: Record<SkeletonVariant, string[]> = {
  cards: ["70%", "45%"],
  clips: ["85%", "55%", "40%"],
  review: ["90%", "50%"],
  rows: ["40%"],
  stats: ["60%"],
};
/** Esqueleto de carregamento no formato da tela que vai aparecer; só surge se a espera passar de ~150 ms. */
export function Skeleton({ variant, count = 3 }: { variant: SkeletonVariant; count?: number }) {
  const n = variant === "stats" ? 5 : count;
  return (
    <div className={`skeleton skeleton-${variant}`} role="status">
      <span className="sr-only">Carregando…</span>
      {Array.from({ length: n }, (_, i) => (
        <div key={i} className="skel-item" aria-hidden="true">
          {(variant === "cards" || variant === "clips" || variant === "review") && <span className="skel skel-media" />}
          {variant === "rows" && <span className="skel skel-dot" />}
          {variant === "stats" && <span className="skel skel-value" />}
          <span className="skel-lines">
            {SKEL_LINES[variant].map((w, j) => (
              <span key={j} className="skel skel-line" style={{ width: w }} />
            ))}
          </span>
          {variant === "rows" && <span className="skel skel-line skel-end" />}
        </div>
      ))}
    </div>
  );
}

export function Loading({ label = "Carregando…" }: { label?: string }) {
  return (
    <div className="loading" role="status">
      <span className="spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function LoadError({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <Notice tone="danger" title="Não foi possível carregar" action={onRetry && <Button size="sm" icon="refresh" onClick={onRetry}>Tentar de novo</Button>}>
      {message}
    </Notice>
  );
}

function readStored(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}
function writeStored(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    /* sem armazenamento local: a tela continua funcionando, só não lembra a escolha */
  }
}

type NoticeTone = "info" | "warn" | "danger" | "ok";
const noticeIcon = (tone: NoticeTone): IconName => (tone === "ok" ? "check" : tone === "info" ? "info" : "alert");

/**
 * Aviso de estado (info dinâmico, atenção, falha, sucesso). Com `collapsible` vira um bloco recolhível que
 * começa aberto na primeira visita e depois lembra a escolha em `clipador.notice.<storageKey>`.
 */
export function Notice({
  tone = "info",
  title,
  children,
  action,
  collapsible,
  storageKey,
}: {
  tone?: NoticeTone;
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  collapsible?: boolean;
  storageKey?: string;
}) {
  const key = storageKey ? `clipador.notice.${storageKey}` : null;
  const [open, setOpen] = useState(() => (key ? readStored(key) !== "0" : true));
  if (collapsible) {
    return (
      <details
        className={`notice notice-${tone} is-collapsible`}
        open={open}
        onToggle={(e) => {
          const next = e.currentTarget.open;
          setOpen(next);
          if (key) writeStored(key, next ? "1" : "0");
        }}
      >
        <summary>
          <Icon name={noticeIcon(tone)} size={16} />
          <span className="notice-title">{title}</span>
          <Icon name="chevron-right" size={14} className="fold-chevron" />
        </summary>
        <div className="notice-body">
          {children && <div className="notice-text">{children}</div>}
          {action && <div className="notice-action">{action}</div>}
        </div>
      </details>
    );
  }
  return (
    <div className={`notice notice-${tone}`} role={tone === "danger" ? "alert" : undefined}>
      <Icon name={noticeIcon(tone)} size={16} />
      <div className="notice-body">
        {title && <p className="notice-title">{title}</p>}
        {children && <div className="notice-text">{children}</div>}
      </div>
      {action && <div className="notice-action">{action}</div>}
    </div>
  );
}

/** Texto de ajuda permanente (não é estado): ícone "i" e texto discreto. Para estado, use Notice. */
export function Help({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p className={`help ${className ?? ""}`}>
      <Icon name="info" size={14} />
      <span>{children}</span>
    </p>
  );
}

/** "Como funciona": texto explicativo recolhido. Começa fechado e lembra a escolha por tela. */
function PageHelp({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const key = `clipador.help.${pathname}`;
  const [open, setOpen] = useState(() => readStored(key) === "1");
  useEffect(() => setOpen(readStored(key) === "1"), [key]);
  return (
    <details
      className="page-help"
      open={open}
      onToggle={(e) => {
        const next = e.currentTarget.open;
        if (next === open) return;
        setOpen(next);
        writeStored(key, next ? "1" : "0");
      }}
    >
      <summary>
        <Icon name="info" size={14} />
        <span>Como funciona</span>
      </summary>
      <div className="page-help-body">{children}</div>
    </details>
  );
}

export function PageHeader({
  title,
  description,
  actions,
  back,
  help,
  meta,
  compact,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  back?: { to: string; label: string };
  /** Texto de "Como funciona", recolhido logo abaixo da descrição. */
  help?: ReactNode;
  /** Elementos ao lado do título: renomear, navegação de fila, etiquetas. */
  meta?: ReactNode;
  /** Cabeçalho baixo (editor): título menor e descrição na mesma linha do título. */
  compact?: boolean;
}) {
  // no app desktop o "voltar" vai para a barra de título; aqui ele não se repete
  const backInTitlebar = useTitlebarBack(back);
  const desc = description ? (
    <p className="page-desc" title={typeof description === "string" ? description : undefined}>
      {description}
    </p>
  ) : null;
  return (
    <header className={`page-head ${compact ? "is-compact" : ""}`}>
      <div className="page-head-text">
        {back && !backInTitlebar && (
          <Link to={back.to} className="back-link">
            <Icon name="chevron-left" size={14} />
            {back.label}
          </Link>
        )}
        <div className="page-title-row">
          <h1>{title}</h1>
          {meta && <div className="page-meta">{meta}</div>}
          {compact && desc}
        </div>
        {!compact && desc}
        {help && <PageHelp>{help}</PageHelp>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}

export function Panel({
  title,
  actions,
  children,
  className,
  flush,
  quiet,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  flush?: boolean;
  /** Painel secundário: sem fundo, só o contorno. */
  quiet?: boolean;
}) {
  return (
    <section className={["panel", flush ? "panel-flush" : "", quiet ? "panel-quiet" : "", className ?? ""].filter(Boolean).join(" ")}>
      {(title || actions) && (
        <header className="panel-head">
          {title && <h2>{title}</h2>}
          {actions && <div className="panel-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

/** Largura das setas de rolagem das abas (.tabs-nudge em app.css). */
const TABS_NUDGE = 36;

/**
 * Abas com rolagem lateral. Quando não cabem, uma seta aparece no lado que tem abas escondidas;
 * as setas do teclado, Home e End trocam de aba, e a aba aberta é sempre trazida para a área visível.
 */
export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
}: {
  /** `title` vira a dica do botão (nome completo quando o rótulo é encurtado). */
  tabs: { id: T; label: string; icon?: IconName; count?: number; title?: string }[];
  value: T;
  onChange: (id: T) => void;
  label: string;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const [overflow, setOverflow] = useState({ start: false, end: false });
  const activeIndex = tabs.findIndex((t) => t.id === value);

  // Mede o que sobra de cada lado: ao rolar, ao redimensionar e quando uma aba muda de largura.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const update = () => {
      // folga de 2 px: com a tela em 125% ou 150% a rolagem para em valores quebrados, a menos de 1 px do fim
      const start = el.scrollLeft > 1;
      const end = el.scrollLeft + el.clientWidth < el.scrollWidth - 2;
      setOverflow((o) => (o.start === start && o.end === end ? o : { start, end }));
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    if (observer) {
      observer.observe(el);
      for (const child of Array.from(el.children)) observer.observe(child);
    }
    return () => {
      el.removeEventListener("scroll", update);
      observer?.disconnect();
    };
  }, [tabs.length]);

  // Traz uma aba para a área visível, livre das setas. Só a rolagem lateral das abas é mexida:
  // scrollIntoView também rolaria a página, e no editor as abas ficam fixas no topo.
  const reveal = (tab: HTMLElement | null | undefined) => {
    const el = scroller.current;
    if (!el || !tab) return;
    const box = el.getBoundingClientRect();
    const rect = tab.getBoundingClientRect();
    if (rect.left < box.left + TABS_NUDGE) el.scrollLeft -= box.left + TABS_NUDGE - rect.left;
    else if (rect.right > box.right - TABS_NUDGE) el.scrollLeft += rect.right - (box.right - TABS_NUDGE);
  };
  useEffect(() => {
    reveal(scroller.current?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]'));
  }, [value]);

  const nudge = (direction: 1 | -1) => {
    const el = scroller.current;
    el?.scrollBy({ left: direction * Math.round(el.clientWidth * 0.7) });
  };

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.altKey || e.ctrlKey || e.metaKey || tabs.length === 0) return;
    const last = tabs.length - 1;
    let next: number;
    if (e.key === "ArrowRight") next = activeIndex < 0 || activeIndex === last ? 0 : activeIndex + 1;
    else if (e.key === "ArrowLeft") next = activeIndex <= 0 ? last : activeIndex - 1;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = last;
    else return;
    e.preventDefault();
    if (next === activeIndex) return;
    onChange(tabs[next].id);
    const target = scroller.current?.querySelectorAll<HTMLElement>('[role="tab"]')[next];
    target?.focus({ preventScroll: true });
    reveal(target);
  };

  return (
    <div className="tabs">
      {overflow.start && (
        <button type="button" className="tabs-nudge tabs-nudge-start" tabIndex={-1} aria-hidden="true" onMouseDown={(e) => e.preventDefault()} onClick={() => nudge(-1)}>
          <Icon name="chevron-left" size={16} />
        </button>
      )}
      <div ref={scroller} className="tabs-scroll" role="tablist" aria-label={label} onKeyDown={onKeyDown}>
        {tabs.map((t, i) => {
          const active = i === activeIndex;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={active}
              // só a aba aberta entra na ordem do Tab; as outras são alcançadas pelas setas
              tabIndex={active || (activeIndex < 0 && i === 0) ? 0 : -1}
              className={`tab ${active ? "is-active" : ""}`}
              title={t.title}
              onClick={() => onChange(t.id)}
            >
              {t.icon && <Icon name={t.icon} size={15} />}
              <span>{t.label}</span>
              {t.count != null && <span className="tab-count num">{t.count}</span>}
            </button>
          );
        })}
      </div>
      {overflow.end && (
        <button type="button" className="tabs-nudge tabs-nudge-end" tabIndex={-1} aria-hidden="true" onMouseDown={(e) => e.preventDefault()} onClick={() => nudge(1)}>
          <Icon name="chevron-right" size={16} />
        </button>
      )}
    </div>
  );
}

export function Segmented<T extends string>({
  options,
  value,
  onChange,
  label,
}: {
  /** `count` aparece depois do rótulo, em fonte mono; `title` vira a dica do botão. */
  options: { value: T; label: string; count?: number; title?: string }[];
  value: T;
  onChange: (value: T) => void;
  label: string;
}) {
  return (
    <div className="segmented" role="group" aria-label={label}>
      {options.map((o) => (
        <button key={o.value} type="button" aria-pressed={o.value === value} className={o.value === value ? "is-active" : ""} title={o.title} onClick={() => onChange(o.value)}>
          {o.label}
          {o.count != null && <span className="seg-count mono">{o.count}</span>}
        </button>
      ))}
    </div>
  );
}

/** Imagem de capa/miniatura com espaço reservado quando o arquivo ainda não existe. */
export function Thumb({ src, alt, ratio = "16 / 9", icon = "film" }: { src: string | null; alt: string; ratio?: string; icon?: IconName }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [src]);
  return (
    <div className="thumb" style={{ aspectRatio: ratio }}>
      {src && !failed ? <img src={src} alt={alt} loading="lazy" onError={() => setFailed(true)} /> : <Icon name={icon} size={20} />}
    </div>
  );
}

export function PlatformDot({ platform }: { platform: string }) {
  return <span className={`platform-dot platform-${platform}`} aria-hidden="true" />;
}

// ---------------------------------------------------------------------------- textos com limite e escolhas
export function CountedField({
  label,
  value,
  onChange,
  max,
  multiline,
  rows = 3,
  hint,
  placeholder,
  disabled,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  max: number;
  multiline?: boolean;
  rows?: number;
  hint?: ReactNode;
  placeholder?: string;
  disabled?: boolean;
}) {
  const over = value.length > max;
  return (
    <label className="field">
      <span className="field-label field-label-row">
        <span>{label}</span>
        <span className={`num ${over ? "text-danger" : "muted"}`}>
          {value.length}/{max}
        </span>
      </span>
      {multiline ? (
        <textarea className="input textarea" rows={rows} value={value} placeholder={placeholder} disabled={disabled} aria-invalid={over || undefined} onChange={(e) => onChange(e.target.value)} />
      ) : (
        <input className="input" value={value} placeholder={placeholder} disabled={disabled} aria-invalid={over || undefined} onChange={(e) => onChange(e.target.value)} />
      )}
      {over && <span className="field-hint text-danger">Passa do limite: o excedente será cortado.</span>}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  );
}

const splitTags = (text: string) =>
  text
    .split(/[\s,]+/)
    .map((t) => t.replace(/^#+/, "").trim())
    .filter(Boolean);

/** Hashtags digitadas em uma linha, separadas por espaço (o # é opcional). */
export function HashtagField({ label, value, onChange, max, disabled }: { label: string; value: string[]; onChange: (value: string[]) => void; max: number; disabled?: boolean }) {
  const [text, setText] = useState(value.map((t) => `#${t}`).join(" "));
  useEffect(() => {
    setText((current) => (splitTags(current).join(" ") === value.join(" ") ? current : value.map((t) => `#${t}`).join(" ")));
  }, [value]);
  const over = value.length > max;
  return (
    <label className="field">
      <span className="field-label field-label-row">
        <span>{label}</span>
        <span className={`num ${over ? "text-danger" : "muted"}`}>
          {value.length}/{max}
        </span>
      </span>
      <input
        className="input"
        value={text}
        disabled={disabled}
        placeholder="#jogo #gameplay"
        aria-invalid={over || undefined}
        onChange={(e) => {
          setText(e.target.value);
          onChange(splitTags(e.target.value));
        }}
      />
      <span className="field-hint">Separe por espaço. Acentos e símbolos são removidos ao salvar.</span>
    </label>
  );
}

export function RadioSet<T extends string>({
  legend,
  name,
  value,
  onChange,
  options,
}: {
  legend: string;
  name: string;
  value: T;
  onChange: (value: T) => void;
  options: { value: T; label: ReactNode; hint?: ReactNode; disabled?: boolean }[];
}) {
  return (
    <fieldset className="radio-set">
      <legend className="field-label">{legend}</legend>
      {options.map((o) => (
        <label key={o.value} className={`check ${o.disabled ? "is-disabled" : ""}`}>
          <input type="radio" name={name} checked={value === o.value} disabled={o.disabled} onChange={() => onChange(o.value)} />
          <span>
            {o.label}
            {o.hint && <span className="field-hint">{o.hint}</span>}
          </span>
        </label>
      ))}
    </fieldset>
  );
}
