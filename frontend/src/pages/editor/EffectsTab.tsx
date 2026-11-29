// Aba "Textos e efeitos": gancho, foco na reação, textos de contexto, zooms, efeitos sonoros, transições e pausas.
import type { ReactNode } from "react";
import type { CamFocus, Hook, Sfx, TextItem, Zoom } from "../../api";
import { Button, Checkbox, CountedField, Field, IconButton, Notice, NumberInput, RangeField, Select, Switch } from "../../components/ui";
import { fmtClock, fmtPercent, round, plural } from "../../format";
import { optionsFrom, useMeta } from "../../hooks/context";
import { clipLength, isHorizontal, SPLIT_CAM_H, type TabProps } from "./draft";

const INTRO = [
  { value: "none", label: "Nenhuma" },
  { value: "flash", label: "Flash branco" },
  { value: "zoom_in", label: "Zoom de entrada" },
];
const OUTRO = [
  { value: "none", label: "Nenhuma" },
  { value: "fade", label: "Escurecer no final" },
];
const EASE = [
  { value: "punch", label: "Soco rápido" },
  { value: "smooth", label: "Aproximação suave" },
];
// backends sem meta.hook_styles continuam com os três estilos conhecidos
const HOOK_STYLES_FALLBACK: Record<string, string> = { outline: "Contorno (sem caixa)", card: "Caixa branca", box: "Caixa escura" };
const HOOK_STYLE_HINT: Record<string, string> = {
  outline: "Branco com contorno preto, sem caixa: o mais comum nos canais de cortes.",
  card: "Texto preto em caixa branca, como nos vídeos do TikTok.",
  box: "Texto claro em caixa escura, com o fundo do gancho definido na marca do projeto.",
};
const FOCUS_MIN = 0.6;
const FOCUS_MAX = 4;
const FOCUS_LIMIT = 6;

function Group({
  title,
  count,
  onAdd,
  addLabel,
  empty,
  children,
  addDisabled,
  intro,
}: {
  title: string;
  count: number;
  onAdd: () => void;
  addLabel: string;
  empty: string;
  children: ReactNode;
  /** Motivo para não deixar adicionar (desabilita o botão). */
  addDisabled?: string;
  intro?: ReactNode;
}) {
  return (
    <section className="stack-sm">
      <div className="row-between">
        <h3>
          {title} <span className="muted num">{count > 0 ? count : ""}</span>
        </h3>
        <Button size="sm" icon="plus" onClick={onAdd} disabled={addDisabled != null} title={addDisabled}>
          {addLabel}
        </Button>
      </div>
      {intro}
      {count === 0 ? <p className="muted">{empty}</p> : <ul className="fx-list">{children}</ul>}
    </section>
  );
}

