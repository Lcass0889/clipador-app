// Projetos: dados do canal, preferências de corte e identidade visual (logotipo, chamada final, legendas).
import { useMemo, useRef, useState } from "react";
import { api, errorMessage, media, type CaptionOptions, type Meta, type NameTag, type Prefs, type Project, type ProjectInput } from "../api";
import { Dialog } from "../components/Dialog";
import { useConfirm, useToast } from "../components/Feedback";
import {
  Badge,
  Button,
  ButtonLink,
  Checkbox,
  ChipsInput,
  ColorField,
  Empty,
  Field,
  IconButton,
  LoadError,
  Notice,
  NumberInput,
  PageHeader,
  RadioSet,
  RangeField,
  Select,
  Skeleton,
  Tabs,
  TextInput,
  Textarea,
} from "../components/ui";
import { LANGUAGES, fmtNumber, fmtPercent, languageLabel, round, sameJson } from "../format";
import { optionsFrom, useMeta } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";
import { LiveSection, type LiveForm } from "./projects/LiveSection";
import { PROJECT_TEMPLATES, mergeGlossary, type ProjectTemplate } from "./projects/templates";

type Mode = "review" | "auto";
type FormTab = "projeto" | "live" | "preferencias" | "marca";

interface BrandForm extends LiveForm {
  cta_text: string;
  cta_duration: number;
  accent: string;
  logo_position: string;
  logo_width: number;
  logo_opacity: number;
  hook_background: string;
  cap_font: string;
  cap_style: string;
  cap_primary: string;
  cap_highlight: string;
  cap_outline: string;
  cap_size: string;
  cap_uppercase: "" | "sim" | "nao";
}
interface FormState {
  name: string;
  game: string;
  channel_name: string;
  niche: string;
  audience: string;
  language: string;
  tone: string;
  mode: Mode;
  prefs: Prefs;
  brand: BrandForm;
}

const MODE_LABEL: Record<Mode, string> = { review: "Revisão", auto: "Automático" };
const MODE_HINT: Record<Mode, string> = {
  review: "Você aprova cada corte antes de agendar.",
  auto: "Cortes renderizados são aprovados e agendados sozinhos nas contas com publicação automática.",
};
const LOGO_POSITIONS = [
  { value: "top_left", label: "Em cima, à esquerda" },
  { value: "top_right", label: "Em cima, à direita" },
  { value: "bottom_left", label: "Embaixo, à esquerda" },
  { value: "bottom_right", label: "Embaixo, à direita" },
];
const CAPTION_SIZES = [64, 72, 80, 88, 96, 104, 112, 120, 128];
// backends sem meta.edit_styles continuam com as duas opções conhecidas
const EDIT_STYLES_FALLBACK: Record<string, string> = { cortes: "Cortes de live (direto, sem efeitos)", dinamico: "Dinâmico (zooms, efeitos sonoros e transições)" };
const EDIT_STYLE_HINT: Record<string, string> = {
  cortes: "Como os canais de cortes: começa direto no momento, sem zoom nem efeito sonoro, com o título na emenda entre a câmera e o jogo e a legenda em frases.",
  dinamico: "Zooms nos picos, efeitos sonoros e transições, na intensidade abaixo.",
};

