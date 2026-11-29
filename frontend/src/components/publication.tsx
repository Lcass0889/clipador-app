// Publicações: criar (agendar / publicar agora / exportar), ver e editar, e as ações de cada status.
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import {
  api,
  errorMessage,
  media,
  type Account,
  type Clip,
  type PlatformKey,
  type Publication,
  type PublicationInput,
  type PublicationPatch,
} from "../api";
import { APPROVAL, browserTz, fmtClock, fmtCompact, fmtDateTime, fmtDayTime, isHorizontalClip, localInputToIso, sameJson, toLocalInput, tzLabel } from "../format";
import { useMeta } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { Dialog } from "./Dialog";
import { useConfirm, useToast } from "./Feedback";
import { PlatformName, PubStatusBadge } from "./status";
import { Button, ButtonLink, CountedField, Field, HashtagField, Loading, Notice, RadioSet, Select, TextInput, Thumb } from "./ui";

const TEXT_LIMITS: Record<PlatformKey, { title: number; description: number; hashtags: number }> = {
  youtube: { title: 100, description: 5000, hashtags: 15 },
  instagram: { title: 0, description: 2200, hashtags: 30 },
  tiktok: { title: 0, description: 2200, hashtags: 30 },
};
export const EDITABLE: Publication["status"][] = ["scheduled", "pending_approval", "failed", "needs_action", "ready_manual"];

function textsFor(clip: Clip, platform: PlatformKey) {
  if (platform === "youtube") {
    const m = clip.meta?.youtube ?? {};
    return { title: m.title || clip.title, description: m.description ?? "", hashtags: m.hashtags ?? [] };
  }
  const m = clip.meta?.[platform] ?? {};
  return { title: clip.title, description: m.caption || clip.title, hashtags: m.hashtags ?? [] };
}

function PubTextFields({
  platform,
  title,
  description,
  hashtags,
  onChange,
}: {
  platform: PlatformKey;
  title: string;
  description: string;
  hashtags: string[];
  onChange: (changes: { title?: string; description?: string; hashtags?: string[] }) => void;
}) {
  const limits = TEXT_LIMITS[platform];
  return (
    <>
      {platform === "youtube" && <CountedField label="Título" value={title} max={limits.title} onChange={(v) => onChange({ title: v })} />}
      <CountedField
        label={platform === "youtube" ? "Descrição" : "Legenda"}
        value={description}
        max={limits.description}
        multiline
        rows={4}
        onChange={(v) => onChange({ description: v })}
      />
      <HashtagField label="Hashtags" value={hashtags} max={limits.hashtags} onChange={(v) => onChange({ hashtags: v })} />
    </>
  );
}

// ---------------------------------------------------------------------------- nova publicação
interface PublishDialogProps {
  /** Corte já escolhido (quando aberto pelo editor). */
  clip?: Clip | null;
  /** Dia pré-selecionado (AAAA-MM-DD), quando aberto pelo calendário. */
  initialDate?: string;
  onClose: () => void;
  onCreated: (pub: Publication) => void;
}

