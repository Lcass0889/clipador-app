// Fábrica de Histórias (trazida do Clipador Pro Mark 3): a IA escreve uma história em capítulos com memória
// narrativa, uma voz neural narra e o Clipador monta o vídeo completo 16:9 e cortes 9:16 nos momentos de suspense.
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Story, type StoryOptions, type StoryParams, type StoryVoice } from "../api";
import { CopyField } from "../components/CopyField";
import { Dialog } from "../components/Dialog";
import { useConfirm, useToast } from "../components/Feedback";
import { Icon } from "../components/Icon";
import { OpenReadyFolder } from "../components/OpenReadyFolder";
import {
  Badge,
  Button,
  ButtonLink,
  ColorField,
  Empty,
  Field,
  LoadError,
  Notice,
  PageHeader,
  Panel,
  Progress,
  RangeField,
  Segmented,
  Select,
  Skeleton,
  Switch,
  Textarea,
} from "../components/ui";
import { fmtClock, fmtPercent, fmtRelative, type Tone } from "../format";
import { usePolling } from "../hooks/usePolling";

const STATUS: Record<Story["status"], { label: string; tone: Tone }> = {
  queued: { label: "Na fila", tone: "neutral" },
  running: { label: "Produzindo", tone: "info" },
  done: { label: "Pronta", tone: "ok" },
  failed: { label: "Falhou", tone: "danger" },
  cancelled: { label: "Cancelada", tone: "neutral" },
};
const ENGINE_GROUP: Record<StoryVoice["engine"], string> = {
  kokoro: "Offline · Kokoro (mais natural)",
  piper: "Offline · Piper (mais rápida)",
  edge: "Online · Edge-TTS (precisa de internet)",
};
const DEFAULTS: StoryParams = {
  genre: "drama",
  premise: "",
  voice: "kokoro:pf_dora",
  speed: 1.1,
  minutes: 15,
  cuts: 5,
  allow_online: true,
  caption_style: "karaoke",
  highlight: "#FFD84D",
  background: "all",
};
const isActive = (s: Story) => s.status === "queued" || s.status === "running";