function formFrom(project: Project | null, meta: Meta): FormState {
  const brand = project?.brand ?? {};
  const cap = brand.captions ?? {};
  const prefs: Prefs = { ...meta.default_prefs, ...(project?.prefs ?? {}) };
  const streamer = brand.streamer;
  return {
    name: project?.name ?? "",
    game: project?.game ?? "",
    channel_name: project?.channel_name ?? "",
    niche: project?.niche ?? "",
    audience: project?.audience ?? "",
    language: project?.language || "pt",
    tone: project?.tone ?? "",
    mode: project?.mode === "auto" ? "auto" : "review",
    prefs: {
      ...prefs,
      priorities: [...(prefs.priorities ?? [])],
      avoid_words: [...(prefs.avoid_words ?? [])],
      themes: prefs.themes ?? "",
      glossary: (prefs.glossary ?? []).map(([a, b]) => [a, b] as [string, string]),
      cam_rect: prefs.cam_rect ?? null,
      source_rights: prefs.source_rights ?? "own",
      clips_per_hour: prefs.clips_per_hour ?? 6,
      edit_style: prefs.edit_style || "cortes",
      cam_height: prefs.cam_height ?? 0.38,
      chat_lag_s: prefs.chat_lag_s ?? 18,
      publish_delay_hours: prefs.publish_delay_hours ?? 0,
      title_style: prefs.title_style === "normal" ? "normal" : "cortes",
    },
    brand: {
      st_name: streamer?.name ?? "",
      st_handle: streamer?.handle ?? "",
      st_platform: streamer?.platform ?? "twitch",
      st_official: Boolean(streamer?.official),
      nametag_enabled: brand.nametag?.enabled ?? true,
      nametag_position: brand.nametag?.position ?? "auto",
      cta_text: brand.cta_text ?? "",
      cta_duration: brand.cta_duration ?? 2.5,
      accent: brand.accent ?? "#E11D48",
      logo_position: brand.logo_position ?? "top_left",
      logo_width: brand.logo_width ?? 170,
      logo_opacity: brand.logo_opacity ?? 0.92,
      hook_background: brand.hook_background ?? "#111111",
      cap_font: cap.font ?? "",
      cap_style: cap.style ?? "",
      cap_primary: cap.primary ?? "",
      cap_highlight: cap.highlight ?? "",
      cap_outline: cap.outline ?? "",
      cap_size: cap.size != null ? String(cap.size) : "",
      cap_uppercase: cap.uppercase == null ? "" : cap.uppercase ? "sim" : "nao",
    },
  };
}

function inputFrom(form: FormState): ProjectInput {
  const b = form.brand;
  // só entram as legendas que o projeto realmente sobrescreve; o resto segue o perfil de edição
  const captions: CaptionOptions = {};
  if (b.cap_font) captions.font = b.cap_font;
  if (b.cap_style) captions.style = b.cap_style;
  if (b.cap_primary) captions.primary = b.cap_primary;
  if (b.cap_highlight) captions.highlight = b.cap_highlight;
  if (b.cap_outline) captions.outline = b.cap_outline;
  if (b.cap_size) captions.size = Number(b.cap_size);
  if (b.cap_uppercase) captions.uppercase = b.cap_uppercase === "sim";
  return {
    name: form.name.trim(),
    game: form.game.trim(),
    channel_name: form.channel_name.trim(),
    niche: form.niche.trim(),
    audience: form.audience.trim(),
    language: form.language,
    tone: form.tone.trim(),
    mode: form.mode,
    prefs: {
      ...form.prefs,
      themes: form.prefs.themes.trim(),
      glossary: form.prefs.glossary.map(([a, b]) => [a.trim(), b.trim()] as [string, string]).filter(([a, b]) => a && b),
    },
    brand: {
      streamer: b.st_name.trim() || b.st_handle.trim() ? { name: b.st_name.trim(), handle: b.st_handle.replace(/^@/, "").trim(), platform: b.st_platform, official: b.st_official } : undefined,
      nametag: { enabled: b.nametag_enabled, position: b.nametag_position as NameTag["position"] },
      cta_text: b.cta_text.trim(),
      cta_duration: b.cta_duration,
      accent: b.accent,
      logo_position: b.logo_position,
      logo_width: b.logo_width,
      logo_opacity: b.logo_opacity,
      hook_background: b.hook_background,
      captions,
    },
  };
}

