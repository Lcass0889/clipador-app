// Calendário e opções de uma conta conectada, num diálogo (a lista de contas fica limpa).
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { api, errorMessage, type Account, type AccountPatch, type PlatformInfo, type Project, type TikTokInfo } from "../../api";
import { Dialog } from "../../components/Dialog";
import { Button, Checkbox, ChipsInput, Field, Loading, Notice, NumberInput, Select, TextInput } from "../../components/ui";
import { TIKTOK_PRIVACY, WEEKDAYS_SHORT, fmtNumber, sameJson, tzLabel } from "../../format";
import { useBusy } from "../../hooks/useBusy";

interface AccountForm {
  label: string;
  projectId: string;
  timezone: string;
  slots: string[];
  weekdays: number[];
  dailyLimit: number;
  minInterval: number;
  options: Record<string, unknown>;
}

const toForm = (a: Account): AccountForm => ({
  label: a.label,
  projectId: a.project_id == null ? "" : String(a.project_id),
  timezone: a.timezone,
  slots: [...(a.slots ?? [])].sort(),
  weekdays: [...(a.weekdays ?? [])].sort((x, y) => x - y),
  dailyLimit: a.daily_limit,
  minInterval: a.min_interval_minutes,
  options: a.options ?? {},
});

function diffForm(form: AccountForm, base: AccountForm): AccountPatch {
  const patch: AccountPatch = {};
  if (form.label !== base.label) patch.label = form.label;
  if (form.projectId !== base.projectId) {
    if (form.projectId === "") patch.clear_project = true;
    else patch.project_id = Number(form.projectId);
  }
  if (form.timezone !== base.timezone) patch.timezone = form.timezone;
  if (!sameJson(form.slots, base.slots)) patch.slots = form.slots;
  if (!sameJson(form.weekdays, base.weekdays)) patch.weekdays = form.weekdays;
  if (form.dailyLimit !== base.dailyLimit) patch.daily_limit = form.dailyLimit;
  if (form.minInterval !== base.minInterval) patch.min_interval_minutes = form.minInterval;
  // o backend substitui o dicionário inteiro: sempre vai o objeto completo
  if (!sameJson(form.options, base.options)) patch.options = form.options;
  return patch;
}

/** Resumo de uma linha do calendário da conta. */
export function scheduleSummary(a: Account): string {
  const slots = a.slots?.length ? [...a.slots].sort().join(", ") : "12:00, 18:00";
  const days =
    !a.weekdays?.length || a.weekdays.length === 7 ? "todos os dias" : [...a.weekdays].sort((x, y) => x - y).map((d) => WEEKDAYS_SHORT[d]).join(", ");
  return `${slots} · ${days} · até ${a.daily_limit}/dia`;
}

type SetOption = (key: string, value: unknown) => void;

function YouTubeOptions({ options, setOption }: { options: Record<string, unknown>; setOption: SetOption }) {
  return (
    <div className="stack">
      <Field label="Privacidade do vídeo" className="acc-narrow">
        <Select
          value={String(options.privacy ?? "public")}
          onChange={(v) => setOption("privacy", v)}
          options={[
            { value: "public", label: "Público" },
            { value: "unlisted", label: "Não listado" },
            { value: "private", label: "Privado" },
          ]}
        />
      </Field>
      <Checkbox
        label="Conteúdo feito para crianças"
        hint="Declaração exigida pelo YouTube. Marque somente se for verdade para os vídeos desta conta."
        checked={Boolean(options.made_for_kids)}
        onChange={(v) => setOption("made_for_kids", v)}
      />
      <Checkbox
        label="Enviar a capa do corte como miniatura"
        hint="Se o YouTube recusar a miniatura, o vídeo é publicado mesmo assim e o aviso aparece na publicação."
        checked={Boolean(options.set_thumbnail)}
        onChange={(v) => setOption("set_thumbnail", v)}
      />
    </div>
  );
}

