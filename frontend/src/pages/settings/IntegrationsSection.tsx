// Configurações > "Chaves e integrações": formulário de GET/PUT /api/settings/integrations.
// Campos secretos nunca voltam do servidor: a tela só sabe se estão configurados.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, api, errorMessage, type IntegrationField, type IntegrationGroup, type Integrations, type Settings } from "../../api";
import { AiKeyTestButton, AiSpend } from "../../components/AiTools";
import { Icon } from "../../components/Icon";
import { Badge, Button, LoadError, Loading, Notice, Panel, Select, TextInput } from "../../components/ui";
import { desktop, desktopError } from "../../desktop";
import type { Tone } from "../../format";
import { useBusy } from "../../hooks/useBusy";
import { usePolling } from "../../hooks/usePolling";

const PROVIDERS: Record<string, string> = {
  anthropic: "Anthropic",
  ollama: "Ollama (local)",
  none: "Nenhuma (seleção por sinais e heurísticas)",
};
export const providerLabel = (p: string) => PROVIDERS[p] ?? (p || "não informado");

const STATUS: { key: keyof Settings["integrations"]; name: string; env: string; use: string }[] = [
  {
    key: "anthropic",
    name: "IA da Anthropic",
    env: "CLIPADOR_ANTHROPIC_API_KEY",
    use: "Seleção dos cortes e textos por plataforma. Sem ela, o Clipador usa IA local (Ollama) ou heurísticas.",
  },
  {
    key: "youtube_research",
    name: "Pesquisa de referências (YouTube Data API)",
    env: "CLIPADOR_YOUTUBE_API_KEY",
    use: "Dados públicos de vídeos curtos do mesmo jogo, usados como hipóteses nos perfis de edição.",
  },
  {
    key: "twitch_clips",
    name: "Clipes dos espectadores (Twitch)",
    env: "CLIPADOR_TWITCH_CLIENT_ID e CLIPADOR_TWITCH_CLIENT_SECRET",
    use: "Lê os clipes públicos que o público fez da VOD e usa como sinal na seleção dos cortes.",
  },
  {
    key: "youtube_oauth",
    name: "Publicação no YouTube Shorts",
    env: "CLIPADOR_GOOGLE_CLIENT_ID e CLIPADOR_GOOGLE_CLIENT_SECRET",
    use: "Permite conectar canais do YouTube em Contas.",
  },
  {
    key: "instagram_oauth",
    name: "Publicação no Instagram Reels",
    env: "CLIPADOR_INSTAGRAM_APP_ID e CLIPADOR_INSTAGRAM_APP_SECRET",
    use: "Permite conectar contas profissionais do Instagram em Contas.",
  },
  {
    key: "tiktok_oauth",
    name: "Publicação no TikTok",
    env: "CLIPADOR_TIKTOK_CLIENT_KEY e CLIPADOR_TIKTOK_CLIENT_SECRET",
    use: "Permite conectar contas do TikTok em Contas.",
  },
];