export function EffectsTab({ clip, draft, setPlan }: TabProps) {
  const meta = useMeta();
  const plan = draft.plan;
  const horizontal = isHorizontal(clip);
  const splitLayout = (plan.layout ?? "fill") === "facecam_split" && !horizontal;
  const cortes = plan.edit_style === "cortes";
  const camH = plan.split?.cam_h ?? SPLIT_CAM_H;
  const hookStyles = meta.hook_styles && Object.keys(meta.hook_styles).length ? meta.hook_styles : HOOK_STYLES_FALLBACK;
  const focus = plan.cam_focus ?? [];
  const length = round(clipLength(draft), 2);
  const hook = plan.hook ?? null;
  const texts = plan.texts ?? [];
  const zooms = plan.zooms ?? [];
  const sfx = plan.sfx ?? [];
  const transitions = plan.transitions ?? {};
  const silence = plan.silence ?? {};
  const sfxNames = optionsFrom(meta.sfx);
  const teaser = plan.teaser ?? null;
  // sugestão: o zoom mais forte costuma estar no pico; sem zoom, o meio do corte
  const peak = zooms.length ? zooms[0].t : length / 2;
  const suggestedTeaser = { start: round(Math.max(1, Math.min(peak - 0.5, length - 3)), 2), end: round(Math.min(length - 0.2, Math.max(1, Math.min(peak - 0.5, length - 3)) + 2.6), 2) };
  const teaserValid = !teaser?.enabled || (teaser.start >= 1 && teaser.end <= length && teaser.end - teaser.start >= 0.8 && teaser.end - teaser.start <= 4);

  // gancho novo segue o estilo do corte: nos cortes de live, contorno sem caixa na emenda entre câmera e jogo
  const newHook: Hook = {
    text: "",
    start: 0,
    end: cortes ? round(Math.min(4, length), 2) : 2.6,
    position: cortes && splitLayout ? round(camH / 1920, 3) : 0.15,
    uppercase: true,
    background: "#111111",
    color: "#FFFFFF",
    style: cortes ? "outline" : "box",
  };
  const setHook = (changes: Partial<Hook>) => setPlan({ hook: { ...(hook ?? newHook), ...changes } });
  // sem estilo gravado o servidor desenha a caixa escura
  const hookStyle = hook?.style && hookStyles[hook.style] ? hook.style : "box";
  const focusProblem = (f: CamFocus) => {
    const len = f.end - f.start;
    if (f.start < 0 || f.end > length + 0.01) return "Fica fora do trecho do corte.";
    if (len < FOCUS_MIN - 0.001 || len > FOCUS_MAX + 0.001) return "Cada foco precisa ter de 0,6 a 4 s.";
    return null;
  };
  const addFocus = () => {
    const last = focus.length ? Math.max(...focus.map((f) => f.end)) : null;
    // o primeiro vai para perto do pico (onde fica a capa); os seguintes, logo depois do último
    const at = last != null ? last + 1 : Math.max(0, (plan.cover_t ?? length / 2) - 0.3);
    const start = round(Math.max(0, Math.min(at, length - 2)), 2);
    setPlan({ cam_focus: [...focus, { start, end: round(Math.min(length, start + 2), 2) }] });
  };
  const replace = <T,>(list: T[], index: number, changes: Partial<T>) => list.map((item, i) => (i === index ? { ...item, ...changes } : item));
  const without = <T,>(list: T[], index: number) => list.filter((_, i) => i !== index);
  const timeField = (label: string, value: number, onChange: (v: number) => void, max = length) => (
    <Field label={label}>
      <NumberInput value={value} onChange={(v) => onChange(round(v, 2))} min={0} max={max} step={0.1} />
    </Field>
  );

  return (
    <div className="stack-lg">
      <p className="small muted">Os tempos são em segundos a partir do início do corte (duração do trecho: {length.toLocaleString("pt-BR")} s).</p>
      {horizontal && (
        <Notice tone="info" title="Corte horizontal 16:9">
          Abertura, foco na reação, zooms, efeitos sonoros, transições e pausas são dos cortes verticais e não aparecem aqui. Os cortes longos de live saem sem texto na tela: gancho e
          textos de contexto só entram se você ligar.{" "}
          {(silence.removed_s ?? 0) > 0
            ? `O tempo morto foi calculado na criação do corte: ${fmtClock(silence.removed_s)} em ${plural(silence.cuts ?? 0, "trecho sai", "trechos saem")} no render.`
            : "Nenhum tempo morto foi removido deste corte."}
        </Notice>
      )}

      <section className="stack-sm">
        <Switch label="Texto de gancho" checked={hook != null} onChange={(on) => (on ? setHook({}) : setPlan({ hook: null }))} hint="Frase curta no alto da tela nos primeiros segundos." />
        {hook && (
          <div className="stack-sm">
            <CountedField label="Texto do gancho" value={hook.text} max={60} onChange={(v) => setHook({ text: v })} hint="Descreva o que acontece de verdade no trecho. Sem promessa que o corte não cumpre." />
            <div className="grid-3">
              {timeField("Aparece em (s)", hook.start, (v) => setHook({ start: v }))}
              {hook.persistent ? <p className="small muted fx-note">Fica até o fim do corte.</p> : timeField("Some em (s)", hook.end, (v) => setHook({ end: v }))}
              <RangeField
                label="Altura"
                value={hook.position ?? 0.15}
                min={0.13}
                max={0.5}
                step={0.01}
                onChange={(v) => setHook({ position: v })}
                format={(v) => fmtPercent(v)}
                hint={splitLayout ? `A emenda entre a câmera e o jogo fica em ${fmtPercent(camH / 1920)}.` : undefined}
              />
            </div>
            <Field label="Estilo do gancho" hint={HOOK_STYLE_HINT[hookStyle]}>
              <Select value={hookStyle} onChange={(v) => setHook({ style: v })} options={optionsFrom(hookStyles)} />
            </Field>
            <Checkbox
              label="Manter como título o corte inteiro"
              checked={!!hook.persistent}
              onChange={(v) => setHook({ persistent: v })}
              hint="Barra de título fixa, como nos canais de cortes. Desmarcado, o texto some no tempo acima."
            />
          </div>
        )}
      </section>

      {!horizontal && (
        <>
          <section className="stack-sm">
            <Switch
              label="Abrir com o melhor momento"
              checked={!!teaser?.enabled}
              onChange={(on) =>
                setPlan({
                  teaser: on ? { enabled: true, start: teaser?.start ?? suggestedTeaser.start, end: teaser?.end ?? suggestedTeaser.end, sfx: teaser?.sfx ?? "whoosh" } : teaser ? { ...teaser, enabled: false } : null,
                })
              }
              hint="O corte começa mostrando 1 a 4 segundos do pico e depois volta para o início, como nos cortes de live. Mostre a reação, não o final inteiro."
            />
            {teaser?.enabled && (
              <div className="grid-3">
                {timeField("Começa em (s)", teaser.start, (v) => setPlan({ teaser: { ...teaser, start: v } }))}
                {timeField("Termina em (s)", teaser.end, (v) => setPlan({ teaser: { ...teaser, end: v } }))}
                <p className={`small fx-note ${teaserValid ? "muted" : "text-danger"}`} role={teaserValid ? undefined : "alert"}>
                  {teaserValid
                    ? `Abertura de ${round(teaser.end - teaser.start, 2).toLocaleString("pt-BR")} s; o corte fica com esse tempo a mais.`
                    : "A abertura precisa ter de 0,8 a 4 s e começar a partir de 1 s do corte."}
                </p>
              </div>
            )}
          </section>

          <Group
            title="Foco na reação"
            count={focus.length}
            addLabel="Adicionar foco"
            addDisabled={focus.length >= FOCUS_LIMIT ? `No máximo ${FOCUS_LIMIT} por corte.` : undefined}
            empty="Nenhum foco. Use no momento da reação, logo depois do lance."
            onAdd={addFocus}
            intro={
              <>
                <p className="small muted">A câmera do streamer ocupa a tela inteira por alguns segundos, para mostrar a reação ao lance. Cada foco tem de 0,6 a 4 s, até {FOCUS_LIMIT} por corte.</p>
                {!splitLayout && (
                  <Notice tone="info">
                    O foco na reação só aparece no layout “{meta.layouts.facecam_split ?? "Facecam em cima + gameplay"}”. Com o layout atual ele fica guardado, mas não entra no vídeo. O layout muda
                    na aba Enquadramento.
                  </Notice>
                )}
              </>
            }
          >
            {focus.map((f: CamFocus, i) => {
              const problem = focusProblem(f);
              return (
                <li key={i} className="fx-row">
                  {timeField("De (s)", f.start, (v) => setPlan({ cam_focus: replace(focus, i, { start: v }) }))}
                  {timeField("Até (s)", f.end, (v) => setPlan({ cam_focus: replace(focus, i, { end: v }) }))}
                  <p className={`small fx-note ${problem ? "text-danger" : "muted"}`} role={problem ? "alert" : undefined}>
                    {problem ?? `${round(f.end - f.start, 2).toLocaleString("pt-BR")} s com a câmera em tela cheia.`}
                  </p>
                  <IconButton icon="trash" label="Remover foco na reação" onClick={() => setPlan({ cam_focus: without(focus, i) })} />
                </li>
              );
            })}
          </Group>
        </>
      )}

      <Group
        title="Textos de contexto"
        count={texts.length}
        addLabel="Adicionar texto"
        empty="Nenhum texto extra. Use para explicar a situação em uma linha."
        onAdd={() => setPlan({ texts: [...texts, { text: "", start: 0, end: Math.min(3, length), position: 0.24 }] })}
      >
        {texts.map((t: TextItem, i) => (
          <li key={i} className="fx-row">
            <Field label="Texto" className="fx-wide">
              <input className="input" value={t.text} maxLength={52} onChange={(e) => setPlan({ texts: replace(texts, i, { text: e.target.value }) })} />
            </Field>
            {timeField("De (s)", t.start, (v) => setPlan({ texts: replace(texts, i, { start: v }) }))}
            {timeField("Até (s)", t.end, (v) => setPlan({ texts: replace(texts, i, { end: v }) }))}
            <IconButton icon="trash" label="Remover texto" onClick={() => setPlan({ texts: without(texts, i) })} />
          </li>
        ))}
      </Group>

      {!horizontal && (
        <>
          <Group
            title="Zooms"
            count={zooms.length}
            addLabel="Adicionar zoom"
            empty="Nenhum zoom. Eles destacam o momento do pico."
            onAdd={() => setPlan({ zooms: [...zooms, { t: 0, duration: 1.3, scale: 1.2, ease: "punch" }] })}
          >
            {zooms.map((z: Zoom, i) => (
              <li key={i} className="fx-row">
                {timeField("Em (s)", z.t, (v) => setPlan({ zooms: replace(zooms, i, { t: v }) }))}
                <Field label="Duração (s)">
                  <NumberInput value={z.duration} onChange={(v) => setPlan({ zooms: replace(zooms, i, { duration: round(v, 2) }) })} min={0.3} max={10} step={0.1} />
                </Field>
                <Field label="Escala">
                  <NumberInput value={z.scale} onChange={(v) => setPlan({ zooms: replace(zooms, i, { scale: round(v, 3) }) })} min={1} max={1.6} step={0.02} />
                </Field>
                <Field label="Movimento">
                  <Select value={z.ease} onChange={(v) => setPlan({ zooms: replace(zooms, i, { ease: v as Zoom["ease"] }) })} options={EASE} />
                </Field>
                <IconButton icon="trash" label="Remover zoom" onClick={() => setPlan({ zooms: without(zooms, i) })} />
              </li>
            ))}
          </Group>

          <Group
            title="Efeitos sonoros"
            count={sfx.length}
            addLabel="Adicionar efeito"
            empty="Nenhum efeito sonoro."
            onAdd={() => setPlan({ sfx: [...sfx, { t: 0, name: sfxNames[0]?.value ?? "pop", gain_db: -10 }] })}
          >
            {sfx.map((s: Sfx, i) => (
              <li key={i} className="fx-row">
                {timeField("Em (s)", s.t, (v) => setPlan({ sfx: replace(sfx, i, { t: v }) }))}
                <Field label="Som">
                  <Select value={s.name} onChange={(v) => setPlan({ sfx: replace(sfx, i, { name: v }) })} options={sfxNames} />
                </Field>
                <Field label="Volume (dB)">
                  <NumberInput value={s.gain_db} onChange={(v) => setPlan({ sfx: replace(sfx, i, { gain_db: round(v, 1) }) })} min={-30} max={0} step={1} />
                </Field>
                <IconButton icon="trash" label="Remover efeito sonoro" onClick={() => setPlan({ sfx: without(sfx, i) })} />
              </li>
            ))}
          </Group>

          <section className="stack-sm">
            <h3>Transições</h3>
            <div className="grid-2">
              <Field label="Entrada">
                <Select value={transitions.intro ?? "none"} onChange={(v) => setPlan({ transitions: { ...transitions, intro: v } })} options={INTRO} />
              </Field>
              <Field label="Saída">
                <Select value={transitions.outro ?? "none"} onChange={(v) => setPlan({ transitions: { ...transitions, outro: v } })} options={OUTRO} />
              </Field>
            </div>
          </section>

          <section className="stack-sm">
            <Switch
              label="Encurtar pausas sem fala"
              checked={!!silence.enabled}
              onChange={(v) => setPlan({ silence: { ...silence, enabled: v } })}
              hint="Só corta trechos sem fala, com áudio baixo e sem ação na imagem. A lista de trechos mantidos é recalculada pelo servidor ao salvar."
            />
            {silence.enabled && (
              <div className="grid-2">
                <Field label="Pausa máxima mantida (s)" hint="Pausas maiores que isso são encurtadas até esse tamanho.">
                  <NumberInput value={silence.max_pause ?? 0.7} onChange={(v) => setPlan({ silence: { ...silence, max_pause: round(v, 2) } })} min={0.2} max={3} step={0.05} />
                </Field>
                <p className="small muted fx-note">{(silence.keep?.length ?? 0) > 1 ? `Hoje o corte é montado com ${silence.keep!.length} trechos mantidos.` : "Nenhuma pausa removida no momento."}</p>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
