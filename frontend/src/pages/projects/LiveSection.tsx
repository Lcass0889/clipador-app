// Aba "Streamer e live" do projeto: quem faz a live, origem do material, glossário e posição da câmera no overlay.
import { useEffect, useState } from "react";
import { api, type Prefs, type Rect, type SourceRights, type StreamerPlatform, type TitleStyle, type Video } from "../../api";
import { Button, Checkbox, Field, IconButton, Notice, NumberInput, RadioSet, Select, TextInput } from "../../components/ui";
import { SourceFrame } from "../editor/SourceFrame";

export interface LiveForm {
  st_name: string;
  st_handle: string;
  st_platform: StreamerPlatform;
  st_official: boolean;
  nametag_enabled: boolean;
  nametag_position: string;
}

export const PLATFORM_OPTIONS: { value: StreamerPlatform; label: string }[] = [
  { value: "twitch", label: "Twitch" },
  { value: "kick", label: "Kick" },
  { value: "youtube", label: "YouTube" },
  { value: "tiktok", label: "TikTok" },
  { value: "instagram", label: "Instagram" },
  { value: "outra", label: "Outra" },
];
const NAMETAG_POSITIONS = [
  { value: "auto", label: "Automática (perto da câmera)" },
  { value: "top_left", label: "Em cima, à esquerda" },
  { value: "top_right", label: "Em cima, à direita" },
  { value: "bottom_left", label: "Embaixo, à esquerda" },
  { value: "bottom_right", label: "Embaixo, à direita" },
];
const URLS: Partial<Record<StreamerPlatform, string>> = {
  twitch: "twitch.tv/",
  kick: "kick.com/",
  youtube: "youtube.com/@",
  tiktok: "tiktok.com/@",
  instagram: "instagram.com/",
};
const DEFAULT_CAM: Rect = { x: 0.72, y: 0.62, w: 0.26, h: 0.34 };
const TITLE_STYLES: { value: TitleStyle; label: string }[] = [
  { value: "cortes", label: "CAIXA ALTA com o nome do streamer" },
  { value: "normal", label: "Frase comum" },
];

export function handleText(form: LiveForm): string {
  const handle = form.st_handle.replace(/^@/, "").trim();
  if (!handle) return "";
  const base = URLS[form.st_platform];
  return base ? `${base}${handle}` : `@${handle}`;
}

interface Props {
  projectId: number | null;
  form: LiveForm;
  prefs: Prefs;
  onForm: (changes: Partial<LiveForm>) => void;
  onPrefs: (changes: Partial<Prefs>) => void;
}

