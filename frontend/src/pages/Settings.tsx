// Configurações em seções (abas): programa, chaves e integrações, consumo, músicas licenciadas e sessão (senha e saída).
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, errorMessage, type MusicTrack, type Settings, type StorageUsage, type Usage } from "../api";
import { useConfirm, useToast } from "../components/Feedback";
import { Badge, Button, Checkbox, Empty, Field, LoadError, Loading, Meter, Notice, PageHeader, Panel, Select, Tabs, TextInput, Textarea } from "../components/ui";
import { isDesktop } from "../desktop";
import { fmtBytes, fmtDate, fmtNumber, fmtUsd, tzLabel } from "../format";
import { useSession } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";
import { IntegrationsSection, providerLabel } from "./settings/IntegrationsSection";
import { LocalAiSection } from "./settings/LocalAiSection";
import { ProgramSection } from "./settings/ProgramSection";

const MUSIC_MAX_BYTES = 60 * 1024 * 1024;
const MUSIC_EXT = [".mp3", ".wav", ".m4a", ".ogg", ".flac"];

/** Valores pequenos (centavos por corte) precisam de mais casas para não aparecerem como zero. */
function fmtUsdFine(n: number): string {
  if (n >= 0.1 || n === 0) return fmtUsd(n);
  return `US$ ${n.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
}

// ---------------------------------------------------------------------------- instalação (somente leitura)
function EnvironmentPanel({ settings }: { settings: Settings }) {
  const { ai, media } = settings;
  return (
    <Panel title="IA e mídia">
      <dl className="kv">
        <dt>IA de texto</dt>
        <dd>
          {providerLabel(ai.provider)}
          {ai.model && <code className="mono set-model"> {ai.model}</code>}
        </dd>
        {ai.detail && (
          <>
            <dt>Situação</dt>
            <dd className="soft">{ai.detail}</dd>
          </>
        )}
        <dt>IA de visão</dt>
        <dd>
          {providerLabel(ai.vision_provider)}
          {ai.vision_model && <code className="mono set-model"> {ai.vision_model}</code>}
        </dd>
        <dt>Transcrição</dt>
        <dd>
          faster-whisper <code className="mono set-model">{ai.whisper_model}</code>
          <span className="soft"> (dispositivo: {ai.whisper_device})</span>
        </dd>
        <dt>Codificador de vídeo</dt>
        <dd className="mono">{media.encoder}</dd>
        <dt>Quadros por segundo</dt>
        <dd>
          <span className="mono">{media.render_fps} fps</span> (padrão do render)
        </dd>
        <dt>Endereço do painel</dt>
        <dd className="mono">{settings.base_url}</dd>
      </dl>
    </Panel>
  );
}

function LimitsPanel({ settings }: { settings: Settings }) {
  const l = settings.limits;
  return (
    <Panel title="Limites" quiet>
      <dl className="kv set-kv-end">
        <dt>Tamanho máximo por envio</dt>
        <dd className="mono">{fmtNumber(l.max_upload_gb, 1)} GB</dd>
        <dt>Armazenamento do Clipador</dt>
        <dd className="mono">{fmtNumber(l.storage_limit_gb, 1)} GB</dd>
        <dt>Duração máxima do vídeo</dt>
        <dd className="mono">{fmtNumber(l.max_video_hours, 1)} h</dd>
        <dt>Orçamento mensal de IA</dt>
        <dd className="mono">{l.monthly_budget_usd > 0 ? fmtUsd(l.monthly_budget_usd) : "sem orçamento definido"}</dd>
        <dt>Cota diária do YouTube</dt>
        <dd className="mono">{fmtNumber(l.youtube_daily_quota)} unidades</dd>
        <dt>Buscas no YouTube por dia</dt>
        <dd className="mono">{fmtNumber(l.youtube_search_daily_calls)}</dd>
        <dt>Envios ao YouTube por dia</dt>
        <dd className="mono">{fmtNumber(l.youtube_upload_daily_calls)}</dd>
      </dl>
      <p className="set-hint set-foot">Os limites vêm da configuração do Clipador: mude no grupo de limites em “Chaves e integrações” (ou no arquivo .env).</p>
    </Panel>
  );
}

function PreferencesPanel({ settings, onChanged }: { settings: Settings; onChanged: (s: Settings) => void }) {
  const busy = useBusy();
  const [timezones, setTimezones] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    api.accounts().then(
      (r) => !cancelled && setTimezones(r.timezones),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, []);

  const options = timezones.includes(settings.default_timezone) ? timezones : [settings.default_timezone, ...timezones];
  const change = async (tz: string) => {
    const next = await busy.run("tz", () => api.patchSettings({ default_timezone: tz }), "Fuso horário padrão atualizado.");
    if (next) onChanged(next);
  };

  return (
    <Panel title="Preferências" quiet>
      <div className="stack">
        <Field label="Fuso horário padrão" hint="Usado no calendário e nas publicações manuais. Cada conta conectada tem o próprio fuso.">
          <Select value={settings.default_timezone} onChange={change} disabled={busy.is("tz")} options={options.map((tz) => ({ value: tz, label: tzLabel(tz) }))} />
        </Field>
        <div className="row-between">
          <span>
            <span className="strong">Automação</span>
            <span className="field-hint">
              Agendamentos e pesquisas automáticas. <Link to="/">Mude no painel</Link>
            </span>
          </span>
          <Badge tone={settings.automation_paused ? "warn" : "neutral"}>{settings.automation_paused ? "Pausada" : "Ativa"}</Badge>
        </div>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------- consumo
function StorageBlock({ storage }: { storage: StorageUsage }) {
  return (
    <div className="stack-sm">
      <Meter label="Armazenamento" value={storage.used_bytes} max={storage.limit_bytes} caption={`${fmtBytes(storage.used_bytes)} de ${fmtBytes(storage.limit_bytes)}`} />
      <dl className="kv">
        <dt>Vídeos originais</dt>
        <dd className="mono">{fmtBytes(storage.videos_bytes)}</dd>
        <dt>Cortes renderizados</dt>
        <dd className="mono">{fmtBytes(storage.clips_bytes)}</dd>
        <dt>Arquivos temporários</dt>
        <dd className="mono">{fmtBytes(storage.temp_bytes)}</dd>
        <dt>Modelos de IA locais</dt>
        <dd>
          <span className="mono">{fmtBytes(storage.models_bytes)}</span> <span className="muted">(não contam no limite)</span>
        </dd>
        <dt>Livre no disco</dt>
        <dd className="mono">{fmtBytes(storage.disk_free_bytes)}</dd>
      </dl>
    </div>
  );
}

function EstimateBlock({ estimate }: { estimate: Usage["estimate"] }) {
  if (!estimate) return null;
  const free = !estimate.per_video_hour_usd && !estimate.per_clip_usd;
  return (
    <div className="stack-sm">
      <h3>Estimativa de custo de IA</h3>
      {!free && (
        <div className="set-figures">
          <div className="set-figure">
            <span className="small soft">Por hora de vídeo</span>
            <span className="set-figure-value">{fmtUsdFine(estimate.per_video_hour_usd)}</span>
          </div>
          <div className="set-figure">
            <span className="small soft">Por corte</span>
            <span className="set-figure-value">{fmtUsdFine(estimate.per_clip_usd)}</span>
          </div>
        </div>
      )}
      <p className="small soft">{estimate.basis}</p>
    </div>
  );
}

function UsagePanel({ usage }: { usage: Usage }) {
  const { ai, youtube, processing } = usage;
  return (
    <Panel title="Consumo">
      <div className="form-sections">
        <div className="form-section">
          <Meter
            label="Custo de IA neste mês"
            value={ai.cost_usd_month}
            max={ai.budget_usd}
            caption={ai.budget_usd > 0 ? `${fmtUsdFine(ai.cost_usd_month)} de ${fmtUsd(ai.budget_usd)}` : `${fmtUsdFine(ai.cost_usd_month)} (sem orçamento definido)`}
          />
          <p className="small muted">
            {usage.month_start && <>Contado desde {fmtDate(usage.month_start)}. </>}
            {ai.note}
          </p>
          {ai.by_provider.length > 0 && (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Provedor</th>
                    <th className="right">Tokens no mês</th>
                    <th className="right">Custo estimado</th>
                  </tr>
                </thead>
                <tbody>
                  {ai.by_provider.map((row) => (
                    <tr key={row.provider}>
                      <td className="break">{row.provider || "não informado"}</td>
                      <td className="right mono">{fmtNumber(row.tokens)}</td>
                      <td className="right mono">{fmtUsdFine(row.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <EstimateBlock estimate={usage.estimate} />
        </div>

        <div className="form-section">
          <h3>YouTube nas últimas 24 horas</h3>
          <Meter label="Unidades de cota da API" value={youtube.units_24h} max={youtube.units_limit} caption={`${fmtNumber(youtube.units_24h)} de ${fmtNumber(youtube.units_limit)}`} />
          <Meter label="Buscas de referências" value={youtube.search_calls_24h} max={youtube.search_limit} caption={`${fmtNumber(youtube.search_calls_24h)} de ${fmtNumber(youtube.search_limit)}`} />
          <Meter label="Envios de vídeo" value={youtube.uploads_24h} max={youtube.uploads_limit} caption={`${fmtNumber(youtube.uploads_24h)} de ${fmtNumber(youtube.uploads_limit)}`} />
        </div>

        <div className="form-section">
          <h3>Processamento neste mês</h3>
          <dl className="kv">
            <dt>Minutos transcritos</dt>
            <dd className="mono">{fmtNumber(processing.transcribed_minutes_month, 1)}</dd>
            <dt>Minutos renderizados</dt>
            <dd className="mono">{fmtNumber(processing.rendered_minutes_month, 1)}</dd>
          </dl>
          <p className="small muted">Transcrição e render rodam na sua máquina: não têm custo por uso.</p>
        </div>

        <div className="form-section">
          <h3>Armazenamento</h3>
          <StorageBlock storage={usage.storage} />
        </div>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------- músicas licenciadas
function MusicPanel() {
  const { data, error, loading, reload } = usePolling(() => api.music(), []);
  const busy = useBusy();
  const confirm = useConfirm();
  const [file, setFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [licensed, setLicensed] = useState(false);

  const ext = file ? file.name.slice(file.name.lastIndexOf(".")).toLowerCase() : "";
  const fileProblem = !file
    ? null
    : !MUSIC_EXT.includes(ext)
      ? "Formato não aceito. Envie a música em MP3, WAV, M4A, OGG ou FLAC."
      : file.size > MUSIC_MAX_BYTES
        ? `O arquivo tem ${fmtBytes(file.size)}; o máximo é 60 MB.`
        : null;
  const ready = Boolean(file) && !fileProblem && licensed && note.trim().length >= 5;

  const upload = async (e: FormEvent) => {
    e.preventDefault();
    if (!file || !ready) return;
    const res = await busy.run(
      "upload",
      () => api.uploadMusic(file, name.trim(), note.trim(), true),
      (r) => `“${r.name}” adicionada à biblioteca.`,
    );
    if (res) {
      setFile(null);
      setFileKey((k) => k + 1);
      setName("");
      setNote("");
      setLicensed(false);
      void reload();
    }
  };
  const remove = async (track: MusicTrack) => {
    const ok = await confirm({
      title: "Excluir música",
      message: `“${track.name}” será apagada do disco. Cortes que usam esta faixa passam a ser renderizados sem música.`,
      confirmLabel: "Excluir música",
      danger: true,
    });
    if (!ok) return;
    const res = await busy.run(`del-${track.id}`, () => api.deleteMusic(track.id), "Música excluída.");
    if (res) void reload();
  };

  return (
    <Panel title="Músicas licenciadas">
      <div className="stack">
        <p className="set-hint set-intro">
          Só entram aqui faixas que você declara ter licença ou autorização para usar. Elas ficam disponíveis no editor do corte, em “Áudio e marca”.
        </p>
        {loading && !data ? (
          <Loading />
        ) : error && !data ? (
          <LoadError message={error} onRetry={reload} />
        ) : data && data.length > 0 ? (
          <ul className="list">
            {data.map((track) => (
              <li key={track.id} className="set-track">
                <div className="stack-sm">
                  <span className="strong break">{track.name}</span>
                  <span className="meta-line">
                    <span className="break">Licença: {track.license_note || "não informada"}</span>
                    <span>
                      adicionada em <span className="mono">{fmtDate(track.created_at)}</span>
                    </span>
                  </span>
                </div>
                <Button size="sm" variant="ghost" className="is-danger" icon="trash" busy={busy.is(`del-${track.id}`)} onClick={() => remove(track)}>
                  Excluir
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <Empty compact title="Nenhuma música na biblioteca.">
            Envie abaixo uma faixa licenciada para poder usá-la como trilha nos cortes.
          </Empty>
        )}

        <form className="form-section set-upload" onSubmit={upload}>
          <h3>Adicionar música</h3>
          <div className="grid-2">
            <Field label="Arquivo de áudio" hint="MP3, WAV, M4A, OGG ou FLAC, até 60 MB.">
              <input
                key={fileKey}
                className="input set-file"
                type="file"
                accept=".mp3,.wav,.m4a,.ogg,.flac,audio/*"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
            </Field>
            <Field label="Nome na biblioteca (opcional)" hint="Em branco, usa o nome do arquivo.">
              <TextInput value={name} onChange={setName} maxLength={200} />
            </Field>
          </div>
          {fileProblem && <Notice tone="danger">{fileProblem}</Notice>}
          <Field label="Licença ou origem" hint="Descreva de onde vem a faixa e qual licença permite o uso (mínimo de 5 caracteres).">
            <Textarea value={note} onChange={setNote} rows={2} maxLength={1000} placeholder="Ex.: comprada na loja X, licença para uso em redes sociais" />
          </Field>
          <Checkbox label="Tenho licença ou autorização para usar esta música nos meus vídeos" checked={licensed} onChange={setLicensed} />
          <div className="form-actions">
            <Button type="submit" variant="primary" icon="upload" busy={busy.is("upload")} disabled={!ready}>
              Enviar música
            </Button>
          </div>
        </form>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------- senha e sessão
function PasswordPanel() {
  const toast = useToast();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!current) return setError("Informe a senha atual.");
    if (next.length < 8) return setError("A nova senha precisa ter pelo menos 8 caracteres.");
    if (next !== repeat) return setError("A repetição não é igual à nova senha.");
    setBusy(true);
    setError(null);
    try {
      await api.changePassword(current, next);
      toast.ok("Senha alterada.");
      setCurrent("");
      setNext("");
      setRepeat("");
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="Trocar senha">
      <form className="stack" onSubmit={submit} noValidate>
        {error && <Notice tone="danger">{error}</Notice>}
        <Field label="Senha atual">
          <TextInput type="password" value={current} onChange={setCurrent} autoComplete="current-password" />
        </Field>
        <Field label="Nova senha" hint="Mínimo de 8 caracteres.">
          <TextInput type="password" value={next} onChange={setNext} autoComplete="new-password" />
        </Field>
        <Field label="Repita a nova senha">
          <TextInput type="password" value={repeat} onChange={setRepeat} autoComplete="new-password" />
        </Field>
        <div className="form-actions">
          <Button type="submit" busy={busy} disabled={!current || !next || !repeat}>
            Trocar senha
          </Button>
        </div>
      </form>
    </Panel>
  );
}

function SessionPanel() {
  const { user, logout } = useSession();
  const [busy, setBusy] = useState(false);
  return (
    <Panel title="Sessão">
      <div className="row-between">
        <span>
          Você entrou como <span className="strong break">{user.username}</span>.
        </span>
        <Button
          icon="logout"
          busy={busy}
          onClick={() => {
            setBusy(true);
            void logout();
          }}
        >
          Sair
        </Button>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------- página
type SectionId = "programa" | "chaves" | "ia-local" | "consumo" | "musicas" | "sessao";

const SECTIONS: { id: SectionId; label: string }[] = [
  { id: "programa", label: "Programa" },
  { id: "chaves", label: "Chaves e integrações" },
  { id: "ia-local", label: "IA local" },
  { id: "consumo", label: "Consumo" },
  { id: "musicas", label: "Músicas licenciadas" },
  { id: "sessao", label: "Sessão" },
];
const SECTION_LABEL = Object.fromEntries(SECTIONS.map((s) => [s.id, s.label])) as Record<SectionId, string>;

/**
 * Painel de uma seção. Todas ficam montadas e só a atual aparece (atributo hidden): uma chave digitada pela
 * metade ou um arquivo de música já escolhido não se perdem ao trocar de aba.
 */
function SectionPane({ id, current, className, children }: { id: SectionId; current: SectionId; className?: string; children: ReactNode }) {
  return (
    <div className={`set-section ${className ?? ""}`} role="tabpanel" aria-label={SECTION_LABEL[id]} hidden={id !== current}>
      {children}
    </div>
  );
}

export function SettingsPage() {
  const settings = usePolling(() => api.settings(), []);
  const usage = usePolling(() => api.usage(), []);
  const reloadSettings = settings.reload;
  const reloadUsage = usage.reload;
  // depois de gravar chaves ou limites, as etiquetas de situação e os medidores vêm de novo do servidor
  const afterSave = useCallback(() => {
    void reloadSettings();
    void reloadUsage();
  }, [reloadSettings, reloadUsage]);

  // a seção fica no endereço (?aba=chaves); sem parâmetro, ou com um valor desconhecido, vale "programa"
  const [params, setParams] = useSearchParams();
  const wanted = params.get("aba");
  const section: SectionId = SECTIONS.find((s) => s.id === wanted)?.id ?? "programa";
  const openSection = (id: SectionId) => {
    const next = new URLSearchParams(params);
    if (id === "programa") next.delete("aba");
    else next.set("aba", id);
    setParams(next, { replace: true });
  };

  return (
    <>
      <PageHeader
        title="Configurações"
        description={isDesktop ? "O programa neste computador, chaves, consumo, músicas e acesso." : "Chaves, estado desta instalação, consumo, músicas e acesso."}
        help={
          isDesktop
            ? "O programa neste computador, as chaves de cada serviço, o consumo medido, a biblioteca de músicas e o acesso ao painel."
            : "Chaves de cada serviço, estado desta instalação, consumo medido, biblioteca de músicas e acesso ao painel."
        }
      />
      <Tabs<SectionId> label="Seções das configurações" value={section} onChange={openSection} tabs={SECTIONS} />
      <div className="settings-page">
        {settings.loading && !settings.data ? (
          <div className="set-section">
            <Loading />
          </div>
        ) : settings.error && !settings.data ? (
          <div className="set-section">
            <LoadError message={settings.error} onRetry={settings.reload} />
          </div>
        ) : null}

        <SectionPane id="programa" current={section}>
          <div className="cols-main">
            <div className="stack">
              {isDesktop && <ProgramSection settings={settings.data} reloadSettings={reloadSettings} />}
              {settings.data && <EnvironmentPanel settings={settings.data} />}
            </div>
            <div className="stack">
              {settings.data && (
                <>
                  <PreferencesPanel settings={settings.data} onChanged={settings.setData} />
                  <LimitsPanel settings={settings.data} />
                </>
              )}
            </div>
          </div>
        </SectionPane>

        <SectionPane id="chaves" current={section} className="set-narrow">
          <div className="stack">
            <IntegrationsSection settings={settings.data} onSaved={afterSave} />
          </div>
        </SectionPane>

        <SectionPane id="ia-local" current={section} className="set-narrow">
          {section === "ia-local" && <LocalAiSection />}
        </SectionPane>

        <SectionPane id="consumo" current={section} className="set-narrow">
          {usage.loading && !usage.data ? (
            <Loading label="Carregando o consumo…" />
          ) : usage.error && !usage.data ? (
            <LoadError message={usage.error} onRetry={usage.reload} />
          ) : usage.data ? (
            <UsagePanel usage={usage.data} />
          ) : null}
        </SectionPane>

        <SectionPane id="musicas" current={section} className="set-narrow">
          <MusicPanel />
        </SectionPane>

        <SectionPane id="sessao" current={section} className="set-narrower">
          <div className="stack">
            <PasswordPanel />
            <SessionPanel />
          </div>
        </SectionPane>
      </div>
    </>
  );
}
