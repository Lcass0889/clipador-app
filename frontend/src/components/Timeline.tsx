// Linha do tempo de intensidade: curva dos sinais de áudio/imagem, picos detectados, faixas dos cortes
// e (opcionalmente) uma seleção com alças de início e fim.
import { useMemo, useRef, type KeyboardEvent, type PointerEvent } from "react";
import { Link } from "react-router-dom";
import { clamp, fmtClock, fmtClockPrecise, round } from "../format";

export interface TimelineRange {
  id: number | string;
  start: number;
  end: number;
  label: string;
  to?: string;
  tone?: "default" | "approved" | "rejected" | "current";
}
interface Props {
  duration: number;
  curve: number[];
  peaks?: { t: number; strength: number }[];
  ranges?: TimelineRange[];
  /** Janela visível em segundos (padrão: vídeo inteiro). */
  view?: { from: number; to: number };
  selection?: { start: number; end: number };
  onSelectionChange?: (start: number, end: number) => void;
  minSpan?: number;
  maxSpan?: number;
  cursor?: number | null;
  onSeek?: (t: number) => void;
  height?: number;
  label: string;
}

const W = 1000;
/** Altura de cada faixa de corte e o passo entre linhas de faixas sobrepostas (pages.css: .tl-range). */
const RANGE_H = 10;
const LANE_STEP = 12;
const RANGE_GAP = 4;

/** Distribui as faixas em linhas: uma faixa que encosta em outra desce para a próxima linha livre. */
function assignLanes(ranges: TimelineRange[]): { lanes: Map<TimelineRange["id"], number>; count: number } {
  const lanes = new Map<TimelineRange["id"], number>();
  const ends: number[] = [];
  for (const r of [...ranges].sort((a, b) => a.start - b.start || a.end - b.end)) {
    let lane = ends.findIndex((end) => end <= r.start);
    if (lane < 0) {
      lane = ends.length;
      ends.push(r.end);
    } else ends[lane] = r.end;
    lanes.set(r.id, lane);
  }
  return { lanes, count: ends.length };
}