export function LiveSection({ projectId, form, prefs, onForm, onPrefs }: Props) {
  const tag = handleText(form);
  const who = (form.st_name.trim() || "Gaules").toUpperCase();
  return (
    <div className="form-sections">
      <section className="form-section">
        <h3>Streamer</h3>
        <p className="form-section-desc">
          Quem faz a live. Nos cortes, o nome do streamer abre o título e é a primeira hashtag, e os créditos com o link do canal entram em toda descrição.
        </p>
        <div className="grid-2">
          <Field label="Nome do streamer">
            <TextInput value={form.st_name} onChange={(v) => onForm({ st_name: v })} maxLength={60} placeholder="Ex.: Gaules" />
          </Field>
          <Field label="Plataforma da live">
            <Select value={form.st_platform} onChange={(v) => onForm({ st_platform: v as StreamerPlatform })} options={PLATFORM_OPTIONS} />
          </Field>
          <Field label="Usuário no canal" hint={tag ? `Aparece como ${tag}` : "Sem o @. Ex.: gaules"}>
            <TextInput value={form.st_handle} onChange={(v) => onForm({ st_handle: v.replace(/[^A-Za-z0-9_.@-]/g, "") })} maxLength={41} />
          </Field>
          <div className="field">
            <Checkbox
              label="Este é o canal oficial de cortes do streamer"
              hint="Desmarcado, os créditos avisam que o canal de cortes não é oficial. Nunca marque sem ser."
              checked={form.st_official}
              onChange={(v) => onForm({ st_official: v })}
            />
          </div>
        </div>
        <div className="grid-2">
          <Checkbox
            label="Mostrar o canal do streamer no vídeo"
            hint={tag ? `“${tag}” fica na tela o corte inteiro, como pedem as campanhas de cortes.` : "Preencha o usuário no canal para usar."}
            checked={form.nametag_enabled && Boolean(tag)}
            disabled={!tag}
            onChange={(v) => onForm({ nametag_enabled: v })}
          />
          <Field label="Posição do canal na tela">
            <Select value={form.nametag_position} onChange={(v) => onForm({ nametag_position: v })} options={NAMETAG_POSITIONS} disabled={!form.nametag_enabled || !tag} />
          </Field>
          <Field
            label="Estilo do título"
            hint={
              prefs.title_style === "normal"
                ? "Ex.: “Virou o round no último segundo”. Vale para os próximos títulos gerados."
                : `Ex.: “${who} VIRA O ROUND NO ÚLTIMO SEGUNDO”, como nos canais de cortes. Vale para os próximos títulos gerados.`
            }
          >
            <Select value={prefs.title_style ?? "cortes"} onChange={(v) => onPrefs({ title_style: v as TitleStyle })} options={TITLE_STYLES} />
          </Field>
        </div>
      </section>
      <section className="form-section">
        <RadioSet<SourceRights>
          legend="De quem são as lives"
          name="source-rights"
          value={prefs.source_rights}
          onChange={(v) => onPrefs({ source_rights: v })}
          options={[
            { value: "own", label: "São minhas", hint: "Você corta as suas próprias lives." },
            { value: "authorized", label: "Tenho autorização do streamer", hint: "Guarde a autorização por escrito: ela pode ser revogada." },
            { value: "third_party", label: "Não tenho autorização", hint: "Os créditos não substituem a autorização." },
          ]}
        />
        {prefs.source_rights !== "own" && (
          <Notice tone={prefs.source_rights === "third_party" ? "warn" : "info"}>
            Pela lei de direitos autorais (Lei 9.610/98), cortar a live de outra pessoa exige autorização prévia e expressa. Mesmo com autorização, o YouTube pode tirar a monetização de canais de
            cortes que só reaproveitam material sem comentário ou edição própria, e o Instagram e o TikTok mostram menos conteúdo que consideram não original. Legenda, zoom e moldura não contam
            como conteúdo original.
          </Notice>
        )}
      </section>
      <section className="form-section">
        <h3>Lives longas</h3>
        <div className="grid-2">
          <Field label="Cortes por hora de live" hint="Em vídeos com mais de 30 minutos a quantidade acompanha a duração (nunca menos que os cortes por vídeo, no máximo 60). 0 desliga.">
            <NumberInput value={prefs.clips_per_hour} onChange={(v) => onPrefs({ clips_per_hour: Math.round(v) })} min={0} max={20} />
          </Field>
          <Field label="Palavrões nos cortes" hint="Vale para os próximos cortes planejados; dá para mudar em cada corte. O YouTube é mais rígido com palavrão forte nos primeiros segundos.">
            <Select
              value={prefs.bleep ?? "off"}
              onChange={(v) => onPrefs({ bleep: v as Prefs["bleep"] })}
              options={[
                { value: "off", label: "Não mexer" },
                { value: "start", label: "Bipar nos primeiros 7 segundos" },
                { value: "all", label: "Bipar no corte inteiro" },
                { value: "mute_all", label: "Silenciar no corte inteiro" },
              ]}
            />
          </Field>
        </div>
      </section>
      <section className="form-section">
        <h3>Chat e publicação</h3>
        <div className="grid-2">
          <Field label="Atraso do chat (s)" hint="Quanto o chat demora para reagir a um lance: atraso da transmissão mais o tempo de digitar. Em VODs da Twitch costuma ficar entre 15 e 35 s. Vale nas próximas seleções.">
            <NumberInput value={prefs.chat_lag_s} onChange={(v) => onPrefs({ chat_lag_s: Math.round(v) })} min={3} max={40} />
          </Field>
          <Field
            label="Esperar antes de publicar (h)"
            hint="Nenhum corte vai ao ar antes desse tempo, contado de quando a live entrou no Clipador. Ex.: o Gaules só libera cortes 24 h depois da live. 0 não espera; no máximo 168 h (7 dias)."
          >
            <NumberInput value={prefs.publish_delay_hours} onChange={(v) => onPrefs({ publish_delay_hours: Math.round(v) })} min={0} max={168} />
          </Field>
        </div>
      </section>
      <GlossaryEditor value={prefs.glossary ?? []} onChange={(glossary) => onPrefs({ glossary })} />
      <CamRectPicker projectId={projectId} value={prefs.cam_rect ?? null} onChange={(cam_rect) => onPrefs({ cam_rect })} />
    </div>
  );
}

