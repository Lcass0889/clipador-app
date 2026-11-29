// Assistente de conexão de uma plataforma, em três passos: criar o app na plataforma (uma vez só), colar as
// chaves do app e autorizar a conta no navegador. Quando o app já está pronto, abre direto na autorização.
import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, errorMessage, type Account, type AccountsResponse, type IntegrationField, type PlatformInfo } from "../../api";
import { CopyField } from "../../components/CopyField";
import { Dialog } from "../../components/Dialog";
import { useToast } from "../../components/Feedback";
import { Icon } from "../../components/Icon";
import { Button, Field, Notice, PlatformDot, TextInput, Textarea } from "../../components/ui";
import { desktop, desktopError, isDesktop } from "../../desktop";
import { useBusy } from "../../hooks/useBusy";
import { useOAuthConnect } from "../../hooks/useOAuthWait";

export type WizardStep = "app" | "keys" | "auth";
type Step = WizardStep;
/** Quem mostra a página de autorização. */
const PROVIDER: Record<string, string> = { youtube: "Google", instagram: "Facebook (Meta)", tiktok: "TikTok" };

const STEPS: { key: Step; label: string }[] = [
  { key: "app", label: "Criar o app" },
  { key: "keys", label: "Chaves do app" },
  { key: "auth", label: "Autorizar a conta" },
];

/** Conferência rápida do formato antes de gravar (o resto a plataforma confere na autorização). */
function formatProblem(field: IntegrationField, value: string): string | null {
  if (field.key === "CLIPADOR_GOOGLE_CLIENT_ID" && !/\.apps\.googleusercontent\.com$/.test(value))
    return "O ID do cliente do Google termina em .apps.googleusercontent.com. Confira se copiou o ID (e não o nome do cliente).";
  if (field.key === "CLIPADOR_INSTAGRAM_APP_ID" && !/^\d{6,25}$/.test(value)) return "O ID do app da Meta tem só números.";
  if (/\s/.test(value)) return `${field.label}: o valor não pode ter espaços no meio.`;
  return null;
}

/** Dica extra conforme o erro devolvido pela plataforma. */
function errorHint(message: string): "redirect" | "client" | null {
  const m = message.toLowerCase();
  if (m.includes("endereço de retorno") || m.includes("redirect")) return "redirect";
  if (m.includes("reconheceu o app") || m.includes("invalid_client") || m.includes("client")) return "client";
  return null;
}

interface Props {
  platform: PlatformInfo;
  accounts: Account[];
  writable: boolean;
  /** Conta que precisa reconectar (o texto muda, o fluxo é o mesmo). */
  reconnect?: Account | null;
  onAccounts: (data: AccountsResponse) => void;
  reload: () => Promise<AccountsResponse | null>;
  onClose: () => void;
  /** Depois de conectar: abre o calendário da conta. */
  onConfigure: (account: Account) => void;
  /** Passo inicial (ex.: trocar as chaves do app). */
  initialStep?: WizardStep;
}

