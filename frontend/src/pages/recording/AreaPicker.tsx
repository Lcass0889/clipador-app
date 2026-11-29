// Escolha da área da live dentro da tela ou janela gravada: arrastar o retângulo move, o canto de baixo muda o
// tamanho e arrastar fora dele desenha um novo. Valores em frações da imagem (o gravador e o backend usam assim).
// Um clique solto fora do retângulo não apaga a área: o desenho só começa depois de 8 px de arrasto.
import { useRef, type PointerEvent } from "react";
import type { CaptureCrop } from "../../desktop";
import { clamp, round } from "../../format";

const MIN = 0.1; // o backend aceita áreas a partir de 10% de cada lado
const DRAW_PX = 8; // arrasto mínimo para desenhar uma área nova
const MOVE_PX = 2; // arrasto mínimo para mover ou mudar o tamanho (tremida do clique não conta)

type Mode = "move" | "resize" | "draw";

export function AreaPicker({
  image,
  aspect,
  crop,
  onChange,
  onCommit,
}: {
  image: string;
  aspect: number;
  crop: CaptureCrop;
  onChange: (crop: CaptureCrop) => void;
  /** Fim de um arrasto que mudou a área; recebe a área de antes (para "Voltar à área anterior"). */
  onCommit?: (before: CaptureCrop) => void;
}) {
  const boxRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ mode: Mode; x: number; y: number; start: CaptureCrop; px: number; py: number; moved: boolean } | null>(null);

  function point(e: PointerEvent) {
    const box = boxRef.current!.getBoundingClientRect();
    return { px: clamp((e.clientX - box.left) / box.width, 0, 1), py: clamp((e.clientY - box.top) / box.height, 0, 1), box };
  }

  const begin = (mode: Mode) => (e: PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    boxRef.current?.setPointerCapture(e.pointerId);
    const { px, py } = point(e);
    drag.current = { mode, x: e.clientX, y: e.clientY, start: crop, px, py, moved: false };
  };

  function onMove(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d || !boxRef.current?.hasPointerCapture(e.pointerId)) return;
    if (!d.moved) {
      if (Math.hypot(e.clientX - d.x, e.clientY - d.y) < (d.mode === "draw" ? DRAW_PX : MOVE_PX)) return;
      d.moved = true;
    }
    const { px, py, box } = point(e);
    const dx = (e.clientX - d.x) / box.width;
    const dy = (e.clientY - d.y) / box.height;
    const r = d.start;
    let next: CaptureCrop;
    if (d.mode === "move") {
      next = { x: clamp(r.x + dx, 0, 1 - r.w), y: clamp(r.y + dy, 0, 1 - r.h), w: r.w, h: r.h };
    } else if (d.mode === "resize") {
      next = { x: r.x, y: r.y, w: clamp(r.w + dx, MIN, 1 - r.x), h: clamp(r.h + dy, MIN, 1 - r.y) };
    } else {
      const x0 = Math.min(d.px, px);
      const y0 = Math.min(d.py, py);
      const w = Math.max(MIN, Math.abs(px - d.px));
      const h = Math.max(MIN, Math.abs(py - d.py));
      next = { x: Math.min(x0, 1 - w), y: Math.min(y0, 1 - h), w, h };
    }
    onChange({ x: round(next.x, 4), y: round(next.y, 4), w: round(next.w, 4), h: round(next.h, 4) });
  }

  function onEnd(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    drag.current = null;
    if (d?.moved) onCommit?.(d.start);
    if (boxRef.current?.hasPointerCapture(e.pointerId)) boxRef.current.releasePointerCapture(e.pointerId);
  }

  const pct = (v: number) => `${(v * 100).toFixed(2)}%`;
  // fora da área fica escurecido (sombra do retângulo): é o que não vai para os cortes
  return (
    <div
      ref={boxRef}
      className="area-picker"
      style={{ aspectRatio: String(aspect) }}
      onPointerDown={begin("draw")}
      onPointerMove={onMove}
      onPointerUp={onEnd}
      onPointerCancel={onEnd}
    >
      <img src={image} alt="" draggable={false} />
      <div
        className="area-picker-rect"
        style={{ left: pct(crop.x), top: pct(crop.y), width: pct(crop.w), height: pct(crop.h) }}
        onPointerDown={begin("move")}
        role="presentation"
      >
        <div className="area-picker-handle" onPointerDown={begin("resize")} />
      </div>
    </div>
  );
}