export function PublishDialog({ clip: initialClip, initialDate, onClose, onCreated }: PublishDialogProps) {
  // o corte recebido é fixado na abertura: quem chama pode estar atualizando o objeto por polling
  const [fixedClip] = useState(initialClip ?? null);
  const meta = useMeta();
  const toast = useToast();
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [clips, setClips] = useState<Clip[]>(fixedClip ? [fixedClip] : []);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [defaultTz, setDefaultTz] = useState(browserTz());
  const [clipId, setClipId] = useState<number | null>(fixedClip?.id ?? null);
  const [platform, setPlatform] = useState<PlatformKey>("youtube");
  const [target, setTarget] = useState("manual");
  const [when, setWhen] = useState<"next" | "at" | "now">(initialDate ? "at" : "next");
  const [at, setAt] = useState(initialDate ? `${initialDate}T18:00` : "");
  const [texts, setTexts] = useState({ title: "", description: "", hashtags: [] as string[] });
  const [slot, setSlot] = useState<{ text: string; error: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    Promise.all([api.accounts(), fixedClip ? Promise.resolve([fixedClip]) : api.clips({ status: "rendered" }), api.settings()]).then(
      ([acc, clipList, settings]) => {
        if (cancelled) return;
        const usable = clipList.filter((c) => c.status === "rendered" && c.approval !== "rejected");
        setAccounts(acc.accounts);
        setClips(usable);
        setDefaultTz(settings.default_timezone);
        setClipId((current) => current ?? usable[0]?.id ?? null);
        const firstConnected = acc.accounts.find((a) => a.status === "connected");
        if (firstConnected) {
          setPlatform(firstConnected.platform);
          setTarget(String(firstConnected.id));
        }
        setLoading(false);
      },
      (e) => {
        if (cancelled) return;
        setLoadError(errorMessage(e));
        setLoading(false);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [fixedClip]);

  const clip = clips.find((c) => c.id === clipId) ?? null;
  const platformAccounts = accounts.filter((a) => a.platform === platform);
  const account = target === "manual" ? null : (accounts.find((a) => String(a.id) === target) ?? null);
  const manual = account == null;
  const tz = account?.timezone ?? defaultTz;
  // corte longo 16:9: no YouTube é vídeo comum, não Short (LONG_FORM_SPECS do servidor: até 12 h)
  const wide = clip != null && isHorizontalClip(clip);
  const spec = wide && platform === "youtube" && meta.specs.youtube ? { ...meta.specs.youtube, max_s: 12 * 3600, note: "Corte longo horizontal: vídeo comum do YouTube (não é Short)." } : meta.specs[platform];

  useEffect(() => {
    if (clip) setTexts(textsFor(clip, platform));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [clip?.id, platform]);

  const choosePlatform = (p: PlatformKey) => {
    setPlatform(p);
    const first = accounts.find((a) => a.platform === p && a.status === "connected") ?? accounts.find((a) => a.platform === p);
    chooseTarget(first ? String(first.id) : "manual");
  };
  // sem conta não existe "próximo horário livre"; ao voltar para uma conta, o padrão seguro é agendar (nunca publicar agora)
  useEffect(() => {
    if (loading) return;
    if (manual && when === "next") setWhen("now");
  }, [loading, manual, when]);
  const chooseTarget = (value: string) => {
    if (value !== "manual" && manual && when === "now") setWhen("next");
    setTarget(value);
  };

  // próximo horário livre da conta escolhida
  useEffect(() => {
    setSlot(null);
    if (!account || when !== "next") return;
    let cancelled = false;
    api.nextSlot(account.id).then(
      (r) => !cancelled && setSlot({ text: `${fmtDayTime(r.scheduled_at, r.timezone)} (${tzLabel(r.timezone)})`, error: false }),
      (e) => !cancelled && setSlot({ text: errorMessage(e), error: true }),
    );
    return () => {
      cancelled = true;
    };
  }, [account, when]);

  const durationProblem = useMemo(() => {
    if (!clip || !spec) return null;
    const d = clip.output_duration || clip.duration;
    if (d > spec.max_s) return `O corte tem ${fmtClock(d)} e o limite de ${meta.platforms[platform]} é ${fmtClock(spec.max_s)}.`;
    if (d < spec.min_s) return `O corte é mais curto que o mínimo de ${spec.min_s} s de ${meta.platforms[platform]}.`;
    return null;
  }, [clip, spec, platform, meta.platforms]);

  const submit = async () => {
    if (!clip) return setError("Escolha um corte renderizado.");
    if (when === "at" && !at) return setError("Escolha a data e a hora.");
    const body: PublicationInput = {
      clip_id: clip.id,
      platform,
      mode: manual ? "manual" : "api",
      account_id: account?.id ?? null,
      description: texts.description,
      hashtags: texts.hashtags,
    };
    if (platform === "youtube") body.title = texts.title;
    if (when === "now" && !manual) body.publish_now = true;
    // com conta, o horário digitado é interpretado pelo servidor no fuso da conta
    if (when === "at") body.scheduled_at = manual ? localInputToIso(at, tz) : at;
    setBusy(true);
    setError(null);
    try {
      const pub = await api.createPublication(body);
      const msg =
        pub.status === "ready_manual"
          ? "Pacote pronto para postar manualmente."
          : pub.status === "pending_approval"
            ? "Publicação criada. Ela fica aguardando sua aprovação."
            : body.publish_now
              ? "Publicação colocada na fila de envio."
              : `Publicação agendada para ${fmtDateTime(pub.scheduled_at, tz)}.`;
      toast.ok(msg);
      onCreated(pub);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };

  const submitLabel = manual ? "Criar pacote" : when === "now" ? "Publicar agora" : "Agendar";

  return (
    <Dialog
      title="Nova publicação"
      onClose={onClose}
      locked={busy}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Voltar
          </Button>
          <Button variant="primary" busy={busy} disabled={loading || !clip} onClick={submit}>
            {submitLabel}
          </Button>
        </>
      }
    >
      {loading ? (
        <Loading />
      ) : loadError ? (
        <Notice tone="danger">{loadError}</Notice>
      ) : clips.length === 0 ? (
        <Notice tone="info" title="Nenhum corte renderizado">
          Só dá para publicar cortes que já foram renderizados. Abra um vídeo na Biblioteca e renderize um corte.
        </Notice>
      ) : (
        <div className="form-sections">
          <section className="form-section">
            {error && <Notice tone="danger">{error}</Notice>}
            {fixedClip ? (
              <p className="pub-fixed-clip">
                <span className="muted">Corte: </span>
                <span className="strong">{fixedClip.title || `Corte ${fixedClip.id}`}</span>
                <span className="mono muted"> · {fmtClock(fixedClip.output_duration || fixedClip.duration)}</span>
              </p>
            ) : (
              <Field label="Corte">
                <Select value={String(clipId ?? "")} onChange={(v) => setClipId(Number(v))}>
                  {clips.map((c) => (
                    <option key={c.id} value={c.id}>
                      {`${c.title || `Corte ${c.id}`} (${fmtClock(c.output_duration || c.duration)}, ${APPROVAL[c.approval].label.toLowerCase()})`}
                    </option>
                  ))}
                </Select>
              </Field>
            )}
            {clip && clip.approval !== "approved" && (
              <Notice tone="warn">
                Este corte ainda não foi aprovado. Em projetos no modo Revisão, a publicação fica aguardando sua aprovação e “publicar agora” não é aceito.
              </Notice>
            )}
            <div className="grid-2">
              <Field label="Plataforma">
                <Select value={platform} onChange={(v) => choosePlatform(v as PlatformKey)}>
                  {Object.entries(meta.platforms).map(([key, name]) => (
                    <option key={key} value={key}>
                      {wide && key === "youtube" ? "YouTube" : name}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field
                label="Conta"
                hint={
                  platformAccounts.length === 0 ? (
                    <>
                      Nenhuma conta desta plataforma conectada. <Link to="/contas">Conectar em Contas</Link>
                    </>
                  ) : undefined
                }
              >
                <Select value={target} onChange={chooseTarget}>
                  {platformAccounts.map((a) => (
                    <option key={a.id} value={a.id}>
                      {(a.label || a.username) + (a.status !== "connected" ? " (precisa reconectar)" : "")}
                    </option>
                  ))}
                  <option value="manual">Exportar para postar manualmente</option>
                </Select>
              </Field>
            </div>
            {spec?.note && <p className="field-hint">{spec.note}</p>}
            {durationProblem && <Notice tone="warn">{durationProblem}</Notice>}
            {account?.platform === "tiktok" && account.options?.tiktok_mode !== "direct" && (
              <Notice tone="info">
                Esta conta usa o modo caixa de entrada: o Clipador envia o vídeo ao TikTok e você conclui a publicação no app (legenda e privacidade são definidas lá).
              </Notice>
            )}
          </section>
          <section className="form-section">
            {manual ? (
              <RadioSet
                legend="Quando"
                name="pub-when"
                value={when === "at" ? "at" : "now"}
                onChange={setWhen}
                options={[
                  { value: "now", label: "Sem data marcada", hint: "O pacote (vídeo, capa e texto) fica pronto para baixar agora." },
                  { value: "at", label: "Planejar para uma data", hint: "Aparece no calendário como lembrete. Você continua postando manualmente." },
                ]}
              />
            ) : (
              <RadioSet
                legend="Quando"
                name="pub-when"
                value={when}
                onChange={setWhen}
                options={[
                  {
                    value: "next",
                    label: "Próximo horário livre da conta",
                    hint: when === "next" ? (slot ? <span className={slot.error ? "text-danger" : "mono"}>{slot.text}</span> : "Consultando…") : undefined,
                  },
                  { value: "at", label: "Escolher data e hora" },
                  { value: "now", label: "Publicar agora", hint: "Ignora os horários da conta, mas respeita o limite diário e o bloqueio de duplicidade." },
                ]}
              />
            )}
            {when === "at" && (
              <Field label="Data e hora" hint={`Horário no fuso ${tzLabel(tz)}.`}>
                <TextInput type="datetime-local" className="mono pub-datetime" value={at} onChange={setAt} />
              </Field>
            )}
          </section>
          <section className="form-section">
            <h3>Texto da publicação</h3>
            <PubTextFields platform={platform} {...texts} onChange={(c) => setTexts((t) => ({ ...t, ...c }))} />
          </section>
        </div>
      )}
    </Dialog>
  );
}

// ---------------------------------------------------------------------------- ações por status
function MarkPostedDialog({ pub, onClose, onDone }: { pub: Publication; onClose: () => void; onDone: () => void }) {
  const [url, setUrl] = useState("");
  const busy = useBusy();
  return (
    <Dialog
      title="Marcar como postado"
      size="sm"
      onClose={onClose}
      locked={busy.any}
      footer={
        <>
          <Button onClick={onClose} disabled={busy.any}>
            Voltar
          </Button>
          <Button
            variant="primary"
            busy={busy.is("mark")}
            onClick={() =>
              busy
                .run("mark", () => api.markPosted(pub.id, url.trim()), "Publicação marcada como postada.")
                .then((r) => r && onDone())
            }
          >
            Marcar como postado
          </Button>
        </>
      }
    >
      <div className="stack">
        <p className="soft">Use quando você mesmo postou em {pub.platform_name}. O Clipador só registra a informação; ele não publica nada aqui.</p>
        <Field label="Link do post (opcional)" hint="Com o link, a publicação aparece clicável no histórico.">
          <TextInput type="url" value={url} onChange={setUrl} placeholder="https://" />
        </Field>
      </div>
    </Dialog>
  );
}

/**
 * Botões que fazem sentido para o status atual da publicação. `quiet` (linhas de lista): as ações secundárias
 * ficam discretas e "Aprovar" usa o amarelo suave, para a lista não encher de botões cheios.
 */
export function PublicationActions({ pub, onChanged, onEdit, quiet }: { pub: Publication; onChanged: () => void; onEdit?: () => void; quiet?: boolean }) {
  const busy = useBusy();
  const confirm = useConfirm();
  const [marking, setMarking] = useState(false);
  const s = pub.status;
  const act = (key: string, fn: () => Promise<unknown>, success: string) => busy.run(`${key}-${pub.id}`, fn, success).then((r) => r !== undefined && onChanged());

  const cancel = async () => {
    const ok = await confirm({
      title: "Cancelar publicação",
      message: `A publicação de “${pub.clip_title || `corte ${pub.clip_id}`}” em ${pub.platform_name} deixa de ser enviada. O corte continua disponível.`,
      confirmLabel: "Cancelar publicação",
      danger: true,
    });
    if (ok) void act("cancel", () => api.cancelPublication(pub.id), "Publicação cancelada.");
  };
  const toManual = async () => {
    const ok = await confirm({
      title: "Converter em publicação manual",
      message: "O envio automático é trocado por um pacote (vídeo, capa e texto) para você postar manualmente.",
      confirmLabel: "Converter",
    });
    if (ok) void act("manual", () => api.toManual(pub.id), "Pacote pronto para postar manualmente.");
  };

  const secondary = quiet ? "ghost" : "default";
  return (
    <div className="row pub-actions">
      {s === "pending_approval" && (
        <Button size="sm" variant="primary" className={quiet ? "is-soft" : undefined} icon="check" busy={busy.is(`approve-${pub.id}`)} onClick={() => act("approve", () => api.approvePublication(pub.id), "Publicação aprovada e agendada.")}>
          Aprovar
        </Button>
      )}
      {(s === "failed" || s === "needs_action") && pub.account_id != null && (
        <Button size="sm" variant={secondary} icon="refresh" busy={busy.is(`retry-${pub.id}`)} onClick={() => act("retry", () => api.retryPublication(pub.id), "Nova tentativa na fila de envio.")}>
          Tentar de novo
        </Button>
      )}
      {pub.has_export && (
        <ButtonLink size="sm" variant={secondary} icon="download" href={media.publicationExport(pub.id)} download>
          Baixar pacote
        </ButtonLink>
      )}
      {(s === "ready_manual" || s === "sent_to_inbox" || s === "needs_action" || s === "failed") && (
        <Button size="sm" variant={secondary} icon="check" onClick={() => setMarking(true)}>
          Marcar como postado
        </Button>
      )}
      {(s === "failed" || s === "needs_action" || s === "scheduled" || s === "pending_approval") && (
        <Button size="sm" variant={secondary} busy={busy.is(`manual-${pub.id}`)} onClick={toManual}>
          Converter em manual
        </Button>
      )}
      {onEdit && EDITABLE.includes(s) && (
        <Button size="sm" variant={secondary} icon="edit" onClick={onEdit}>
          Editar
        </Button>
      )}
      {s !== "published" && s !== "sent_to_inbox" && s !== "publishing" && s !== "cancelled" && (
        <Button size="sm" variant={quiet ? "ghost" : "danger"} className={quiet ? "is-danger" : undefined} busy={busy.is(`cancel-${pub.id}`)} onClick={cancel}>
          Cancelar
        </Button>
      )}
      {marking && (
        <MarkPostedDialog
          pub={pub}
          onClose={() => setMarking(false)}
          onDone={() => {
            setMarking(false);
            onChanged();
          }}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- ver e editar
export function PublicationDialog({ pub, tz: viewTz, onClose, onChanged }: { pub: Publication; tz?: string; onClose: () => void; onChanged: () => void }) {
  const toast = useToast();
  const [account, setAccount] = useState<Account | null>(null);
  const [form, setForm] = useState({ at: "", title: pub.title, description: pub.description, hashtags: pub.hashtags });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const editable = EDITABLE.includes(pub.status);
  const tz = account?.timezone ?? viewTz ?? browserTz();

  useEffect(() => {
    if (pub.account_id == null) return;
    let cancelled = false;
    api.accounts().then(
      (r) => !cancelled && setAccount(r.accounts.find((a) => a.id === pub.account_id) ?? null),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [pub.account_id]);

  // depende dos valores, não do objeto: a lista de quem chama é refeita a cada polling e não pode apagar o que está sendo digitado
  const hashtagsKey = pub.hashtags.join(" ");
  const original = useMemo(
    () => ({ at: toLocalInput(pub.scheduled_at, tz), title: pub.title, description: pub.description, hashtags: pub.hashtags }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [pub.id, pub.scheduled_at, pub.title, pub.description, hashtagsKey, tz],
  );
  useEffect(() => setForm(original), [original]);
  const dirty = !sameJson(form, original);

  const save = async () => {
    const body: PublicationPatch = {};
    if (form.at !== original.at) {
      // O servidor não tira a data de uma publicação: campo vazio (ou ilegível) não pode ser ignorado e
      // tratado como salvo. Nada é enviado e o diálogo continua aberto.
      const utc = form.at ? localInputToIso(form.at, tz) : null;
      if (!utc) return setError(form.at ? "Data e hora inválidas." : "Escolha a data e a hora.");
      // com conta, o horário digitado é interpretado pelo servidor no fuso da conta
      body.scheduled_at = pub.account_id != null && account ? form.at : utc;
    }
    if (form.title !== original.title) body.title = form.title;
    if (form.description !== original.description) body.description = form.description;
    if (!sameJson(form.hashtags, original.hashtags)) body.hashtags = form.hashtags;
    setBusy(true);
    setError(null);
    try {
      await api.patchPublication(pub.id, body);
      toast.ok("Publicação atualizada.");
      onChanged();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const m = pub.metrics;
  return (
    <Dialog
      title="Publicação"
      onClose={onClose}
      locked={busy}
      footer={
        editable ? (
          <>
            <Button onClick={onClose} disabled={busy}>
              Fechar
            </Button>
            <Button variant="primary" busy={busy} disabled={!dirty} onClick={save}>
              Salvar alterações
            </Button>
          </>
        ) : (
          <Button onClick={onClose}>Fechar</Button>
        )
      }
    >
      <div className="form-sections">
        <section className="form-section">
          <div className="pub-summary">
            <div>
              <Thumb src={pub.clip_has_cover ? media.clipCover(pub.clip_id) : null} alt="" ratio="9 / 16" />
            </div>
            <div className="stack-sm">
              <Link to={`/clips/${pub.clip_id}`} className="card-title pub-dialog-title">
                {pub.clip_title || `Corte ${pub.clip_id}`}
              </Link>
              <div className="meta-line">
                <PlatformName platform={pub.platform} name={pub.platform_name} />
                <span>{pub.mode === "manual" ? "postagem manual" : pub.account_label || "conta desconectada"}</span>
              </div>
              <div>
                <PubStatusBadge status={pub.status} />
              </div>
              <dl className="kv">
                {pub.scheduled_at && (
                  <>
                    <dt>{pub.mode === "manual" ? "Planejado" : "Agendado"}</dt>
                    <dd>
                      <span className="mono">{fmtDateTime(pub.scheduled_at, tz)}</span> <span className="muted">({tzLabel(tz)})</span>
                    </dd>
                  </>
                )}
                {pub.published_at && (
                  <>
                    <dt>{pub.status === "sent_to_inbox" ? "Enviado" : "Publicado"}</dt>
                    <dd className="mono">{fmtDateTime(pub.published_at, tz)}</dd>
                  </>
                )}
                {pub.attempts > 0 && (
                  <>
                    <dt>Tentativas</dt>
                    <dd className="mono">{pub.attempts}</dd>
                  </>
                )}
                {m && (
                  <>
                    <dt>Métricas</dt>
                    <dd>
                      <span className="mono">{fmtCompact(m.views)}</span> visualizações, <span className="mono">{fmtCompact(m.likes)}</span> curtidas,{" "}
                      <span className="mono">{fmtCompact(m.comments)}</span> comentários
                      <span className="muted"> (coletadas em {fmtDateTime(m.collected_at, tz)})</span>
                    </dd>
                  </>
                )}
              </dl>
              {pub.external_url && (
                <a href={pub.external_url} target="_blank" rel="noreferrer" className="break mono pub-url">
                  {pub.external_url}
                </a>
              )}
            </div>
          </div>
          {pub.detail && <Notice tone="info">{pub.detail}</Notice>}
          {pub.last_error && <Notice tone={pub.status === "failed" || pub.status === "needs_action" ? "danger" : "warn"}>{pub.last_error}</Notice>}
          <PublicationActions pub={pub} onChanged={onChanged} />
        </section>
        {editable && (
          <section className="form-section">
            <h3>Editar publicação</h3>
            {error && <Notice tone="danger">{error}</Notice>}
            <Field label={pub.mode === "manual" ? "Data planejada" : "Data e hora do envio"} hint={`Horário no fuso ${tzLabel(tz)}.`}>
              <TextInput
                type="datetime-local"
                className="mono pub-datetime"
                value={form.at}
                onChange={(v) => {
                  // o erro na tela é sobre a data anterior ("Escolha a data e a hora.", horário recusado pelo servidor):
                  // não pode ficar ao lado de uma data já corrigida, ainda mais com o botão de salvar desabilitado
                  setError(null);
                  setForm((f) => ({ ...f, at: v }));
                }}
              />
            </Field>
            <PubTextFields platform={pub.platform} title={form.title} description={form.description} hashtags={form.hashtags} onChange={(c) => setForm((f) => ({ ...f, ...c }))} />
          </section>
        )}
        {!editable && (pub.description || pub.hashtags.length > 0) && (
          <section className="form-section">
            <h3>Texto publicado</h3>
            <dl className="kv">
              {pub.platform === "youtube" && (
                <>
                  <dt>Título</dt>
                  <dd>{pub.title}</dd>
                </>
              )}
              <dt>{pub.platform === "youtube" ? "Descrição" : "Legenda"}</dt>
              <dd style={{ whiteSpace: "pre-wrap" }}>{pub.description || "—"}</dd>
              <dt>Hashtags</dt>
              <dd>{pub.hashtags.map((t) => `#${t}`).join(" ") || "—"}</dd>
            </dl>
          </section>
        )}
      </div>
    </Dialog>
  );
}
