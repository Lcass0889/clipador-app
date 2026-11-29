// Aba "Áudio e marca": tratamento do som, música licenciada, logotipo, CTA, quadros por segundo e capa.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type BleepMode, type MusicTrack } from "../../api";
import { Checkbox, Field, NumberInput, RangeField, Select, TextInput } from "../../components/ui";
import { round } from "../../format";
import { clipLength, type TabProps } from "./draft";

const dB = (v: number) => `${v > 0 ? "+" : ""}${v.toLocaleString("pt-BR", { maximumFractionDigits: 1 })} dB`;

const BLEEP: Record<string, { mode: BleepMode; until: number }> = {
  off: { mode: "off", until: 0 },
  start: { mode: "beep", until: 7 },
  all: { mode: "beep", until: 0 },
  mute_all: { mode: "mute", until: 0 },
};
const BLEEP_OPTIONS = [
  { value: "off", label: "Não mexer" },
  { value: "start", label: "Bipar nos primeiros 7 segundos" },
  { value: "all", label: "Bipar no corte inteiro" },
  { value: "mute_all", label: "Silenciar no corte inteiro" },
];
const TAG_POSITIONS = [
  { value: "auto", label: "Automática" },
  { value: "top_left", label: "Em cima, à esquerda" },
  { value: "top_right", label: "Em cima, à direita" },
  { value: "bottom_left", label: "Embaixo, à esquerda" },
  { value: "bottom_right", label: "Embaixo, à direita" },
];

export function AudioTab({ draft, setPlan }: TabProps) {
  const [tracks, setTracks] = useState<MusicTrack[] | null>(null);
  const audio = draft.plan.audio ?? {};
  const brand = draft.plan.brand ?? {};
  const length = round(clipLength(draft), 2);
  const setAudio = (changes: typeof audio) => setPlan({ audio: { ...audio, ...changes } });
  const bleep = audio.bleep ?? { mode: "off", until: 0 };
  const bleepChoice = bleep.mode === "off" ? "off" : bleep.mode === "mute" ? "mute_all" : bleep.until > 0 ? "start" : "all";
  const tag = draft.plan.nametag ?? { enabled: false, text: "", position: "auto" };

  useEffect(() => {
    let cancelled = false;
    api.music().then(
      (list) => !cancelled && setTracks(list.filter((t) => t.licensed)),
      () => !cancelled && setTracks([]),
    );
    return () => {
      cancelled = true;
    };
  }, []);

  const musicId = audio.music_id ?? null;
  const missing = musicId != null && tracks != null && !tracks.some((t) => t.id === musicId);

  return (
    <div className="stack-lg">
      <section className="stack-sm">
        <h3>Som do corte</h3>
        <Checkbox label="Normalizar o volume" checked={audio.normalize !== false} onChange={(v) => setAudio({ normalize: v })} hint="Nivela em −14 LUFS, o volume de referência das plataformas." />
        <Checkbox label="Reduzir ruído de fundo" checked={!!audio.denoise} onChange={(v) => setAudio({ denoise: v })} hint="Útil para chiado de microfone. Pode abafar um pouco o som do jogo." />
        <Checkbox
          label="Segurar gritos e explosões"
          checked={audio.tame_peaks !== false}
          onChange={(v) => setAudio({ tame_peaks: v })}
          hint="Comprime os picos antes de nivelar o volume, para um grito não deixar a fala do resto do corte baixa."
          disabled={audio.normalize === false}
        />
        <RangeField label="Ganho" value={audio.gain_db ?? 0} min={-12} max={12} step={0.5} onChange={(v) => setAudio({ gain_db: v })} format={dB} />
        <Field label="Palavrões" hint="A legenda mostra a palavra com asteriscos onde o som sai. O YouTube é mais rígido com palavrão forte nos primeiros segundos do vídeo.">
          <Select value={bleepChoice} onChange={(v) => setAudio({ bleep: BLEEP[v] })} options={BLEEP_OPTIONS} />
        </Field>
      </section>

      <section className="stack-sm">
        <h3>Música de fundo</h3>
        <div className="grid-2">
          <Field
            label="Faixa licenciada"
            hint={
              <>
                Só aparecem músicas que você cadastrou declarando a licença. <Link to="/configuracoes">Gerenciar músicas</Link>
              </>
            }
          >
            <Select value={musicId == null ? "" : String(musicId)} onChange={(v) => setAudio({ music_id: v ? Number(v) : null })} disabled={tracks == null}>
              <option value="">Sem música</option>
              {missing && <option value={String(musicId)}>Faixa removida da biblioteca</option>}
              {(tracks ?? []).map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </Select>
          </Field>
          <RangeField
            label="Volume da música"
            value={audio.music_gain_db ?? -20}
            min={-40}
            max={0}
            step={1}
            onChange={(v) => setAudio({ music_gain_db: v })}
            format={dB}
            disabled={musicId == null}
            hint="A música abaixa sozinha quando há fala."
          />
        </div>
      </section>

      <section className="stack-sm">
        <h3>Marca do projeto</h3>
        <Checkbox label="Mostrar o logotipo" checked={brand.logo !== false} onChange={(v) => setPlan({ brand: { ...brand, logo: v } })} hint="Usa o logotipo e a posição definidos no projeto. Sem logotipo cadastrado, nada aparece." />
        <Checkbox label="Mostrar a chamada final (CTA)" checked={!!brand.cta} onChange={(v) => setPlan({ brand: { ...brand, cta: v } })} hint="Usa o texto de CTA do projeto nos últimos segundos. Sem texto cadastrado, nada aparece." />
        <Checkbox
          label="Mostrar o canal do streamer"
          checked={tag.enabled && Boolean(tag.text.trim())}
          onChange={(v) => setPlan({ nametag: { ...tag, enabled: v } })}
          disabled={!tag.text.trim()}
          hint="Fica na tela do começo ao fim, como pedem as campanhas de cortes."
        />
        <div className="grid-2">
          <Field label="Texto do canal" hint="Vem do projeto (Streamer e live). Ex.: twitch.tv/gaules">
            <TextInput value={tag.text} onChange={(v) => setPlan({ nametag: { ...tag, text: v.slice(0, 40) } })} maxLength={40} />
          </Field>
          <Field label="Posição do canal">
            <Select value={tag.position || "auto"} onChange={(v) => setPlan({ nametag: { ...tag, position: v } })} options={TAG_POSITIONS} disabled={!tag.enabled} />
          </Field>
        </div>
        <p className="small muted">
          Logotipo, texto e cores da marca são editados em <Link to="/projetos">Projetos</Link>.
        </p>
      </section>

      <section className="stack-sm">
        <h3>Arquivo final</h3>
        <div className="grid-2">
          <Field label="Quadros por segundo">
            <Select
              value={String(draft.plan.fps ?? 30)}
              onChange={(v) => setPlan({ fps: Number(v) })}
              options={[
                { value: "30", label: "30 qps" },
                { value: "60", label: "60 qps (arquivo maior)" },
              ]}
            />
          </Field>
          <Field label="Momento da capa (s)" hint="Quadro do corte usado como capa, contado a partir do início do trecho.">
            <NumberInput value={draft.plan.cover_t ?? 1} onChange={(v) => setPlan({ cover_t: round(v, 2) })} min={0} max={Math.max(0, length - 0.2)} step={0.1} />
          </Field>
        </div>
      </section>
    </div>
  );
}