function TikTokOptions({ account, options, setOption }: { account: Account; options: Record<string, unknown>; setOption: SetOption }) {
  const mode = options.tiktok_mode === "direct" ? "direct" : "inbox";
  const [info, setInfo] = useState<TikTokInfo | null>(null);
  const [infoError, setInfoError] = useState<string | null>(null);
  const [loadingInfo, setLoadingInfo] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (mode !== "direct") return;
    let cancelled = false;
    setLoadingInfo(true);
    setInfoError(null);
    api.tiktokInfo(account.id).then(
      (r) => {
        if (cancelled) return;
        setInfo(r);
        setLoadingInfo(false);
      },
      (e) => {
        if (cancelled) return;
        setInfoError(errorMessage(e));
        setLoadingInfo(false);
      },
    );
    return () => {
      cancelled = true;
    };
  }, [mode, account.id, attempt]);

  const privacy = String(options.privacy_level ?? "");
  const levels = info?.privacy_level_options ?? [];
  const forced = { disable_comment: Boolean(info?.comment_disabled), disable_duet: Boolean(info?.duet_disabled), disable_stitch: Boolean(info?.stitch_disabled) };
  const flag = (key: keyof typeof forced, label: string) => (
    <Checkbox
      label={label}
      hint={forced[key] ? "Já desativado nas configurações desta conta no TikTok." : undefined}
      checked={forced[key] || Boolean(options[key])}
      disabled={forced[key]}
      onChange={(v) => setOption(key, v)}
    />
  );

  return (
    <div className="stack">
      <Field
        label="Modo de envio"
        className="acc-narrow"
        hint={
          mode === "inbox"
            ? "O vídeo vai para a caixa de entrada do seu TikTok e você conclui a publicação no app (legenda e privacidade são definidas lá)."
            : "O Clipador publica direto. Com app não auditado, só funciona em contas privadas e o vídeo sai como “somente eu”."
        }
      >
        <Select
          value={mode}
          onChange={(v) => setOption("tiktok_mode", v)}
          options={[
            { value: "inbox", label: "Caixa de entrada (você conclui no app)" },
            { value: "direct", label: "Direct Post (publica direto)" },
          ]}
        />
      </Field>
      {mode === "direct" && (
        <>
          {loadingInfo && <Loading label="Consultando as opções desta conta no TikTok…" />}
          {infoError && (
            <Notice
              tone="danger"
              title="Não foi possível consultar o TikTok"
              action={
                <Button size="sm" icon="refresh" onClick={() => setAttempt((n) => n + 1)}>
                  Tentar de novo
                </Button>
              }
            >
              {infoError}
            </Notice>
          )}
          {info && (info.creator_nickname || info.creator_username || info.max_video_post_duration_sec) && (
            <p className="small soft">
              {(info.creator_nickname || info.creator_username) && <>Conta no TikTok: {info.creator_nickname || info.creator_username}. </>}
              {info.max_video_post_duration_sec ? (
                <>
                  Duração máxima por post nesta conta: <span className="num">{fmtNumber(info.max_video_post_duration_sec)} s</span>.
                </>
              ) : null}
            </p>
          )}
          <Field label="Privacidade do post" className="acc-narrow" hint="O TikTok exige que você escolha: não existe valor padrão. As opções vêm da própria conta.">
            <Select value={privacy} onChange={(v) => setOption("privacy_level", v)} disabled={loadingInfo && !info}>
              <option value="">Escolha…</option>
              {levels.map((level) => (
                <option key={level} value={level}>
                  {TIKTOK_PRIVACY[level] ?? level}
                </option>
              ))}
              {privacy && !levels.includes(privacy) && (
                <option value={privacy}>{(TIKTOK_PRIVACY[privacy] ?? privacy) + (info ? " (não oferecida para esta conta)" : "")}</option>
              )}
            </Select>
          </Field>
          {!privacy && <Notice tone="warn">Escolha a privacidade para poder salvar o modo Direct Post.</Notice>}
          <div className="stack-sm">
            {flag("disable_comment", "Desativar comentários")}
            {flag("disable_duet", "Desativar dueto")}
            {flag("disable_stitch", "Desativar costura (stitch)")}
          </div>
        </>
      )}
    </div>
  );
}

interface Props {
  account: Account;
  platform: PlatformInfo;
  projects: Project[];
  timezones: string[];
  /** Aberto logo depois de conectar: o texto explica que é o próximo passo. */
  justConnected?: boolean;
  onClose: () => void;
  onSaved: (account: Account) => void;
}

