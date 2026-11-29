// Aba "Legendas": estilo, posição e a lista de palavras (com o tempo real de cada uma).
import type { CaptionOptions } from "../../api";
import { Button, Checkbox, ColorField, Field, Notice, NumberInput, RangeField, Select, Switch } from "../../components/ui";
import { fmtClockPrecise, fmtPercent } from "../../format";
import { optionsFrom, useMeta } from "../../hooks/context";
import { isHorizontal, type TabProps } from "./draft";

interface Props extends TabProps {
  onResync: () => void;
  busyResync: boolean;
}

export function CaptionsTab({ clip, draft, setPlan, onResync, busyResync }: Props) {
  const meta = useMeta();
  const cap: CaptionOptions = draft.plan.captions ?? {};
  const words = draft.plan.words ?? [];
  const set = (changes: CaptionOptions) => setPlan({ captions: { ...cap, ...changes } });
  const enabled = cap.enabled !== false && cap.style !== "none";
  const boxed = cap.style === "clean";

  if (isHorizontal(clip)) {
    return (
      <div className="stack">
        <Notice tone="info" title="Corte horizontal 16:9">
          Estilo, fonte, posição e palavras por tela são ajustes da legenda gravada na imagem dos cortes verticais e não aparecem neste corte horizontal. Nos cortes longos de live a legenda vai
          como arquivo: depois do render, envie ao YouTube o SRT da área Baixar.
        </Notice>
      </div>
    );
  }

  return (
    <div className="stack">
      <Switch label="Mostrar legendas" checked={cap.enabled !== false} onChange={(v) => set({ enabled: v })} hint="As legendas são gravadas na imagem do corte. O arquivo SRT continua disponível para baixar." />

      <div className="grid-3">
        <Field label="Estilo">
          <Select value={cap.style ?? "bold_pop"} onChange={(v) => set({ style: v })} options={optionsFrom(meta.caption_styles)} />
        </Field>
        <Field label="Fonte">
          <Select value={cap.font ?? "Anton"} onChange={(v) => set({ font: v })} options={meta.fonts.map((f) => ({ value: f, label: f }))} />
        </Field>
        <Field label="Tamanho" hint="Em um quadro de 1080 px de largura.">
          <NumberInput value={cap.size ?? 108} onChange={(v) => set({ size: Math.round(v) })} min={40} max={160} step={2} />
        </Field>
        <ColorField label="Cor do texto" value={cap.primary ?? "#FFFFFF"} onChange={(v) => set({ primary: v })} />
        <ColorField label="Cor de destaque" value={cap.highlight ?? "#FFE45E"} onChange={(v) => set({ highlight: v })} />
        <ColorField label="Contorno" value={cap.outline ?? "#000000"} onChange={(v) => set({ outline: v })} />
      </div>

      <RangeField
        label="Posição vertical"
        value={cap.position ?? 0.68}
        min={0.14}
        max={0.77}
        step={0.005}
        onChange={(v) => set({ position: v })}
        format={(v) => `${fmtPercent(v, 1)} a partir do topo`}
        hint="Limitada à área segura: longe do topo e do rodapé, onde ficam os botões das plataformas. Ligue as áreas seguras na prévia para ver a linha."
      />
      <div className="grid-2">
        <Field label="Palavras por tela" hint={cap.style === "single_word" ? "Este estilo mostra sempre uma palavra." : boxed ? "No estilo limpo, o mínimo é 5." : undefined}>
          <NumberInput value={cap.max_words ?? 3} onChange={(v) => set({ max_words: Math.round(v) })} min={1} max={6} step={1} disabled={cap.style === "single_word"} />
        </Field>
        <Checkbox label="Tudo em maiúsculas" checked={cap.uppercase !== false} onChange={(v) => set({ uppercase: v })} disabled={boxed} hint={boxed ? "O estilo limpo mantém a escrita como foi falada." : undefined} />
      </div>

      <hr className="divider" />
      <section className="stack-sm">
        <div className="row-between">
          <h3>
            Palavras <span className="muted num">{words.length}</span>
          </h3>
          <Button size="sm" icon="refresh" busy={busyResync} onClick={onResync}>
            Ressincronizar com a transcrição
          </Button>
        </div>
        {!enabled && <Notice tone="info">As legendas estão desligadas neste corte; as palavras continuam guardadas.</Notice>}
        {words.length === 0 ? (
          <p className="muted">Este trecho não tem fala transcrita. Se a transcrição terminou depois de o corte ser criado, use “Ressincronizar”.</p>
        ) : (
          <>
            <p className="small muted">Corrija o texto de cada palavra ou remova as que não devem aparecer. O tempo de cada palavra vem da transcrição e não muda.</p>
            <ol className="words">
              {words.map((w, i) => (
                <li key={`${w.t0}-${i}`} className="word">
                  <input
                    className="input"
                    value={w.text}
                    size={Math.max(2, w.text.length)}
                    maxLength={80}
                    aria-label={`Palavra em ${fmtClockPrecise(w.t0)}`}
                    title={`${fmtClockPrecise(w.t0)} a ${fmtClockPrecise(w.t1)}`}
                    onChange={(e) => setPlan({ words: words.map((x, j) => (j === i ? { ...x, text: e.target.value } : x)) })}
                  />
                  <button type="button" aria-label={`Remover a palavra ${w.text}`} title="Remover palavra" onClick={() => setPlan({ words: words.filter((_, j) => j !== i) })}>
                    ×
                  </button>
                </li>
              ))}
            </ol>
          </>
        )}
      </section>
    </div>
  );
}
