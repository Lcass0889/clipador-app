// Gráfico de linhas em SVG, sem biblioteca: uma escala só, linhas de 2 px, rótulo no fim de cada linha,
// legenda acima e uma linha vertical com a dica ao passar o mouse. Os valores são acumulados (visualizações
// até aquele momento), então a dica de cada série mostra o último ponto até o instante apontado.
import { useEffect, useMemo, useRef, useState, type PointerEvent } from "react";
import { fmtCompact, fmtNumber } from "../format";

export interface ChartSeries {
  key: string;
  label: string;
  /** Cor da série: uma variável CSS (ex.: "var(--viz-youtube)"). */
  color: string;
  points: { x: number; y: number }[];
}

const M = { top: 12, right: 112, bottom: 26, left: 48 };

function niceStep(raw: number) {
  const pow = 10 ** Math.floor(Math.log10(raw));
  const f = raw / pow;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * pow;
}

/** Último ponto com x <= alvo (valor acumulado naquele instante). */
function valueAt(points: { x: number; y: number }[], x: number): number | null {
  let out: number | null = null;
  for (const p of points) {
    if (p.x <= x) out = p.y;
    else break;
  }
  return out;
}

export function LineChart({
  series,
  height = 240,
  formatX,
  formatTipX,
  ariaLabel,
}: {
  series: ChartSeries[];
  height?: number;
  /** Rótulo curto do eixo X. */
  formatX: (x: number) => string;
  /** Rótulo da dica (pode ser mais longo). */
  formatTipX?: (x: number) => string;
  ariaLabel: string;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [hoverX, setHoverX] = useState<number | null>(null);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(280, Math.round(entry.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const geo = useMemo(() => {
    const all = series.flatMap((s) => s.points);
    const xs = Array.from(new Set(all.map((p) => p.x))).sort((a, b) => a - b);
    let x0 = xs[0] ?? 0;
    let x1 = xs[xs.length - 1] ?? 1;
    if (x0 === x1) {
      x0 -= 1;
      x1 += 1;
    }
    const maxY = Math.max(0, ...all.map((p) => p.y));
    const step = niceStep(Math.max(1, maxY) / 4);
    const yMax = Math.max(step, Math.ceil(maxY / step) * step);
    const yTicks: number[] = [];
    for (let v = 0; v <= yMax + step / 2; v += step) yTicks.push(v);
    const plotW = Math.max(40, width - M.left - M.right);
    const plotH = height - M.top - M.bottom;
    const sx = (x: number) => M.left + ((x - x0) / (x1 - x0)) * plotW;
    const sy = (y: number) => M.top + plotH - (y / yMax) * plotH;
    // marcas do eixo X espaçadas pelo tempo (as coletas não são regulares), presas ao ponto mais próximo
    const nTicks = Math.min(xs.length, Math.max(2, Math.floor(plotW / 120)));
    const nearest = (t: number) => xs.reduce((b, x) => (Math.abs(x - t) < Math.abs(b - t) ? x : b), xs[0]);
    const xTicks = xs.length <= 1 ? xs : Array.from({ length: nTicks }, (_, i) => nearest(x0 + ((x1 - x0) * i) / (nTicks - 1)));
    return { xs, x0, x1, xTicks, yTicks, plotW, plotH, sx, sy };
  }, [series, width, height]);

  // rótulos no fim das linhas, afastados para não se sobreporem
  const endLabels = useMemo(() => {
    const items = series
      .filter((s) => s.points.length > 0)
      .map((s) => {
        const last = s.points[s.points.length - 1];
        return { key: s.key, label: s.label, value: last.y, color: s.color, x: geo.sx(last.x), y: geo.sy(last.y), ty: geo.sy(last.y) };
      })
      .sort((a, b) => a.y - b.y);
    const GAP = 15;
    for (let i = 1; i < items.length; i++) if (items[i].ty - items[i - 1].ty < GAP) items[i].ty = items[i - 1].ty + GAP;
    const overflow = items.length ? items[items.length - 1].ty - (M.top + geo.plotH) : 0;
    if (overflow > 0) items.forEach((it) => (it.ty -= overflow));
    return items;
  }, [series, geo]);

  const onMove = (e: PointerEvent<SVGRectElement>) => {
    const rect = (e.currentTarget.ownerSVGElement as SVGSVGElement).getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * width;
    const raw = geo.x0 + ((px - M.left) / geo.plotW) * (geo.x1 - geo.x0);
    let best = geo.xs[0];
    for (const x of geo.xs) if (Math.abs(x - raw) < Math.abs(best - raw)) best = x;
    setHoverX(best ?? null);
  };

  const tip =
    hoverX == null
      ? null
      : {
          left: geo.sx(hoverX),
          rows: series.map((s) => ({ key: s.key, label: s.label, color: s.color, value: valueAt(s.points, hoverX) })),
        };

  return (
    <div className="lc" ref={wrapRef}>
      {series.length > 1 && (
        <ul className="lc-legend" aria-hidden="true">
          {series.map((s) => (
            <li key={s.key}>
              <span className="lc-swatch" style={{ background: s.color }} />
              {s.label}
            </li>
          ))}
        </ul>
      )}
      <div className="lc-plot">
        <svg viewBox={`0 0 ${width} ${height}`} width="100%" height={height} role="img" aria-label={ariaLabel}>
          {geo.yTicks.map((v) => (
            <g key={v}>
              <line className={v === 0 ? "lc-base" : "lc-grid"} x1={M.left} x2={M.left + geo.plotW} y1={geo.sy(v)} y2={geo.sy(v)} />
              <text className="lc-axis" x={M.left - 8} y={geo.sy(v)} dy="0.32em" textAnchor="end">
                {fmtCompact(v)}
              </text>
            </g>
          ))}
          {geo.xs.length > 0 &&
            Array.from(new Set(geo.xTicks)).map((x, i, arr) => (
              <text key={x} className="lc-axis" x={geo.sx(x)} y={height - 6} textAnchor={arr.length > 1 && i === 0 ? "start" : arr.length > 1 && i === arr.length - 1 ? "end" : "middle"}>
                {formatX(x)}
              </text>
            ))}
          {series.map((s) =>
            s.points.length > 1 ? (
              <path key={s.key} className="lc-line" style={{ stroke: s.color }} d={s.points.map((p, i) => `${i ? "L" : "M"}${geo.sx(p.x).toFixed(1)},${geo.sy(p.y).toFixed(1)}`).join("")} />
            ) : null,
          )}
          {endLabels.map((l) => (
            <g key={l.key}>
              <circle className="lc-dot" cx={l.x} cy={l.y} r={4} style={{ fill: l.color }} />
              <text className="lc-end" x={M.left + geo.plotW + 10} y={l.ty} dy="0.32em">
                <tspan className="lc-end-name">{l.label}</tspan> <tspan className="lc-end-val">{fmtCompact(l.value)}</tspan>
              </text>
            </g>
          ))}
          {tip && (
            <g pointerEvents="none">
              <line className="lc-cross" x1={tip.left} x2={tip.left} y1={M.top} y2={M.top + geo.plotH} />
              {tip.rows.map((r) => (r.value == null ? null : <circle key={r.key} className="lc-dot" cx={tip.left} cy={geo.sy(r.value)} r={4.5} style={{ fill: r.color }} />))}
            </g>
          )}
          <rect className="lc-hit" x={M.left} y={M.top} width={geo.plotW} height={geo.plotH} onPointerMove={onMove} onPointerLeave={() => setHoverX(null)} />
        </svg>
        {tip && hoverX != null && (
          <div className={`lc-tip ${tip.left > width * 0.6 ? "is-left" : ""}`} style={{ left: `${(tip.left / width) * 100}%`, top: M.top }}>
            <div className="lc-tip-head">{(formatTipX ?? formatX)(hoverX)}</div>
            {tip.rows.map((r) => (
              <div key={r.key} className="lc-tip-row">
                <span className="lc-swatch" style={{ background: r.color }} />
                <span className="lc-tip-label">{r.label}</span>
                <span className="lc-tip-val">{fmtNumber(r.value)}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