export function ConnectWizard({ platform, accounts, writable, reconnect, onAccounts, reload, onClose, onConfigure, initialStep }: Props) {
  const toast = useToast();
  const busy = useBusy();
  const [step, setStep] = useState<Step>(initialStep ?? (platform.configured ? "auth" : "app"));
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [keysError, setKeysError] = useState<string | null>(null);
  const [tokenMode, setTokenMode] = useState(false);
  const [token, setToken] = useState("");
  const [tokenError, setTokenError] = useState<string | null>(null);
  const oauth = useOAuthConnect(platform.key, onAccounts);
  const phase = oauth.phase;
  const fields = platform.app_fields ?? [];
  const appReady = platform.configured;
  const stepIndex = STEPS.findIndex((s) => s.key === step);
  const provider = PROVIDER[platform.key] ?? platform.name;
  const title = reconnect ? `Reconectar ${reconnect.label || reconnect.username} · ${platform.name}` : `Conectar ${platform.name}`;

  // App ja embutido no programa (ou configurado antes): conectar e um clique. O login abre direto no
  // navegador, sem passos nem chaves na tela; quem usa so entra na conta e a conexao fica salva.
  const quick = appReady && step === "auth" && !initialStep;
  const autoStarted = useRef(false);
  useEffect(() => {
    if (!quick || autoStarted.current) return;
    autoStarted.current = true;
    void oauth.start(accounts);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [quick]);

  const close = () => {
    oauth.cancel();
    onClose();
  };

  const openConsole = () => {
    if (!platform.console_url) return;
    if (desktop) void desktop.openExternal(platform.console_url).catch((e) => toast.error(desktopError(e)));
    else window.open(platform.console_url, "_blank", "noopener");
  };

  // ------------------------------------------------------------------ chaves
  const saveKeys = async (e: FormEvent) => {
    e.preventDefault();
    setKeysError(null);
    const changes: Record<string, string> = {};
    for (const field of fields) {
      const raw = (draft[field.key] ?? "").trim();
      const current = field.secret ? "" : String(field.value ?? "");
      if (!raw) {
        if (!field.configured) return setKeysError(`Preencha “${field.label}”.`);
        continue;
      }
      if (raw === current) continue;
      const problem = formatProblem(field, raw);
      if (problem) return setKeysError(problem);
      changes[field.key] = raw;
    }
    if (Object.keys(changes).length > 0) {
      const saved = await busy.run("keys", () => api.saveIntegrations(changes));
      if (!saved) return;
    }
    const fresh = await reload();
    const next = fresh?.platforms.find((p) => p.key === platform.key);
    if (next && !next.configured) {
      const overridden = (next.app_fields ?? []).find((f) => f.overridden);
      return setKeysError(
        overridden?.notice || "As chaves foram gravadas, mas o Clipador ainda não as reconhece. Confira os valores e tente de novo.",
      );
    }
    setDraft({});
    if (Object.keys(changes).length > 0) toast.ok("Chaves do app salvas.");
    setStep("auth");
  };

  // ------------------------------------------------------------------ token do Instagram
  const [tokenBusy, setTokenBusy] = useState(false);
  const submitToken = async (e: FormEvent) => {
    e.preventDefault();
    const value = token.trim();
    if (value.length < 20) return setTokenError("O token parece curto demais. Cole o token de acesso completo.");
    setTokenError(null);
    setTokenBusy(true);
    const before = accounts.filter((a) => a.platform === "instagram");
    try {
      const res = await api.instagramToken(value);
      const fresh = await reload();
      const added = fresh?.accounts.find((a) => a.platform === "instagram" && !before.some((b) => b.id === a.id)) ?? null;
      setToken("");
      setTokenMode(false);
      oauth.setPhase({ kind: "done", names: res.connected, account: added, restored: false });
    } catch (err) {
      setTokenError(errorMessage(err));
    } finally {
      setTokenBusy(false);
    }
  };

  // ------------------------------------------------------------------ rodapé de cada passo
  let footer: ReactNode;
  if (step === "app") {
    footer = (
      <>
        <Button onClick={close}>Fechar</Button>
        <Button variant="primary" onClick={() => setStep("keys")}>
          Já criei o app
        </Button>
      </>
    );
  } else if (step === "keys") {
    footer = (
      <>
        <Button onClick={() => setStep("app")} disabled={busy.is("keys")}>
          Voltar
        </Button>
        <Button type="submit" form="wiz-keys" variant="primary" busy={busy.is("keys")} disabled={!writable}>
          Salvar e continuar
        </Button>
      </>
    );
  } else if (tokenMode) {
    footer = (
      <>
        <Button onClick={() => setTokenMode(false)} disabled={tokenBusy}>
          Voltar
        </Button>
        <Button type="submit" form="wiz-token" variant="primary" busy={tokenBusy} disabled={token.trim().length === 0}>
          Conectar com este token
        </Button>
      </>
    );
  } else if (phase.kind === "done") {
    footer = (
      <>
        <Button onClick={close}>Concluir</Button>
        {phase.account && (
          <Button variant="primary" icon="calendar" onClick={() => phase.account && onConfigure(phase.account)}>
            Definir calendário
          </Button>
        )}
      </>
    );
  } else if (phase.kind === "waiting") {
    footer = (
      <>
        <Button onClick={oauth.cancel}>Cancelar</Button>
        <Button icon="external" onClick={() => void oauth.reopen()}>
          Abrir a página de novo
        </Button>
      </>
    );
  } else {
    footer = (
      <>
        <Button onClick={close}>Fechar</Button>
        <Button
          variant="primary"
          icon={phase.kind === "error" ? "refresh" : "external"}
          busy={phase.kind === "opening"}
          disabled={!appReady}
          onClick={() => void oauth.start(accounts)}
        >
          {phase.kind === "error" ? "Tentar de novo" : isDesktop ? "Abrir autorização no navegador" : `Ir para o ${provider}`}
        </Button>
      </>
    );
  }

  return (
    <Dialog title={title} size="lg" onClose={close} locked={busy.is("keys") || tokenBusy} footer={footer}>
      <div className="wiz" data-platform={platform.key}>
        {!(appReady && step === "auth") && (
        <ol className="wiz-steps" aria-label="Etapas">
          {STEPS.map((s, i) => {
            const done = i < stepIndex || (s.key !== "auth" && appReady && step === "auth") || (s.key === "auth" && phase.kind === "done");
            const current = s.key === step;
            const reachable = s.key !== "auth" || appReady;
            return (
              <li key={s.key} className={`wiz-step ${current ? "is-current" : ""} ${done && !current ? "is-done" : ""}`}>
                <button type="button" disabled={current || !reachable || phase.kind === "waiting"} aria-current={current ? "step" : undefined} onClick={() => setStep(s.key)}>
                  <span className="wiz-num" aria-hidden="true">
                    {done && !current ? <Icon name="check" size={13} /> : i + 1}
                  </span>
                  <span>{s.label}</span>
                </button>
              </li>
            );
          })}
        </ol>
        )}

        {step === "app" && (
          <div className="stack wiz-body">
            <p className="soft">
              O Clipador publica pela API oficial do {platform.name}, usando um app que é seu. Você cria esse app uma vez só; depois disso, conectar outras contas é um
              clique.
            </p>
            <ol className="wiz-list">
              {(platform.steps ?? platform.notes).map((text, i) => (
                <li key={i}>{text}</li>
              ))}
            </ol>
            <CopyField label="Endereço de retorno (URI de redirecionamento)" value={platform.redirect_uri} />
            {platform.console_url && (
              <div>
                <Button icon="external" onClick={openConsole}>
                  {platform.console_label || "Abrir o painel da plataforma"}
                </Button>
              </div>
            )}
          </div>
        )}

        {step === "keys" && (
          <form id="wiz-keys" className="stack wiz-body" onSubmit={saveKeys} noValidate>
            <p className="soft">Cole as chaves do app que você criou. Elas ficam só neste computador e as secretas nunca são mostradas de novo.</p>
            {!writable && (
              <Notice tone="warn" title="O arquivo de configuração não pode ser alterado">
                O Clipador não tem permissão para gravar as chaves. Verifique as permissões da pasta de dados.
              </Notice>
            )}
            {fields.map((field) => (
              <Field
                key={field.key}
                label={field.label}
                hint={
                  field.notice ||
                  (field.secret && field.configured ? "Já configurada. Deixe em branco para manter a atual." : field.help || undefined)
                }
              >
                <TextInput
                  type={field.secret ? "password" : "text"}
                  value={draft[field.key] ?? (field.secret ? "" : String(field.value ?? ""))}
                  onChange={(v) => setDraft((d) => ({ ...d, [field.key]: v }))}
                  placeholder={field.secret && field.configured ? "•••••••• (mantida)" : "Cole aqui"}
                  autoComplete="off"
                  spellCheck={false}
                  disabled={!writable || busy.is("keys")}
                  className="mono"
                />
              </Field>
            ))}
            {keysError && <Notice tone="danger">{keysError}</Notice>}
          </form>
        )}

        {step === "auth" && tokenMode && (
          <form id="wiz-token" className="stack wiz-body" onSubmit={submitToken}>
            <p className="soft">
              Gere no painel da Meta for Developers um token de acesso de usuário para o seu app, com as permissões de publicação no Instagram, e cole abaixo. O token vai
              só para o Clipador neste computador, que o troca por um de longa duração (cerca de 60 dias).
            </p>
            <Field label="Token de acesso de usuário">
              <Textarea value={token} onChange={setToken} rows={4} autoComplete="off" spellCheck={false} className="break mono" />
            </Field>
            {tokenError && <Notice tone="danger">{tokenError}</Notice>}
          </form>
        )}

        {step === "auth" && !tokenMode && (
          <div className="stack wiz-body">
            {phase.kind === "done" ? (
              <div className="wiz-result is-ok" role="status">
                <span className="wiz-result-mark" aria-hidden="true">
                  <Icon name="check" size={22} />
                </span>
                <div>
                  <h3>{phase.restored ? "Conta reconectada" : "Conta conectada"}</h3>
                  <p>{phase.names || platform.name}</p>
                  <p className="small soft">
                    {phase.account
                      ? "Ela já aparece na lista de contas. Defina agora os horários de publicação, ou feche e ajuste depois."
                      : "Ela já aparece na lista de contas."}
                  </p>
                </div>
              </div>
            ) : phase.kind === "waiting" ? (
              <div className="wiz-result is-waiting" role="status">
                <span className="wiz-pulse" aria-hidden="true">
                  <PlatformDot platform={platform.key} />
                </span>
                <div>
                  <h3>Aguardando você autorizar no navegador…</h3>
                  <p className="soft">
                    A página de autorização do {provider} abriu no seu navegador padrão. Entre na conta {platform.key === "youtube" ? "do canal" : "que vai publicar"}, permita o
                    acesso e volte para cá: a conexão é confirmada aqui sozinha.
                  </p>
                </div>
              </div>
            ) : phase.kind === "error" ? (
              <>
                <Notice tone="danger" title="A conta não foi conectada">
                  {phase.message}
                </Notice>
                {errorHint(phase.message) === "redirect" && (
                  <div className="stack-sm">
                    <p className="small soft">O endereço registrado no app da plataforma precisa ser exatamente este:</p>
                    <CopyField label="Endereço de retorno" value={platform.redirect_uri} />
                  </div>
                )}
                {errorHint(phase.message) === "client" && (
                  <p className="small soft">
                    Confira as chaves em{" "}
                    <button type="button" className="link-btn" onClick={() => setStep("keys")}>
                      Chaves do app
                    </button>
                    .
                  </p>
                )}
              </>
            ) : (
              <>
                {!appReady && <Notice tone="warn">Configure as chaves do app antes de autorizar.</Notice>}
                <ol className="wiz-list">
                  <li>{isDesktop ? `O navegador padrão abre a página de autorização do ${provider}.` : `Esta janela vai para a página de autorização do ${provider}.`}</li>
                  <li>
                    Entre com a conta {platform.key === "youtube" ? "do canal" : "onde os cortes vão ser publicados"} e permita o acesso.
                    {platform.key === "youtube" && " Se o Google avisar que o app não foi verificado, é o seu próprio app: use “Avançado › Acessar”."}
                  </li>
                  <li>{isDesktop ? "Volte para o Clipador: a conexão é confirmada aqui." : "Você volta para o Clipador ao terminar."}</li>
                </ol>
                {platform.limits && platform.limits.length > 0 && (
                  <details className="wiz-limits">
                    <summary>
                      <Icon name="chevron-right" size={14} className="fold-chevron" />
                      O que esperar do {platform.name}
                    </summary>
                    <ul>
                      {platform.limits.map((text, i) => (
                        <li key={i}>{text}</li>
                      ))}
                    </ul>
                  </details>
                )}
              </>
            )}
            {platform.key === "instagram" && phase.kind !== "done" && phase.kind !== "waiting" && (
              <p className="small soft">
                A Meta recusou o endereço localhost?{" "}
                <button type="button" className="link-btn" onClick={() => setTokenMode(true)}>
                  Colar um token de acesso
                </button>
              </p>
            )}
          </div>
        )}
      </div>
    </Dialog>
  );
}