export function Timeline({ duration, curve, peaks = [], ranges = [], view, selection, onSelectionChange, minSpan = 3, maxSpan = 180, cursor, onSeek, height = 92, label }: Props) {
  const from = clamp(view?.from ?? 0, 0, duration);
  const to = clamp(view?.to ?? duration, from + 0.001, Math.max(duration, from + 0.001));
  const span = to - from;
  const boxRef = useRef<HTMLDivElement>(null);
  const pct = (t: number) => ((t - from) / span) * 100;
  const inView = (t: number) => t >= from && t <= to;

  const area = useMemo(() => {
    const n = curve.length;
    if (n < 2 || duration <= 0) return "";
    let lo = Infinity;
    let hi = -Infinity;
    for (const v of curve) {
      if (v < lo) lo = v;
      if (v > hi) hi = v;
    }
    const scale = hi - lo || 1;
    const step = duration / (n - 1);
    const i0 = Math.max(0, Math.floor(from / step));
    const i1 = Math.min(n - 1, Math.ceil(to / step));
    const top = 6;
    const base = height;
    let d = "";
    for (let i = i0; i <= i1; i++) {
      const x = ((i * step - from) / span) * W;
      const y = base - ((curve[i] - lo) / scale) * (base - top);
      d += `${i === i0 ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
    }
    const xStart = ((i0 * step - from) / span) * W;
    const xEnd = ((i1 * step - from) / span) * W;
    return `${d}L${xEnd.toFixed(1)} ${base}L${xStart.toFixed(1)} ${base}Z`;
  }, [curve, duration, from, to, span, height]);

  const timeAt = (clientX: number) => {
    const rect = boxRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0) return from;
    return clamp(from + ((clientX - rect.left) / rect.width) * span, from, to);
  };
  const move = (edge: "start" | "end", t: number) => {
    if (!selection || !onSelectionChange) return;
    let { start, end } = selection;
    if (edge === "start") start = clamp(round(t, 1), Math.max(0, end - maxSpan), end - minSpan);
    else end = clamp(round(t, 1), start + minSpan, Math.min(duration, start + maxSpan));
    onSelectionChange(Math.max(0, start), end);
  };
  const handleProps = (edge: "start" | "end") => {
    const value = selection ? selection[edge] : 0;
    return {
      role: "slider" as const,
      tabIndex: 0,
      "aria-label": edge === "start" ? "Início do corte" : "Fim do corte",
      "aria-valuemin": 0,
      "aria-valuemax": Math.round(duration),
      "aria-valuenow": Math.round(value * 10) / 10,
      "aria-valuetext": fmtClockPrecise(value),
      className: `tl-handle tl-handle-${edge}`,
      style: { left: `${clamp(pct(value), 0, 100)}%` },
      onPointerDown: (e: PointerEvent<HTMLDivElement>) => {
        e.preventDefault();
        e.stopPropagation();
        e.currentTarget.setPointerCapture(e.pointerId);
        e.currentTarget.focus();
      },
      onPointerMove: (e: PointerEvent<HTMLDivElement>) => {
        if (e.currentTarget.hasPointerCapture(e.pointerId)) move(edge, timeAt(e.clientX));
      },
      onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => {
        const stepSize = e.shiftKey ? 1 : 0.1;
        if (e.key === "ArrowLeft" || e.key === "ArrowDown") {
          e.preventDefault();
          move(edge, value - stepSize);
        } else if (e.key === "ArrowRight" || e.key === "ArrowUp") {
          e.preventDefault();
          move(edge, value + stepSize);
        }
      },
    };
  };

  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => from + f * span);
  const { lanes, count: laneCount } = useMemo(() => assignLanes(ranges), [ranges]);
  const rangesHeight = ranges.length ? RANGE_GAP + (laneCount - 1) * LANE_STEP + RANGE_H + RANGE_GAP : 0;
  const selStart = selection ? clamp(pct(selection.start), 0, 100) : 0;
  const selEnd = selection ? clamp(pct(selection.end), 0, 100) : 0;

  return (
    <div className="tl">
      <div
        ref={boxRef}
        className={`tl-box ${onSeek ? "is-seekable" : ""}`}
        style={{ height: height + rangesHeight }}
        onClick={onSeek ? (e) => onSeek(timeAt(e.clientX)) : undefined}
      >
        <svg className="tl-svg" viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" style={{ height }} role="img" aria-label={label}>
          {[0.25, 0.5, 0.75].map((f) => (
            <line key={f} className="tl-grid" x1={f * W} x2={f * W} y1={0} y2={height} />
          ))}
          {area && <path className="tl-area" d={area} />}
          {peaks
            .filter((p) => inView(p.t))
            .map((p) => (
              <line key={p.t} className="tl-peak" x1={(pct(p.t) / 100) * W} x2={(pct(p.t) / 100) * W} y1={0} y2={10 + Math.min(1, Math.max(0, p.strength)) * 8}>
                <title>{`Pico em ${fmtClock(p.t)}`}</title>
              </line>
            ))}
        </svg>
        {selection && (
          <>
            {/* o que fica fora do trecho escurece; o trecho em si fica com a imagem limpa e as bordas amarelas */}
            <div className="tl-dim" style={{ left: 0, width: `${selStart}%`, height }} aria-hidden="true" />
            <div className="tl-dim" style={{ left: `${selEnd}%`, right: 0, height }} aria-hidden="true" />
            <div className="tl-selection" style={{ left: `${selStart}%`, width: `${Math.max(0, selEnd - selStart)}%`, height }} />
          </>
        )}
        {cursor != null && inView(cursor) && <div className="tl-cursor" style={{ left: `${pct(cursor)}%`, height }} />}
        {ranges.map((r) => {
          if (r.end < from || r.start > to) return null;
          const left = clamp(pct(r.start), 0, 100);
          const width = Math.max(0.6, clamp(pct(r.end), 0, 100) - left);
          const props = {
            className: `tl-range tl-range-${r.tone ?? "default"}`,
            style: { left: `${left}%`, width: `${width}%`, top: height + RANGE_GAP + (lanes.get(r.id) ?? 0) * LANE_STEP },
            title: `${r.label} (${fmtClock(r.start)} a ${fmtClock(r.end)})`,
          };
          return r.to ? (
            <Link key={r.id} to={r.to} {...props} onClick={(e) => e.stopPropagation()}>
              <span className="sr-only">{props.title}</span>
            </Link>
          ) : (
            <div key={r.id} {...props} />
          );
        })}
        {selection && onSelectionChange && (
          <>
            <div {...handleProps("start")} />
            <div {...handleProps("end")} />
          </>
        )}
      </div>
      <div className="tl-axis mono" aria-hidden="true">
        {ticks.map((t, i) => (
          <span key={i}>{fmtClock(t)}</span>
        ))}
      </div>
    </div>
  );
}