export function StoriesPage() {
  const options = usePolling(() => api.storyOptions(), [], {});
  const stories = usePolling(() => api.stories(), [], { active: (list) => list.some(isActive) });
  const [filter, setFilter] = useState<"all" | "done" | "active">("all");
  const list = stories.data ?? [];
  const shown = filter === "done" ? list.filter((s) => s.status === "done") : filter === "active" ? list.filter(isActive) : list;

  return (
    <div className="stack-lg">
      <PageHeader
        title="Histórias"
        description="A IA escreve, uma voz neural narra e o Clipador monta o vídeo completo e os cortes de suspense."
        actions={<OpenReadyFolder />}
        help={
          <>
            <p>
              Cada história é escrita em capítulos com <strong>memória narrativa</strong> (nomes, fatos e pistas ficam
              consistentes do começo ao fim), narrada por uma voz neural e montada sobre os seus vídeos de fundo, com
              legenda palavra a palavra. No fim saem o <strong>vídeo completo 16:9</strong> para o YouTube e{" "}
              <strong>cortes 9:16</strong> nos momentos de suspense, com o convite para a história completa.
            </p>
            <p>
              As histórias são ficção original no formato de relatos; a descrição sempre avisa isso. Tudo fica também em
              Vídeos\Clipador\Histórias, com o roteiro e o texto para postar.
            </p>
          </>
        }
      />

      <div className="stories-layout">
        <div className="stories-form-col">
          {options.data ? (
            <StoryForm options={options.data} onCreated={() => void stories.reload()} onBackgrounds={() => void options.reload()} />
          ) : options.error ? (
            <LoadError message={options.error} onRetry={options.reload} />
          ) : (
            <Skeleton variant="cards" count={1} />
          )}
        </div>

        <div className="stack">
          <div className="row-between">
            <h2 className="section-title">Produções</h2>
            <Segmented
              label="Filtrar histórias"
              value={filter}
              onChange={setFilter}
              options={[
                { value: "all", label: "Todas", count: stories.data ? list.length : undefined },
                { value: "active", label: "Em produção", count: stories.data ? list.filter(isActive).length : undefined },
                { value: "done", label: "Prontas", count: stories.data ? list.filter((s) => s.status === "done").length : undefined },
              ]}
            />
          </div>
          {stories.loading && !stories.data ? (
            <Skeleton variant="cards" count={2} />
          ) : stories.error && !stories.data ? (
            <LoadError message={stories.error} onRetry={stories.reload} />
          ) : shown.length === 0 ? (
            <Empty icon="book" title={filter === "all" ? "Nenhuma história ainda" : "Nada aqui"}>
              {filter === "all"
                ? "Escolha o gênero, a duração e a voz ao lado e clique em Produzir história. Uma história de 15 minutos leva de 10 a 40 minutos, conforme a IA e a máquina."
                : "Troque o filtro para ver as outras histórias."}
            </Empty>
          ) : (
            shown.map((s) => <StoryCard key={s.id} story={s} onChanged={() => void stories.reload()} />)
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------- formulário
function StoryForm({ options, onCreated, onBackgrounds }: { options: StoryOptions; onCreated: () => void; onBackgrounds: () => void }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [p, setP] = useState<StoryParams>({ ...DEFAULTS, voice: options.default_voice || DEFAULTS.voice });
  const [busy, setBusy] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [uploading, setUploading] = useState(false);
  const audio = useRef<HTMLAudioElement | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const set = <K extends keyof StoryParams>(k: K, v: StoryParams[K]) => setP((old) => ({ ...old, [k]: v }));
  const voice = options.voices.find((v) => v.id === p.voice);
  const noAi = options.ai.provider === "none";

  useEffect(() => () => audio.current?.pause(), []);

  const grouped = useMemo(() => {
    const out: Record<string, StoryVoice[]> = {};
    for (const v of options.voices) (out[v.engine] ??= []).push(v);
    return out;
  }, [options.voices]);

  const preview = async () => {
    setPreviewing(true);
    try {
      const blob = await api.voicePreview(p.voice, p.speed);
      audio.current?.pause();
      const el = new Audio(URL.createObjectURL(blob));
      audio.current = el;
      await el.play();
    } catch (err) {
      toast.error(err);
    } finally {
      setPreviewing(false);
    }
  };

  const submit = async () => {
    if (p.minutes >= 25) {
      const ok = await confirm({
        title: "Produzir uma história longa?",
        message: `Uma história de ${p.minutes} minutos ocupa a fila pesada por bastante tempo (a IA escreve cerca de ${Math.round(p.minutes * 150)} palavras). Os cortes de lives esperam ela terminar.`,
        confirmLabel: "Produzir",
      });
      if (!ok) return;
    }
    setBusy(true);
    try {
      await api.createStory(p);
      toast.ok("História na fila. Você pode acompanhar aqui ao lado.");
      onCreated();
    } catch (err) {
      toast.error(err);
    } finally {
      setBusy(false);
    }
  };

  const upload = async (files: FileList | null) => {
    if (!files?.length) return;
    setUploading(true);
    try {
      for (const f of Array.from(files)) await api.uploadStoryBackground(f);
      toast.ok(files.length === 1 ? "Vídeo de fundo adicionado." : `${files.length} vídeos de fundo adicionados.`);
      onBackgrounds();
    } catch (err) {
      toast.error(err);
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  };

  const removeBackground = async (name: string) => {
    const ok = await confirm({ title: "Remover o vídeo de fundo?", message: name, confirmLabel: "Remover", danger: true });
    if (!ok) return;
    try {
      await api.deleteStoryBackground(name);
      if (p.background === name) set("background", "all");
      onBackgrounds();
    } catch (err) {
      toast.error(err);
    }
  };

  return (
    <Panel title="Nova história" className="story-form">
      <div className="stack">
        {noAi ? (
          <Notice
            tone="warn"
            title="Ligue uma IA para escrever"
            action={<ButtonLink to="/configuracoes" size="sm">Configurar</ButtonLink>}
          >
            A Fábrica usa a mesma IA dos cortes: o Claude (chave da API) ou o Ollama, local e sem custo. Em Configurações você
            vê o hardware e baixa o modelo recomendado.
          </Notice>
        ) : (
          <p className="small muted story-ai">
            <Icon name="spark" size={13} /> Escrita por <span className="mono">{options.ai.model || options.ai.provider}</span>
          </p>
        )}

        <Field label="Gênero">
          <Select value={p.genre} onChange={(v) => set("genre", v)} options={options.genres.map((g) => ({ value: g.id, label: g.label }))} />
        </Field>
        <Field label="Premissa (opcional)" hint="Uma ideia que a IA desenvolve. Vazio: ela cria a partir do gênero.">
          <Textarea
            value={p.premise}
            onChange={(v) => set("premise", v)}
            rows={3}
            maxLength={1500}
            placeholder="Ex.: herdei a casa do meu avô e encontrei fitas gravadas com a minha própria voz…"
          />
        </Field>

        <div className="grid-2">
          <RangeField label="Duração" value={p.minutes} onChange={(v) => set("minutes", v)} min={3} max={45} step={1} format={(v) => `${v} min`} />
          <RangeField label="Cortes 9:16" value={p.cuts} onChange={(v) => set("cuts", v)} min={0} max={10} step={1} format={(v) => (v === 0 ? "nenhum" : String(v))} />
        </div>

        <div className="story-voice">
          <Field label="Voz da narração">
            <Select value={p.voice} onChange={(v) => set("voice", v)}>
              {(Object.keys(ENGINE_GROUP) as StoryVoice["engine"][]).map((engine) =>
                grouped[engine]?.length ? (
                  <optgroup key={engine} label={ENGINE_GROUP[engine]}>
                    {grouped[engine].map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.label}
                      </option>
                    ))}
                  </optgroup>
                ) : null,
              )}
            </Select>
          </Field>
          <Button icon="play" onClick={() => void preview()} busy={previewing} title="Ouvir uma frase com esta voz">
            Ouvir
          </Button>
        </div>
        {voice && !voice.installed && (
          <p className="small muted">
            <Icon name="download" size={13} /> Na primeira vez a voz baixa cerca de {voice.download_mb} MB (fica guardada para as próximas).
          </p>
        )}
        {voice?.online && <p className="small muted">Voz online: o texto da história é enviado ao serviço de voz da Microsoft.</p>}
        <RangeField label="Velocidade da voz" value={p.speed} onChange={(v) => set("speed", v)} min={0.8} max={1.4} step={0.02} format={(v) => `${v.toFixed(2)}×`} />

        <div className="grid-2">
          <Field label="Legenda">
            <Select value={p.caption_style} onChange={(v) => set("caption_style", v)} options={options.caption_styles.map((c) => ({ value: c.id, label: c.label }))} />
          </Field>
          <ColorField label="Cor do destaque" value={p.highlight} onChange={(v) => set("highlight", v)} />
        </div>

        <div className="story-bgs">
          <Field label="Vídeo de fundo" hint={options.backgrounds.length === 0 ? "Sem vídeos de fundo: o Clipador usa um degradê escuro animado." : "Gameplay, ASMR, paisagens… o som do fundo é descartado."}>
            <Select value={p.background} onChange={(v) => set("background", v)}>
              <option value="all">{options.backgrounds.length ? "Todos, em ordem aleatória" : "Degradê escuro animado"}</option>
              {options.backgrounds.map((b) => (
                <option key={b.name} value={b.name}>
                  {b.name}
                </option>
              ))}
            </Select>
          </Field>
          <div className="row">
            <input ref={fileInput} type="file" accept="video/*" multiple hidden onChange={(e) => void upload(e.target.files)} />
            <Button size="sm" icon="upload" busy={uploading} onClick={() => fileInput.current?.click()}>
              Adicionar fundo
            </Button>
            {options.backgrounds.length > 0 && (
              <details className="story-bg-list">
                <summary className="small muted">{options.backgrounds.length} vídeo(s) de fundo</summary>
                <ul>
                  {options.backgrounds.map((b) => (
                    <li key={b.name} className="row-between">
                      <span className="small ellipsis" title={b.name}>
                        {b.name} <span className="muted num">· {b.size_mb} MB</span>
                      </span>
                      <Button size="sm" variant="ghost" icon="trash" aria-label={`Remover ${b.name}`} onClick={() => void removeBackground(b.name)} />
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        </div>

        {!voice?.online && (
          <Switch
            label="Usar a voz online se a local falhar"
            hint="Kokoro → Piper → Edge-TTS, como no Clipador Pro Mark 3."
            checked={p.allow_online}
            onChange={(v) => set("allow_online", v)}
          />
        )}

        <Button variant="primary" icon="spark" busy={busy} disabled={noAi} onClick={() => void submit()} className="story-submit">
          Produzir história
        </Button>
        <p className="small muted story-estimate">
          ≈ {Math.round(p.minutes * 150).toLocaleString("pt-BR")} palavras narradas · vídeo 16:9{p.cuts ? ` + ${p.cuts} corte(s) 9:16` : ""}
        </p>
      </div>
    </Panel>
  );
}

// ---------------------------------------------------------------------------- cartão de cada história
function StoryCard({ story: s, onChanged }: { story: Story; onChanged: () => void }) {
  const toast = useToast();
  const confirm = useConfirm();
  const [script, setScript] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const st = STATUS[s.status];
  const active = isActive(s);
  const voiceName = s.engine || s.params.voice?.split(":")[1] || "";

  const act = async (fn: () => Promise<unknown>, okText?: string) => {
    setBusy(true);
    try {
      await fn();
      if (okText) toast.ok(okText);
      onChanged();
    } catch (err) {
      toast.error(err);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    const ok = await confirm({
      title: "Apagar a história?",
      message: "O vídeo, os cortes e o roteiro saem do Clipador. A cópia em Vídeos\\Clipador\\Histórias continua lá.",
      confirmLabel: "Apagar",
      danger: true,
    });
    if (ok) await act(() => api.deleteStory(s.id), "História apagada.");
  };

  const openScript = async () => {
    try {
      setScript(await api.storyScript(s.id));
    } catch (err) {
      toast.error(err);
    }
  };

  return (
    <article className={`story-card is-${s.status}`}>
      <header className="story-head">
        <div className="story-title-block">
          <div className="row">
            <Badge tone={st.tone}>{st.label}</Badge>
            <span className="small muted">{fmtRelative(s.created_at)}</span>
          </div>
          <h3 className="story-title">{s.title || (active ? "Escrevendo o plano da história…" : "História sem título")}</h3>
          <p className="small muted story-meta">
            {[
              s.duration ? `${fmtClock(s.duration)} de narração` : `${s.params.minutes ?? "?"} min planejados`,
              s.words ? `${s.words.toLocaleString("pt-BR")} palavras` : null,
              voiceName ? `voz ${voiceName}` : null,
              s.cuts.length ? `${s.cuts.length} corte(s)` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        <div className="row story-actions">
          {active && (
            <Button size="sm" icon="stop" busy={busy} onClick={() => void act(() => api.cancelStory(s.id), "Cancelamento pedido.")}>
              Cancelar
            </Button>
          )}
          {(s.status === "failed" || s.status === "cancelled") && (
            <Button size="sm" icon="refresh" busy={busy} onClick={() => void act(() => api.retryStory(s.id), "História de volta na fila.")}>
              Tentar de novo
            </Button>
          )}
          {(s.status !== "queued" || s.title) && !active && (
            <Button size="sm" icon="text" onClick={() => void openScript()}>
              Roteiro
            </Button>
          )}
          {!active && <Button size="sm" variant="ghost" icon="trash" aria-label="Apagar história" onClick={() => void remove()} />}
        </div>
      </header>

      {active && s.job && (
        <div className="story-progress">
          <div className="row-between small">
            <span>{s.job.status === "queued" ? "Aguardando a vez na fila" : s.job.stage || "Começando"}</span>
            <span className="mono muted">{s.job.status === "running" ? fmtPercent(s.job.progress) : ""}</span>
          </div>
          <Progress value={s.job.status === "running" ? s.job.progress : null} label="Produção da história" />
        </div>
      )}

      {s.status === "failed" && s.error && (
        <Notice tone="danger" title="O que aconteceu">
          {s.error}
        </Notice>
      )}

      {s.status === "done" && (
        <div className="story-media">
          {s.has_full && (
            <figure className="story-full">
              <video src={api.storyFullUrl(s.id)} controls preload="metadata" />
              <figcaption className="small muted">Vídeo completo · 16:9</figcaption>
            </figure>
          )}
          {s.cuts.length > 0 && (
            <div className="story-cuts" role="list" aria-label="Cortes 9:16">
              {s.cuts.map((c) => (
                <figure key={c.n} className="story-cut" role="listitem">
                  <video src={api.storyCutUrl(s.id, c.n)} controls preload="metadata" />
                  <figcaption>
                    <span className="story-cut-hook" title={c.hook}>
                      {c.hook}
                    </span>
                    <span className="small muted">
                      {c.category} · {fmtClock(c.duration)}
                    </span>
                  </figcaption>
                </figure>
              ))}
            </div>
          )}
          <details className="story-texts">
            <summary>Texto para postar</summary>
            <div className="stack-sm">
              <CopyField label="Título" value={s.title} />
              <CopyField label="Descrição" value={s.description} />
              <CopyField label="Hashtags" value={s.hashtags} />
            </div>
          </details>
        </div>
      )}

      {script !== null && (
        <Dialog title={s.title || "Roteiro"} size="lg" onClose={() => setScript(null)}>
          <pre className="story-script">{script}</pre>
        </Dialog>
      )}
    </article>
  );
}