export function AccountSettingsDialog({ account, platform, projects, timezones, justConnected, onClose, onSaved }: Props) {
  const busy = useBusy();
  const original = useMemo(() => toForm(account), [account]);
  const [form, setForm] = useState<AccountForm>(original);
  const dirty = !sameJson(form, original);
  const set = <K extends keyof AccountForm>(key: K, value: AccountForm[K]) => setForm((f) => ({ ...f, [key]: value }));
  const setOption: SetOption = (key, value) => setForm((f) => ({ ...f, options: { ...f.options, [key]: value } }));
  const name = account.label || account.username || `Conta ${account.id}`;
  const directWithoutPrivacy = account.platform === "tiktok" && form.options.tiktok_mode === "direct" && !form.options.privacy_level;
  const tzOptions = timezones.includes(form.timezone) ? timezones : [form.timezone, ...timezones];
  const saving = busy.is("save");

  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (!dirty) return onClose();
    const updated = await busy.run("save", () => api.patchAccount(account.id, diffForm(form, original)), "Conta atualizada.");
    if (updated) {
      onSaved(updated);
      onClose();
    }
  };
  const toggleDay = (day: number) => {
    const next = form.weekdays.includes(day) ? form.weekdays.filter((d) => d !== day) : [...form.weekdays, day];
    set("weekdays", next.sort((x, y) => x - y));
  };

  return (
    <Dialog
      title={`${name} · ${platform.name}`}
      size="lg"
      onClose={onClose}
      locked={saving}
      footer={
        <>
          <Button onClick={onClose} disabled={saving}>
            {dirty ? "Descartar" : "Fechar"}
          </Button>
          <Button type="submit" form="acc-settings-form" variant="primary" busy={saving} disabled={directWithoutPrivacy}>
            Salvar
          </Button>
        </>
      }
    >
      <form id="acc-settings-form" className="stack acc-settings" onSubmit={save}>
        {justConnected && (
          <Notice tone="ok" title="Conta conectada">
            Agora defina quando esta conta publica. Os valores abaixo já funcionam; ajuste só o que quiser.
          </Notice>
        )}
        <section className="acc-settings-sec">
          <h3>Calendário de publicação</h3>
          <ChipsInput
            label="Horários"
            values={form.slots}
            onChange={(v) => set("slots", [...v].sort())}
            inputType="time"
            addLabel="Adicionar horário"
            normalize={(raw) => (/^\d{2}:\d{2}/.test(raw.trim()) ? raw.trim().slice(0, 5) : null)}
            hint="Sem nenhum horário, o Clipador usa 12:00 e 18:00."
          />
          <div className="field">
            <span className="field-label">Dias da semana</span>
            <div className="toggle-set" role="group" aria-label="Dias da semana">
              {WEEKDAYS_SHORT.map((label, day) => (
                <button key={day} type="button" className="toggle" aria-pressed={form.weekdays.includes(day)} onClick={() => toggleDay(day)}>
                  {label}
                </button>
              ))}
            </div>
            <span className="field-hint">Sem nenhum dia marcado, vale todos os dias.</span>
          </div>
          <div className="grid-3">
            <Field label="Limite por dia" hint="De 1 a 50.">
              <NumberInput value={form.dailyLimit} onChange={(v) => set("dailyLimit", Math.round(v))} min={1} max={50} step={1} />
            </Field>
            <Field label="Intervalo mínimo (min)" hint="Entre duas publicações.">
              <NumberInput value={form.minInterval} onChange={(v) => set("minInterval", Math.round(v))} min={0} max={1440} step={5} />
            </Field>
            <Field label="Fuso horário">
              <Select value={form.timezone} onChange={(v) => set("timezone", v)} options={tzOptions.map((tz) => ({ value: tz, label: tzLabel(tz) }))} />
            </Field>
          </div>
        </section>

        <section className="acc-settings-sec">
          <h3>Conta</h3>
          <div className="grid-2">
            <Field label="Nome de exibição">
              <TextInput value={form.label} onChange={(v) => set("label", v)} maxLength={160} placeholder={account.username} />
            </Field>
            <Field label="Projeto" hint="Com um projeto escolhido, a publicação automática só agenda aqui os cortes dele.">
              <Select value={form.projectId} onChange={(v) => set("projectId", v)}>
                <option value="">Todos os projetos</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
                {form.projectId !== "" && !projects.some((p) => String(p.id) === form.projectId) && <option value={form.projectId}>Projeto {form.projectId}</option>}
              </Select>
            </Field>
          </div>
        </section>

        {account.platform !== "instagram" && (
          <section className="acc-settings-sec">
            <h3>Opções do {platform.name}</h3>
            {account.platform === "youtube" && <YouTubeOptions options={form.options} setOption={setOption} />}
            {account.platform === "tiktok" && <TikTokOptions account={account} options={form.options} setOption={setOption} />}
          </section>
        )}
      </form>
    </Dialog>
  );
}