/** Lista somente leitura, usada quando o backend ainda não tem o formulário. */
function StatusPanel({ settings }: { settings: Settings }) {
  return (
    <Panel title="Integrações">
      <ul className="list">
        {STATUS.map((item) => {
          const on = settings.integrations[item.key];
          return (
            <li key={item.key} className="set-integration">
              <div className="stack-sm">
                <span className="strong">{item.name}</span>
                <span className="small soft">{item.use}</span>
                <span className="small muted break">
                  No .env: <span className="mono">{item.env}</span>
                </span>
              </div>
              <Badge tone={on ? "neutral" : "outline"}>{on ? "Configurada" : "Não configurada"}</Badge>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

/** Situação do grupo, tirada de GET /api/settings (por isso a página recarrega as configurações depois de salvar). */
function groupChip(key: string, settings: Settings | null): { tone: Tone; label: string } | null {
  if (!settings) return null;
  if (key === "ai") {
    const provider = settings.ai.provider;
    return provider && provider !== "none" ? { tone: "neutral", label: `Em uso: ${providerLabel(provider)}` } : { tone: "outline", label: "Sem IA configurada" };
  }
  if (key in settings.integrations) {
    const on = settings.integrations[key as keyof Settings["integrations"]];
    return on ? { tone: "neutral", label: "Configurada" } : { tone: "outline", label: "Não configurada" };
  }
  return null;
}

const baseValue = (field: IntegrationField) => (field.value == null ? "" : String(field.value));

/** null = remover a chave; string = novo valor digitado. Só entram as chaves em que o usuário mexeu. */
type Draft = Record<string, string | null>;

function changesOf(group: IntegrationGroup, draft: Draft): Record<string, string | null> {
  const out: Record<string, string | null> = {};
  for (const field of group.fields) {
    if (!(field.key in draft)) continue;
    const value = draft[field.key];
    if (field.secret) {
      if (value === null) {
        if (field.configured) out[field.key] = null;
      } else if (value.trim() !== "") {
        out[field.key] = value.trim();
      }
    } else {
      const next = (value ?? "").trim();
      if (next !== baseValue(field).trim()) out[field.key] = next === "" ? null : next;
    }
  }
  return out;
}

function FieldNotice({ field }: { field: IntegrationField }) {
  if (!field.notice && !field.overridden) return null;
  return (
    <span className="field-hint set-override">
      <Icon name="alert" size={14} />
      <span>{field.notice || "Uma variável de ambiente do sistema define este valor e tem prioridade sobre o que for salvo aqui."}</span>
    </span>
  );
}

interface FieldProps {
  field: IntegrationField;
  draft: Draft;
  disabled: boolean;
  set: (key: string, value: string | null) => void;
  clear: (key: string) => void;
}

/** Linha de uma chave: nome amigável e variável à esquerda, o campo à direita. */
function IntRow({ field, labelFor, hint, children }: { field: IntegrationField; labelFor?: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <div className="set-row set-int-row">
      <div className="set-row-text">
        {labelFor ? (
          <label className="set-row-title" htmlFor={labelFor}>
            {field.label}
          </label>
        ) : (
          <span className="set-row-title">{field.label}</span>
        )}
        <span className="mono set-env">{field.key}</span>
        {hint && <span className="set-hint">{hint}</span>}
        <FieldNotice field={field} />
      </div>
      <div className="set-int-control">{children}</div>
    </div>
  );
}

function SecretField({ field, draft, disabled, set, clear }: FieldProps) {
  const touched = field.key in draft;
  const value = draft[field.key];
  const removing = touched && value === null;
  const typing = touched && value !== null;

  if (field.configured && !typing) {
    return (
      <IntRow field={field} hint={field.help}>
        <div className="set-secret">
          {removing ? (
            <Badge tone="warn">Será removida ao salvar</Badge>
          ) : (
            <span className="set-configured">
              <Icon name="check" size={14} />
              Configurada
            </span>
          )}
          {removing ? (
            <Button size="sm" variant="ghost" disabled={disabled} onClick={() => clear(field.key)}>
              Desfazer
            </Button>
          ) : (
            <span className="row set-secret-actions">
              <Button size="sm" disabled={disabled} onClick={() => set(field.key, "")} aria-label={`Substituir ${field.label}`}>
                Substituir
              </Button>
              <Button size="sm" variant="ghost" disabled={disabled} onClick={() => set(field.key, null)} aria-label={`Remover ${field.label}`}>
                Remover
              </Button>
            </span>
          )}
        </div>
      </IntRow>
    );
  }
  return (
    <IntRow field={field} labelFor={`int-${field.key}`} hint={`${field.help ? `${field.help} ` : ""}O valor não é mostrado de novo depois de salvo.`}>
      <span className={field.configured ? "set-secret-edit" : undefined}>
        <TextInput
          id={`int-${field.key}`}
          type="password"
          value={value ?? ""}
          onChange={(v) => set(field.key, v)}
          placeholder={field.configured ? "Cole o novo valor" : field.placeholder || "Não configurada"}
          autoComplete="off"
          spellCheck={false}
          disabled={disabled}
          autoFocus={field.configured}
        />
        {field.configured && (
          <Button size="sm" variant="ghost" disabled={disabled} onClick={() => clear(field.key)}>
            Manter a atual
          </Button>
        )}
      </span>
    </IntRow>
  );
}

function PlainField({ field, draft, disabled, set }: FieldProps) {
  const value = field.key in draft ? (draft[field.key] ?? "") : baseValue(field);
  const id = `int-${field.key}`;
  if (field.type === "select") {
    const options = field.options ?? [];
    const known = options.some((o) => o.value === value);
    return (
      <IntRow field={field} labelFor={id} hint={field.help}>
        <Select id={id} value={value} onChange={(v) => set(field.key, v)} disabled={disabled}>
          {value === "" && !options.some((o) => o.value === "") && <option value="">Escolha…</option>}
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
          {value !== "" && !known && <option value={value}>{value}</option>}
        </Select>
      </IntRow>
    );
  }
  return (
    <IntRow field={field} labelFor={id} hint={field.help}>
      <TextInput
        id={id}
        type={field.type === "number" ? "number" : "text"}
        inputMode={field.type === "number" ? "decimal" : undefined}
        className={field.type === "number" ? "input-num mono" : undefined}
        min={field.type === "number" ? (field.min ?? undefined) : undefined}
        max={field.type === "number" ? (field.max ?? undefined) : undefined}
        step={field.type === "number" ? "any" : undefined}
        value={value}
        onChange={(v) => set(field.key, v)}
        placeholder={field.placeholder ? `Padrão: ${field.placeholder}` : undefined}
        autoComplete="off"
        spellCheck={false}
        disabled={disabled}
      />
    </IntRow>
  );
}

/** Grupo da IA: testar a chave salva e o gasto do mês com o limite (o mesmo campo do grupo "Limites"). */
function AiExtras({ refresh, onBudgetSaved }: { refresh: number; onBudgetSaved: () => void }) {
  const status = usePolling(() => api.aiStatus(), [refresh]);
  if (!status.data) return status.error ? <Notice tone="danger">{status.error}</Notice> : null;
  return (
    <div className="form-section stack ai-extras">
      <h3>Testar e acompanhar</h3>
      <AiKeyTestButton disabled={!status.data.key_configured} onTested={() => void status.reload()} />
      {!status.data.key_configured && <p className="small muted">Salve a chave da Anthropic acima para poder testá-la.</p>}
      <AiSpend
        status={status.data}
        onChanged={() => {
          void status.reload();
          onBudgetSaved();
        }}
      />
    </div>
  );
}

function GroupCard({
  group,
  writable,
  settings,
  onSaved,
  extra,
}: {
  group: IntegrationGroup;
  writable: boolean;
  settings: Settings | null;
  onSaved: (next: Integrations) => void;
  extra?: ReactNode;
}) {
  const busy = useBusy();
  const [draft, setDraft] = useState<Draft>({});
  const changes = changesOf(group, draft);
  const count = Object.keys(changes).length;
  const saving = busy.is("save");
  const disabled = !writable || saving;
  const chip = groupChip(group.key, settings);

  const set = (key: string, value: string | null) => setDraft((d) => ({ ...d, [key]: value }));
  const clear = (key: string) =>
    setDraft((d) => {
      const next = { ...d };
      delete next[key];
      return next;
    });

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (count === 0) return;
    // só as chaves alteradas: o que não vai no pedido fica como está no arquivo
    const next = await busy.run("save", () => api.saveIntegrations(changes), `${group.label}: alterações salvas.`);
    if (next) {
      setDraft({});
      onSaved(next);
    }
  };

  return (
    <Panel title={group.label} actions={chip && <Badge tone={chip.tone}>{chip.label}</Badge>}>
      <form className="stack" onSubmit={save} noValidate>
        {group.help && <p className="set-hint set-group-help">{group.help}</p>}
        <div className="set-rows">
          {group.fields.map((field) =>
            field.secret ? (
              <SecretField key={field.key} field={field} draft={draft} disabled={disabled} set={set} clear={clear} />
            ) : (
              <PlainField key={field.key} field={field} draft={draft} disabled={disabled} set={set} clear={clear} />
            ),
          )}
        </div>
        <div className="form-actions">
          {Object.keys(draft).length > 0 && (
            <Button variant="ghost" disabled={saving} onClick={() => setDraft({})}>
              Descartar
            </Button>
          )}
          <Button type="submit" variant="primary" busy={saving} disabled={!writable || count === 0}>
            Salvar
          </Button>
        </div>
      </form>
      {extra}
    </Panel>
  );
}

interface Props {
  /** GET /api/settings, para as etiquetas de situação e para a lista somente leitura de backends antigos. */
  settings: Settings | null;
  /** Chamado depois de gravar: a página busca /api/settings de novo. */
  onSaved: () => void;
}

export function IntegrationsSection({ settings, onSaved }: Props) {
  const [data, setData] = useState<Integrations | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [unsupported, setUnsupported] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    api.integrations().then(
      (r) => {
        if (cancelled) return;
        if (r && Array.isArray(r.groups)) setData(r);
        else setUnsupported(true);
      },
      (e) => {
        if (cancelled) return;
        // backend anterior ao formulário: a rota ainda não existe
        if (e instanceof ApiError && (e.status === 404 || e.status === 405)) setUnsupported(true);
        else setError(errorMessage(e));
      },
    );
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  // cada gravação (chave nova, limite novo) faz o bloco da IA buscar a situação de novo
  const [savedCount, setSavedCount] = useState(0);
  const saved = useCallback(
    (next: Integrations) => {
      setData(next);
      setSavedCount((n) => n + 1);
      onSaved();
    },
    [onSaved],
  );
  // limite mudado pelo bloco da IA: o formulário (grupo "Limites") também mostra o valor novo
  const budgetSaved = useCallback(() => {
    api.integrations().then(
      (r) => r && Array.isArray(r.groups) && setData(r),
      () => undefined,
    );
    onSaved();
  }, [onSaved]);

  if (unsupported) {
    return (
      <>
        <Notice tone="info" title="As chaves ainda são editadas no arquivo .env">
          Esta versão do motor do Clipador não grava chaves pelo painel. Para mudar uma chave, um modelo ou um limite, edite o arquivo .env na pasta do Clipador e
          reinicie o servidor. Abaixo aparece só se cada integração está configurada.
        </Notice>
        {settings && <StatusPanel settings={settings} />}
      </>
    );
  }

  return (
    <section className="stack" aria-labelledby="set-chaves">
      <div className="set-section-head">
        <h2 id="set-chaves">Chaves e integrações</h2>
        <p className="set-hint">
          Cole aqui as chaves de cada serviço, sem editar arquivo. As chaves secretas ficam só neste computador e nunca são mostradas de volta: o painel indica
          apenas se estão configuradas.
        </p>
      </div>
      {error && !data ? (
        <LoadError message={error} onRetry={() => setAttempt((n) => n + 1)} />
      ) : !data ? (
        <Loading label="Carregando as chaves…" />
      ) : (
        <>
          <div className="set-envfile">
            <div className="stack-sm">
              <span className="field-label">Arquivo onde as chaves ficam gravadas</span>
              <span className="break mono set-path">{data.env_file || "não informado"}</span>
            </div>
            {desktop && (
              <Button size="sm" icon="folder" onClick={() => void desktop?.openPath("env").catch((e) => setError(desktopError(e)))}>
                Mostrar arquivo
              </Button>
            )}
          </div>
          {error && <Notice tone="danger">{error}</Notice>}
          {!data.writable && (
            <Notice tone="warn" title="O arquivo não pode ser alterado">
              O Clipador não tem permissão para gravar nesse arquivo, então os campos abaixo estão bloqueados. Verifique as permissões da pasta e recarregue esta página.
            </Notice>
          )}
          {data.groups.map((group) => (
            <GroupCard
              key={group.key}
              group={group}
              writable={data.writable}
              settings={settings}
              onSaved={saved}
              extra={group.key === "ai" ? <AiExtras refresh={savedCount} onBudgetSaved={budgetSaved} /> : undefined}
            />
          ))}
        </>
      )}
    </section>
  );
}