// ---------------------------------------------------------------------------- glossário
function GlossaryEditor({ value, onChange }: { value: [string, string][]; onChange: (v: [string, string][]) => void }) {
  const setRow = (i: number, j: 0 | 1, text: string) => onChange(value.map((row, k) => (k === i ? ((j === 0 ? [text, row[1]] : [row[0], text]) as [string, string]) : row)));
  return (
    <section className="form-section">
      <h3>Glossário das legendas</h3>
      <p className="form-section-desc">
        Nomes, apelidos, jogos e gírias que a transcrição erra sempre do mesmo jeito. A troca vale nas legendas, nos títulos e na seleção, nos próximos cortes planejados.
      </p>
      {value.length > 0 && (
        <div className="glossary">
          {value.map(([from, to], i) => (
            <div className="glossary-row" key={i}>
              <TextInput value={from} onChange={(v) => setRow(i, 0, v)} maxLength={80} placeholder="Como sai na transcrição" aria-label={`Como sai na transcrição, linha ${i + 1}`} />
              <span aria-hidden="true">→</span>
              <TextInput value={to} onChange={(v) => setRow(i, 1, v)} maxLength={80} placeholder="Como deve aparecer" aria-label={`Como deve aparecer, linha ${i + 1}`} />
              <IconButton icon="trash" label={`Remover linha ${i + 1}`} onClick={() => onChange(value.filter((_, k) => k !== i))} />
            </div>
          ))}
        </div>
      )}
      <div>
        <Button size="sm" icon="plus" onClick={() => onChange([...value, ["", ""]])} disabled={value.length >= 300}>
          Adicionar troca
        </Button>
      </div>
      <p className="form-section-desc">Linhas vazias são ignoradas ao salvar.</p>
    </section>
  );
}

// ---------------------------------------------------------------------------- câmera do overlay
function CamRectPicker({ projectId, value, onChange }: { projectId: number | null; value: Rect | null; onChange: (v: Rect | null) => void }) {
  const [video, setVideo] = useState<Video | null | undefined>(undefined);
  useEffect(() => {
    if (projectId == null) return setVideo(null);
    let alive = true;
    api
      .videos(projectId)
      .then((list) => alive && setVideo(list.find((v) => v.has_file && v.width > 0) ?? null))
      .catch(() => alive && setVideo(null));
    return () => {
      alive = false;
    };
  }, [projectId]);

  return (
    <section className="form-section">
      <h3>Câmera do streamer</h3>
      <p className="form-section-desc">
        O overlay da live costuma ser o mesmo em todas as lives. Marque a câmera uma vez e ela vale para todos os vídeos do projeto, sem depender da detecção automática. Vídeos com a câmera
        marcada à mão continuam com a deles.
      </p>
      {video === undefined ? (
        <p className="small soft">Carregando um quadro de live do projeto…</p>
      ) : !video ? (
        <p className="small soft">{projectId == null ? "Crie o projeto e envie uma live para marcar a câmera sobre um quadro dela." : "Envie uma live para este projeto para marcar a câmera sobre um quadro dela."}</p>
      ) : (
        <div className="cam-picker">
          <SourceFrame videoId={video.id} hasFile={video.has_file} aspect={video.width / Math.max(1, video.height)} time={Math.min(60, video.duration * 0.3)} facecam={value} onFacecamChange={(r) => onChange({ x: r.x, y: r.y, w: r.w, h: r.h })} />
          <p className="form-section-desc">Arraste o retângulo até a câmera e use o canto de baixo para ajustar o tamanho. Quadro de “{video.title}”.</p>
        </div>
      )}
      <div className="row">
        {!value ? (
          <Button size="sm" icon="plus" onClick={() => onChange(DEFAULT_CAM)} disabled={!video}>
            Marcar a câmera
          </Button>
        ) : (
          <Button size="sm" variant="danger" icon="trash" onClick={() => onChange(null)}>
            Usar a detecção automática
          </Button>
        )}
      </div>
    </section>
  );
}