// ---------------------------------------------------------------------------- logotipo
function LogoBox({ project }: { project: Project }) {
  const toast = useToast();
  const confirm = useConfirm();
  const busy = useBusy();
  const fileRef = useRef<HTMLInputElement>(null);
  const [hasLogo, setHasLogo] = useState(Boolean(project.brand.has_logo));
  const [version, setVersion] = useState(() => Date.now());

  const upload = (file: File | undefined) => {
    if (!file) return;
    void busy
      .run("logo-upload", () => api.uploadLogo(project.id, file), "Logotipo enviado.")
      .then((updated) => {
        if (updated) {
          setHasLogo(true);
          setVersion(Date.now());
        }
        if (fileRef.current) fileRef.current.value = "";
      });
  };
  const remove = async () => {
    const ok = await confirm({ title: "Remover logotipo", message: "Os próximos renders deste projeto saem sem logotipo. Cortes já renderizados não mudam.", confirmLabel: "Remover", danger: true });
    if (!ok) return;
    const updated = await busy.run("logo-remove", () => api.deleteLogo(project.id));
    if (updated) {
      setHasLogo(false);
      toast.ok("Logotipo removido.");
    }
  };

  return (
    <div className="logo-box">
      <div className="logo-preview">{hasLogo ? <img src={media.projectLogo(project.id, version)} alt="Logotipo atual do projeto" /> : <span className="muted small">Sem logotipo</span>}</div>
      <div className="stack-sm">
        <label className="field">
          <span className="field-label">{hasLogo ? "Trocar logotipo" : "Enviar logotipo"}</span>
          <input ref={fileRef} className="file-input" type="file" accept="image/png,image/jpeg,image/webp" disabled={busy.any} onChange={(e) => upload(e.target.files?.[0])} />
          <span className="field-hint">PNG, JPG ou WEBP com até 5 MB. PNG com fundo transparente fica melhor sobre o vídeo. O envio vale na hora, sem precisar salvar.</span>
        </label>
        {busy.is("logo-upload") && (
          <span className="row small soft" role="status">
            <span className="spinner" aria-hidden="true" />
            Enviando…
          </span>
        )}
        {hasLogo && (
          <div>
            <Button size="sm" variant="danger" icon="trash" busy={busy.is("logo-remove")} onClick={remove}>
              Remover logotipo
            </Button>
          </div>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------- formulário
function ProjectDialog({ project, onClose, onSaved }: { project: Project | null; onClose: () => void; onSaved: () => void }) {
  const meta = useMeta();
  const toast = useToast();
  const confirm = useConfirm();
  const initial = useMemo(() => formFrom(project, meta), [project, meta]);
  const [form, setForm] = useState<FormState>(initial);
  const [tab, setTab] = useState<FormTab>("projeto");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const dirty = !sameJson(form, initial);

  const set = (changes: Partial<FormState>) => setForm((f) => ({ ...f, ...changes }));
  const setPrefs = (changes: Partial<Prefs>) => setForm((f) => ({ ...f, prefs: { ...f.prefs, ...changes } }));
  const setBrand = (changes: Partial<BrandForm>) => setForm((f) => ({ ...f, brand: { ...f.brand, ...changes } }));

  const languageOptions = useMemo(() => {
    const codes = Object.keys(LANGUAGES);
    if (form.language && !codes.includes(form.language)) codes.push(form.language);
    return codes.map((code) => ({ value: code, label: languageLabel(code) }));
  }, [form.language]);
  const editStyleOptions = useMemo(() => {
    const styles = { ...(meta.edit_styles && Object.keys(meta.edit_styles).length ? meta.edit_styles : EDIT_STYLES_FALLBACK) };
    if (form.prefs.edit_style && !styles[form.prefs.edit_style]) styles[form.prefs.edit_style] = form.prefs.edit_style;
    return optionsFrom(styles);
  }, [meta.edit_styles, form.prefs.edit_style]);
  const sizeOptions = useMemo(() => {
    const sizes = [...CAPTION_SIZES];
    const current = Number(form.brand.cap_size);
    if (form.brand.cap_size && !sizes.includes(current)) sizes.push(current);
    return sizes.sort((a, b) => a - b);
  }, [form.brand.cap_size]);

  const requestClose = async () => {
    if (saving) return;
    if (!dirty || (await confirm({ title: "Descartar alterações", message: "As mudanças feitas neste formulário ainda não foram salvas.", confirmLabel: "Descartar", danger: true }))) onClose();
  };

  const save = async () => {
    if (!form.name.trim()) {
      setTab("projeto");
      return setError("Dê um nome ao projeto.");
    }
    if (form.prefs.max_duration < form.prefs.min_duration + 3) {
      setTab("preferencias");
      return setError("A duração máxima precisa ser pelo menos 3 segundos maior que a mínima.");
    }
    setSaving(true);
    setError(null);
    try {
      const body = inputFrom(form);
      if (project) await api.updateProject(project.id, body);
      else await api.createProject(body);
      toast.ok(project ? "Projeto salvo." : "Projeto criado. Para enviar o logotipo, abra Editar.");
      onSaved();
    } catch (e) {
      setError(errorMessage(e));
      setSaving(false);
    }
  };

  const [appliedTemplate, setAppliedTemplate] = useState<string | null>(null);
  const applyTemplate = (t: ProjectTemplate) => {
    setForm((f) => ({
      ...f,
      game: t.game,
      niche: f.niche.trim() || t.niche,
      audience: f.audience.trim() || t.audience,
      tone: f.tone.trim() || t.tone,
      prefs: { ...f.prefs, ...t.prefs, glossary: mergeGlossary(f.prefs.glossary, t.prefs.glossary ?? []) },
      brand: { ...f.brand, ...t.captions },
    }));
    setAppliedTemplate(t.id);
    toast.ok(`Modelo ${t.label} aplicado. Confira e salve o projeto.`);
  };

  const togglePriority = (kind: string) => {
    const has = form.prefs.priorities.includes(kind);
    setPrefs({ priorities: has ? form.prefs.priorities.filter((k) => k !== kind) : [...form.prefs.priorities, kind] });
  };

  return (
    <Dialog
      title={project ? `Editar projeto` : "Novo projeto"}
      size="lg"
      onClose={() => void requestClose()}
      locked={saving}
      footer={
        <>
          <Button onClick={() => void requestClose()} disabled={saving}>
            Voltar
          </Button>
          <Button variant="primary" busy={saving} disabled={project != null && !dirty} onClick={save}>
            {project ? "Salvar alterações" : "Criar projeto"}
          </Button>
        </>
      }
    >
      <div className="stack">
        <Tabs<FormTab>
          label="Seções do projeto"
          value={tab}
          onChange={setTab}
          tabs={[
            { id: "projeto", label: "Projeto" },
            { id: "live", label: "Streamer e live" },
            { id: "preferencias", label: "Preferências de corte" },
            { id: "marca", label: "Marca e legendas" },
          ]}
        />
        {error && <Notice tone="danger">{error}</Notice>}

        {tab === "projeto" && (
          <div className="form-sections">
            <section className="form-section">
              <h3>Modelo</h3>
              <p className="field-hint">Preenche o projeto com a configuração recomendada. Dá para mudar qualquer item depois, antes de salvar.</p>
              <div className="stack-sm">
                {PROJECT_TEMPLATES.map((t) => (
                  <div key={t.id} className="stack-sm">
                    <div>
                      <Button size="sm" icon={appliedTemplate === t.id ? "check" : undefined} onClick={() => applyTemplate(t)}>
                        {appliedTemplate === t.id ? `${t.label}: aplicado` : `Usar modelo ${t.label}`}
                      </Button>
                    </div>
                    <span className="field-hint">{t.hint}</span>
                  </div>
                ))}
              </div>
            </section>
            <section className="form-section">
              <h3>Identificação</h3>
              <div className="grid-2">
                <Field label="Nome do projeto">
                  <TextInput value={form.name} onChange={(v) => set({ name: v })} maxLength={160} required />
                </Field>
                <Field label="Jogo" hint="Em branco, o Clipador tenta identificar o jogo em cada vídeo.">
                  <TextInput value={form.game} onChange={(v) => set({ game: v })} maxLength={160} placeholder="Ex.: Valorant" />
                </Field>
                <Field label="Nome do canal">
                  <TextInput value={form.channel_name} onChange={(v) => set({ channel_name: v })} maxLength={160} />
                </Field>
                <Field label="Idioma dos vídeos">
                  <Select value={form.language} onChange={(v) => set({ language: v })} options={languageOptions} />
                </Field>
              </div>
            </section>
            <section className="form-section">
              <h3>Público e tom</h3>
              <div className="grid-2">
                <Field label="Nicho" hint="Ex.: FPS competitivo, terror indie.">
                  <TextInput value={form.niche} onChange={(v) => set({ niche: v })} maxLength={200} />
                </Field>
                <Field label="Público" hint="Ex.: jogadores casuais de 16 a 25 anos.">
                  <TextInput value={form.audience} onChange={(v) => set({ audience: v })} maxLength={200} />
                </Field>
                <Field label="Tom de voz" hint="Usado nos títulos e legendas gerados. Ex.: descontraído e direto." className="span-all">
                  <TextInput value={form.tone} onChange={(v) => set({ tone: v })} maxLength={200} />
                </Field>
              </div>
            </section>
            <section className="form-section">
              <RadioSet<Mode>
                legend="Modo de trabalho"
                name="project-mode"
                value={form.mode}
                onChange={(v) => set({ mode: v })}
                options={[
                  { value: "review", label: "Revisão", hint: "Você aprova cada corte antes de agendar." },
                  { value: "auto", label: "Automático", hint: "Cortes renderizados são aprovados e agendados sozinhos nas contas com publicação automática." },
                ]}
              />
            </section>
          </div>
        )}

        {tab === "live" && (
          <LiveSection projectId={project?.id ?? null} form={form.brand} prefs={form.prefs} onForm={(changes) => setBrand(changes)} onPrefs={setPrefs} />
        )}

        {tab === "preferencias" && (
          <div className="form-sections">
            <section className="form-section">
              <h3>Duração e quantidade</h3>
              <div className="grid-3">
                <Field label="Duração mínima (s)">
                  <NumberInput value={form.prefs.min_duration} onChange={(v) => setPrefs({ min_duration: v })} min={5} max={170} />
                </Field>
                <Field label="Duração máxima (s)">
                  <NumberInput value={form.prefs.max_duration} onChange={(v) => setPrefs({ max_duration: v })} min={8} max={180} />
                </Field>
                <Field label="Cortes por vídeo">
                  <NumberInput value={form.prefs.clips_per_video} onChange={(v) => setPrefs({ clips_per_video: Math.round(v) })} min={1} max={30} />
                </Field>
              </div>
            </section>
            <section className="form-section">
              <h3>O que priorizar</h3>
              <div className="field">
                <span className="field-label" id="priorities-label">
                  Tipos de momento prioritários
                </span>
                <div className="toggle-set" role="group" aria-labelledby="priorities-label">
                  {Object.entries(meta.kinds).map(([kind, label]) => (
                    <button key={kind} type="button" className="toggle" aria-pressed={form.prefs.priorities.includes(kind)} onClick={() => togglePriority(kind)}>
                      {label}
                    </button>
                  ))}
                </div>
                <span className="field-hint">Sem nenhum marcado, todos os tipos têm o mesmo peso na seleção.</span>
              </div>
              <ChipsInput
                label="Palavras a evitar"
                values={form.prefs.avoid_words}
                onChange={(v) => setPrefs({ avoid_words: v })}
                placeholder="Digite e pressione Enter"
                normalize={(raw) => raw.trim().slice(0, 60) || null}
                hint="Trechos com estas palavras perdem prioridade na seleção. Separe várias com vírgula."
              />
              <Field label="Temas e assuntos preferidos" hint="Texto livre que orienta a seleção. Ex.: clutches, jogadas com a personagem X, reações da equipe.">
                <Textarea value={form.prefs.themes} onChange={(v) => setPrefs({ themes: v })} rows={3} />
              </Field>
            </section>
            <section className="form-section">
              <h3>Edição</h3>
              <div className="grid-2">
                <Field label="Estilo de edição" hint={`${EDIT_STYLE_HINT[form.prefs.edit_style] ?? ""} Vale para os próximos cortes planejados.`.trim()}>
                  <Select value={form.prefs.edit_style} onChange={(v) => setPrefs({ edit_style: v })} options={editStyleOptions} />
                </Field>
                <Field label="Layout padrão">
                  <Select value={form.prefs.layout} onChange={(v) => setPrefs({ layout: v })} options={[{ value: "auto", label: "Automático (escolhido pelo vídeo)" }, ...optionsFrom(meta.layouts)]} />
                </Field>
              </div>
              <RangeField
                label="Intensidade da edição"
                value={form.prefs.intensity}
                onChange={(v) => setPrefs({ intensity: v })}
                min={0}
                max={1}
                step={0.05}
                format={(v) => fmtPercent(v)}
                hint={
                  form.prefs.edit_style === "cortes"
                    ? "No estilo de cortes de live não entram zooms nem efeitos sonoros: a intensidade só muda o quanto as pausas sem fala são encurtadas."
                    : "Mais baixa: menos zooms, efeitos sonoros e cortes de pausa. Mais alta: ritmo mais acelerado."
                }
              />
              <div className="grid-2">
                <RangeField
                  label={`Altura da câmera no layout “${meta.layouts.facecam_split ?? "câmera + jogo"}”`}
                  value={form.prefs.cam_height}
                  onChange={(v) => setPrefs({ cam_height: round(v, 2) })}
                  min={0.28}
                  max={0.5}
                  step={0.01}
                  format={(v) => `${fmtPercent(v)} da tela`}
                  hint="Parte da altura do vídeo ocupada pela câmera do streamer, em cima do jogo. Nos canais de cortes fica entre 29% e 50%, na maioria entre 33% e 45%. Dá para mudar em cada corte."
                />
                <Field label="Quadros por segundo">
                  <Select
                    value={String(form.prefs.fps >= 50 ? 60 : 30)}
                    onChange={(v) => setPrefs({ fps: Number(v) })}
                    options={[
                      { value: "30", label: "30 fps" },
                      { value: "60", label: "60 fps (arquivos maiores)" },
                    ]}
                  />
                </Field>
              </div>
              <Checkbox
                label="Renderizar os cortes automaticamente depois da seleção"
                hint="Desmarcado, os cortes ficam como candidatos e você renderiza só os que quiser."
                checked={form.prefs.auto_render}
                onChange={(v) => setPrefs({ auto_render: v })}
              />
            </section>
            <section className="form-section">
              <h3>Variações e referências</h3>
              <div className="grid-2">
                <Field label="Intervalo entre variações (dias)" hint="Mínimo de dias entre duas versões do mesmo corte na mesma conta.">
                  <NumberInput value={form.prefs.variant_min_days} onChange={(v) => setPrefs({ variant_min_days: Math.round(v) })} min={0} max={90} />
                </Field>
                <Field label="Atualizar referências a cada (dias)" hint="De 1 a 30 dias.">
                  <NumberInput value={form.prefs.reference_refresh_days} onChange={(v) => setPrefs({ reference_refresh_days: Math.round(v) })} min={1} max={30} />
                </Field>
              </div>
            </section>
          </div>
        )}

        {tab === "marca" && (
          <div className="form-sections">
            <section className="form-section">
              <h3>Logotipo</h3>
              {project ? <LogoBox project={project} /> : <p className="form-section-desc">O logotipo é enviado depois que o projeto existe. Crie o projeto e abra Editar.</p>}
              <div className="grid-3">
                <Field label="Posição do logotipo">
                  <Select value={form.brand.logo_position} onChange={(v) => setBrand({ logo_position: v })} options={LOGO_POSITIONS} />
                </Field>
                <Field label="Largura do logotipo (px)" hint="O vídeo final tem 1080 px de largura.">
                  <NumberInput value={form.brand.logo_width} onChange={(v) => setBrand({ logo_width: Math.round(v) })} min={40} max={600} step={10} />
                </Field>
                <RangeField label="Opacidade do logotipo" value={form.brand.logo_opacity} onChange={(v) => setBrand({ logo_opacity: v })} min={0.1} max={1} step={0.01} format={(v) => fmtPercent(v)} />
              </div>
            </section>

            <section className="form-section">
              <h3>Chamada final e gancho</h3>
              <div className="grid-2">
                <Field label="Texto da chamada final" hint="Aparece nos últimos segundos do corte. Em branco, não é usada.">
                  <TextInput value={form.brand.cta_text} onChange={(v) => setBrand({ cta_text: v })} maxLength={60} placeholder="Ex.: Segue para mais" />
                </Field>
                <Field label="Duração da chamada (s)">
                  <NumberInput value={form.brand.cta_duration} onChange={(v) => setBrand({ cta_duration: v })} min={1} max={10} step={0.5} />
                </Field>
                <ColorField label="Cor de destaque (fundo da chamada final)" value={form.brand.accent} onChange={(v) => setBrand({ accent: v })} />
                <ColorField label="Fundo do texto de gancho" value={form.brand.hook_background} onChange={(v) => setBrand({ hook_background: v })} />
              </div>
            </section>

            <section className="form-section">
              <h3>Legendas deste projeto</h3>
              <p className="form-section-desc">Em branco, vale o padrão de cada perfil de edição. O que for preenchido aqui se aplica aos próximos cortes planejados.</p>
              <div className="grid-2">
                <Field label="Fonte da legenda">
                  <Select value={form.brand.cap_font} onChange={(v) => setBrand({ cap_font: v })}>
                    <option value="">Padrão do perfil</option>
                    {meta.fonts.map((font) => (
                      <option key={font} value={font}>
                        {font}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Estilo da legenda">
                  <Select value={form.brand.cap_style} onChange={(v) => setBrand({ cap_style: v })}>
                    <option value="">Padrão do perfil</option>
                    {Object.entries(meta.caption_styles).map(([key, label]) => (
                      <option key={key} value={key}>
                        {label}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Tamanho da legenda">
                  <Select value={form.brand.cap_size} onChange={(v) => setBrand({ cap_size: v })}>
                    <option value="">Padrão do perfil</option>
                    {sizeOptions.map((size) => (
                      <option key={size} value={size}>
                        {size}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label="Legenda em maiúsculas">
                  <Select
                    value={form.brand.cap_uppercase}
                    onChange={(v) => setBrand({ cap_uppercase: v as BrandForm["cap_uppercase"] })}
                    options={[
                      { value: "", label: "Padrão do perfil" },
                      { value: "sim", label: "Sim" },
                      { value: "nao", label: "Não" },
                    ]}
                  />
                </Field>
              </div>
              <div className="grid-3">
                <ColorField label="Cor do texto" value={form.brand.cap_primary} onChange={(v) => setBrand({ cap_primary: v })} allowEmpty />
                <ColorField label="Cor da palavra em destaque" value={form.brand.cap_highlight} onChange={(v) => setBrand({ cap_highlight: v })} allowEmpty />
                <ColorField label="Cor do contorno" value={form.brand.cap_outline} onChange={(v) => setBrand({ cap_outline: v })} allowEmpty />
              </div>
              <p className="form-section-desc">Para voltar ao padrão do perfil em uma cor, apague o código dela.</p>
            </section>
          </div>
        )}
      </div>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------- página
export function ProjectsPage() {
  const meta = useMeta();
  const confirm = useConfirm();
  const busy = useBusy();
  const projects = usePolling(() => api.projects(), []);
  const [editing, setEditing] = useState<Project | "new" | null>(null);
  const [logoVersion, setLogoVersion] = useState(() => Date.now());
  const list = projects.data;

  const closeDialog = () => {
    setEditing(null);
    setLogoVersion(Date.now());
    void projects.reload();
  };
  const remove = async (p: Project) => {
    const videos = p.video_count ?? 0;
    const clips = p.clip_count ?? 0;
    const ok = await confirm({
      title: "Excluir projeto",
      message: (
        <>
          Excluir “{p.name}” apaga também {videos === 1 ? "1 vídeo" : `${fmtNumber(videos)} vídeos`} e {clips === 1 ? "1 corte" : `${fmtNumber(clips)} cortes`} do projeto, com os arquivos renderizados e as publicações agendadas desses cortes. Não
          dá para desfazer.
        </>
      ),
      confirmLabel: "Excluir projeto",
      danger: true,
    });
    if (!ok) return;
    const done = await busy.run(`delete-${p.id}`, () => api.deleteProject(p.id), "Projeto excluído.");
    if (done) void projects.reload();
  };

  const hasProjects = Boolean(list && list.length > 0);
  return (
    <div className="stack-lg">
      <PageHeader
        title="Projetos"
        description="Cada projeto guarda as preferências de corte e a marca de um canal ou jogo."
        help="Um projeto reúne os vídeos de um canal ou jogo, com as preferências de corte e a identidade visual usadas na edição. Tudo o que entra no projeto segue essas preferências; dá para ajustar cada corte depois, no editor."
        actions={
          <Button variant={hasProjects ? "primary" : "default"} icon="plus" onClick={() => setEditing("new")}>
            Novo projeto
          </Button>
        }
      />

      {projects.loading && !list ? (
        <Skeleton variant="cards" count={2} />
      ) : !list ? (
        <LoadError message={projects.error ?? "Projetos indisponíveis."} onRetry={projects.reload} />
      ) : list.length === 0 ? (
        <Empty
          title="Nenhum projeto ainda"
          icon="folder"
          action={
            <Button variant="primary" icon="plus" onClick={() => setEditing("new")}>
              Criar o primeiro projeto
            </Button>
          }
        >
          Crie um projeto para começar a enviar vídeos. Você define o jogo, a duração dos cortes e a marca uma vez, e tudo o que entrar no projeto segue essas preferências.
        </Empty>
      ) : (
        <div className="cards project-cards">
          {list.map((p) => {
            const videos = p.video_count ?? 0;
            const clips = p.clip_count ?? 0;
            return (
              <article key={p.id} className="card project-card">
                <div className="project-head">
                  {p.brand.has_logo && <img className="project-logo" src={media.projectLogo(p.id, logoVersion)} alt="" />}
                  <h2 className="project-name grow clamp-2" title={p.name}>
                    {p.name}
                  </h2>
                  <Badge tone="outline" title={MODE_HINT[p.mode] ?? undefined}>
                    Modo: {MODE_LABEL[p.mode] ?? p.mode}
                  </Badge>
                </div>
                <dl className="kv kv-cols-2 project-kv">
                  {p.brand.streamer?.name && (
                    <>
                      <dt>Streamer</dt>
                      <dd>{p.brand.streamer.name}</dd>
                    </>
                  )}
                  <dt>Jogo</dt>
                  <dd className={p.game ? undefined : "soft"}>{p.game || "identificado em cada vídeo"}</dd>
                  {p.channel_name && (
                    <>
                      <dt>Canal</dt>
                      <dd>{p.channel_name}</dd>
                    </>
                  )}
                  <dt>Idioma</dt>
                  <dd>{languageLabel(p.language)}</dd>
                  <dt>Conteúdo</dt>
                  <dd>
                    {videos === 1 ? "1 vídeo" : `${fmtNumber(videos)} vídeos`}, {clips === 1 ? "1 corte" : `${fmtNumber(clips)} cortes`}
                  </dd>
                  <dt>Layout</dt>
                  <dd>{p.prefs.layout === "auto" ? "Automático" : (meta.layouts[p.prefs.layout] ?? p.prefs.layout)}</dd>
                  <dt className="kv-wide">Cortes</dt>
                  <dd className="kv-wide">
                    de <span className="mono">{fmtNumber(p.prefs.min_duration)}</span> a <span className="mono">{fmtNumber(p.prefs.max_duration)}</span> s, até{" "}
                    <span className="mono">{fmtNumber(p.prefs.clips_per_video)}</span> por vídeo
                  </dd>
                  {p.prefs.edit_style && (
                    <>
                      <dt className="kv-wide">Edição</dt>
                      <dd className="kv-wide">{meta.edit_styles?.[p.prefs.edit_style] ?? EDIT_STYLES_FALLBACK[p.prefs.edit_style] ?? p.prefs.edit_style}</dd>
                    </>
                  )}
                </dl>
                <div className="project-foot">
                  <Button size="sm" icon="edit" onClick={() => setEditing(p)}>
                    Editar
                  </Button>
                  <ButtonLink size="sm" variant="ghost" icon="film" to={`/biblioteca?projeto=${p.id}`}>
                    Ver vídeos
                  </ButtonLink>
                  <span className="grow" />
                  <IconButton
                    icon="trash"
                    label="Excluir projeto"
                    className="icon-btn-danger"
                    disabled={busy.is(`delete-${p.id}`)}
                    aria-busy={busy.is(`delete-${p.id}`) || undefined}
                    onClick={() => void remove(p)}
                  />
                </div>
              </article>
            );
          })}
        </div>
      )}

      {editing && <ProjectDialog project={editing === "new" ? null : editing} onClose={closeDialog} onSaved={closeDialog} />}
    </div>
  );
}
