// Aba "Corte": início e fim sobre a curva de intensidade, com o vídeo original para conferir os pontos.
import { useEffect, useRef, useState } from "react";
import { media, type Signals } from "../../api";
import { Timeline } from "../../components/Timeline";
import { Button, Checkbox, Field, Kbd, Notice, NumberInput, Select, TextInput } from "../../components/ui";
import { clamp, fmtClock, fmtClockPrecise, round } from "../../format";
import { optionsFrom, useMeta } from "../../hooks/context";
import { clipLength, isHorizontal, rangeChanged, rangeProblem, type TabProps } from "./draft";

interface Props extends TabProps {
  signals: Signals | null;
  keepWords: boolean;
  onKeepWords: (keep: boolean) => void;
}

function windowAround(start: number, end: number, total: number) {
  const pad = Math.max(10, (end - start) * 0.6);
  return { from: Math.max(0, start - pad), to: Math.min(total, end + pad) };
}

export function CutTab({ clip, draft, base, setDraft, signals, keepWords, onKeepWords }: Props) {
  const meta = useMeta();
  const total = clip.video?.duration || signals?.duration || draft.end;
  const player = useRef<HTMLVideoElement>(null);
  const stopAt = useRef<number | null>(null);
  const [cursor, setCursor] = useState<number | null>(null);
  // video.has_file diz se o original existe; o erro do player só indica um formato que o painel não reproduz
  const hasFile = clip.video != null && clip.video.has_file !== false;
  const [unplayable, setUnplayable] = useState(false);
  const [view, setView] = useState(() => windowAround(draft.start, draft.end, total));
  const length = clipLength(draft);
  // corte longo: o trecho fica como foi criado (o tempo morto removido foi calculado para ele)
  const horizontal = isHorizontal(clip);
  const removed = horizontal ? (draft.plan.silence?.removed_s ?? 0) : 0;
  const problem = rangeProblem(draft, clip.video?.duration, horizontal);
  const changed = rangeChanged(draft, base);

  const setRange = (start: number, end: number) => setDraft({ start: round(start, 2), end: round(end, 2) });
  const seek = (t: number) => {
    stopAt.current = null;
    if (player.current) player.current.currentTime = clamp(t, 0, total);
    setCursor(t);
  };
  const playRange = () => {
    const el = player.current;
    if (!el) return;
    el.currentTime = draft.start;
    stopAt.current = draft.end;
    void el.play();
  };
  const zoom = (factor: number) => {
    const center = (draft.start + draft.end) / 2;
    const half = clamp(((view.to - view.from) / 2) * factor, 5, total);
    setView({ from: Math.max(0, center - half), to: Math.min(total, center + half) });
  };
  const now = () => round(player.current?.currentTime ?? draft.start, 1);

  // Ctrl + roda do mouse sobre a curva aproxima ou afasta, como os botões de zoom.
  const timelineRef = useRef<HTMLDivElement>(null);
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  useEffect(() => {
    const el = timelineRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey || e.deltaY === 0) return;
      e.preventDefault();
      zoomRef.current(e.deltaY < 0 ? 0.8 : 1.25);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  return (
    <div className="stack">
      <div className="grid-2">
        <Field label="Título de trabalho" hint="Nome interno do corte. Os textos de cada plataforma ficam na aba própria.">
          <TextInput value={draft.title} onChange={(v) => setDraft({ title: v })} maxLength={300} />
        </Field>
        <Field label="Tipo de momento">
          <Select value={draft.kind} onChange={(v) => setDraft({ kind: v })} options={optionsFrom(meta.kinds)} />
        </Field>
      </div>

      {horizontal && (
        <Notice tone="info">O trecho de um corte longo fica como foi criado, com o tempo morto calculado para ele. Para usar outro trecho, crie um novo corte longo na página do vídeo.</Notice>
      )}

      <div className="grid-3 cut-range">
        <Field label="Início" hint="em segundos">
          <span className="input-affix">
            <NumberInput value={draft.start} onChange={(v) => setDraft({ start: round(v, 2) })} min={0} max={total} step={0.1} disabled={horizontal} aria-label="Início, em segundos" />
            <span className="input-suffix mono">{fmtClockPrecise(draft.start)}</span>
          </span>
        </Field>
        <Field label="Fim" hint="em segundos">
          <span className="input-affix">
            <NumberInput value={draft.end} onChange={(v) => setDraft({ end: round(v, 2) })} min={0} max={total} step={0.1} disabled={horizontal} aria-label="Fim, em segundos" />
            <span className="input-suffix mono">{fmtClockPrecise(draft.end)}</span>
          </span>
        </Field>
        <Field
          label="Duração do trecho"
          hint={
            !horizontal
              ? "Entre 3 s e 3 min, antes de encurtar pausas."
              : removed > 0
                ? `${fmtClock(length)} do original; ${fmtClock(removed)} de tempo morto saem no render.`
                : `${fmtClock(length)} do original, sem tempo morto removido.`
          }
        >
          <output className="cut-length mono" aria-label="Duração do trecho">
            {round(length, 1).toLocaleString("pt-BR")}
            <span className="cut-length-unit"> s</span>
          </output>
        </Field>
      </div>
      {problem && <Notice tone="danger">{problem}</Notice>}

      <div className="stack-sm">
        <div className="cut-tl-head">
          <span className="field-label">Trecho no vídeo original</span>
          <div className="btn-group" role="group" aria-label="Zoom da linha do tempo">
            <Button size="sm" icon="zoom-out" aria-label="Afastar" title="Afastar (Ctrl + roda do mouse)" onClick={() => zoom(2)} />
            <Button size="sm" icon="zoom-in" aria-label="Aproximar" title="Aproximar (Ctrl + roda do mouse)" onClick={() => zoom(0.5)} />
            <Button size="sm" onClick={() => setView(windowAround(draft.start, draft.end, total))}>
              Centralizar no corte
            </Button>
            <Button size="sm" onClick={() => setView({ from: 0, to: total })}>
              Vídeo inteiro
            </Button>
          </div>
        </div>
        <div ref={timelineRef}>
          <Timeline
            label="Curva de intensidade com o trecho do corte"
            duration={total}
            curve={signals?.curve ?? []}
            peaks={signals?.peaks ?? []}
            view={view}
            selection={{ start: draft.start, end: draft.end }}
            onSelectionChange={horizontal ? undefined : setRange}
            cursor={cursor}
            onSeek={seek}
            height={104}
          />
        </div>
        <p className="small muted">
          {horizontal ? "" : "Arraste as alças amarelas (ou use as setas do teclado; com Shift anda 1 s). "}Os traços no topo são picos de intensidade detectados. Clique na curva para levar o vídeo abaixo até
          aquele ponto.
        </p>
      </div>

      {!hasFile ? (
        <Notice tone="warn">O arquivo original não está mais disponível neste computador, então não dá para assistir ao trecho para conferir os pontos de corte.</Notice>
      ) : unplayable ? (
        <Notice tone="info">O painel não consegue reproduzir este formato de vídeo. O corte funciona normalmente: ajuste o início e o fim pelos números e pela curva acima.</Notice>
      ) : (
        <div className="stack-sm">
          {/* os botões ficam junto da linha do tempo em que atuam, acima do vídeo */}
          <div className="cut-toolbar" role="toolbar" aria-label="Controles do trecho">
            <div className="row cut-tools">
              <Button size="sm" icon="play" onClick={playRange}>
                Tocar o trecho
              </Button>
              <Button size="sm" variant="ghost" onClick={() => seek(draft.start)}>
                Ir para o início
              </Button>
              <Button size="sm" variant="ghost" onClick={() => seek(Math.max(draft.start, draft.end - 2))}>
                Ver o final
              </Button>
            </div>
            {!horizontal && (
              <>
                <span className="editor-bar-sep" aria-hidden="true" />
                <div className="row cut-tools">
                  <Button size="sm" className="btn-mark" data-shortcut="mark-in" title="Marcar início aqui (I)" onClick={() => setRange(Math.min(now(), draft.end - 3), draft.end)}>
                    Marcar início aqui <Kbd>I</Kbd>
                  </Button>
                  <Button size="sm" className="btn-mark" data-shortcut="mark-out" title="Marcar fim aqui (O)" onClick={() => setRange(draft.start, Math.max(now(), draft.start + 3))}>
                    Marcar fim aqui <Kbd>O</Kbd>
                  </Button>
                </div>
              </>
            )}
          </div>
          <p className="preview-caption">Vídeo original (trecho marcado na linha do tempo)</p>
          <video
            ref={player}
            className="source-player"
            src={media.videoFile(clip.video_id)}
            controls
            controlsList="nodownload"
            disablePictureInPicture
            preload="metadata"
            onLoadedMetadata={(e) => {
              e.currentTarget.currentTime = draft.start;
            }}
            onTimeUpdate={(e) => {
              const t = e.currentTarget.currentTime;
              setCursor(t);
              if (stopAt.current != null && t >= stopAt.current) {
                e.currentTarget.pause();
                stopAt.current = null;
              }
            }}
            onError={() => setUnplayable(true)}
          />
        </div>
      )}

      {changed && (
        <Notice tone="info" title="Início ou fim alterados">
          <div className="stack-sm">
            <p>Ao salvar, o Clipador recalcula para o novo trecho o enquadramento automático, as pausas encurtadas e os tempos de zooms e efeitos.</p>
            <Checkbox
              label="Manter as palavras da legenda como estão"
              checked={keepWords}
              onChange={onKeepWords}
              hint="Desmarcado: as palavras são refeitas pela transcrição do novo trecho (edições de texto feitas nas palavras se perdem). Marcado: suas edições ficam, mas partes novas do trecho ficam sem legenda até você ressincronizar."
            />
          </div>
        </Notice>
      )}
    </div>
  );
}
