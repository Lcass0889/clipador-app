// Quadro do vídeo original com a janela de recorte e o retângulo da facecam desenhados por cima.
import { useEffect, useRef, useState, type PointerEvent } from "react";
import { media, type Rect } from "../../api";
import { clamp, round } from "../../format";

interface Props {
  videoId: number;
  /** O arquivo original existe no disco (video.has_file); sem ele o quadro mostra a miniatura do vídeo. */
  hasFile: boolean;
  aspect: number;
  /** Instante do vídeo original mostrado como referência (segundos). */
  time: number;
  /** Janela de recorte horizontal: centro e largura como fração da largura do original. */
  cropWindow?: { center: number; width: number } | null;
  facecam?: Rect | null;
  onFacecamChange?: (rect: Rect) => void;
}

type DragMode = "move" | "resize";

export function SourceFrame({ videoId, hasFile, aspect, time, cropWindow, facecam, onFacecamChange }: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const drag = useRef<{ mode: DragMode; x: number; y: number; rect: Rect } | null>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const [noPoster, setNoPoster] = useState(false);

  useEffect(() => {
    const el = videoRef.current;
    if (el && ready && Number.isFinite(time)) el.currentTime = Math.max(0, time);
  }, [time, ready]);

  const begin = (mode: DragMode) => (e: PointerEvent<HTMLDivElement>) => {
    if (!facecam || !onFacecamChange) return;
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { mode, x: e.clientX, y: e.clientY, rect: facecam };
  };
  const onMove = (e: PointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    const box = boxRef.current?.getBoundingClientRect();
    if (!d || !box || !onFacecamChange || !e.currentTarget.hasPointerCapture(e.pointerId)) return;
    const dx = (e.clientX - d.x) / box.width;
    const dy = (e.clientY - d.y) / box.height;
    const r = d.rect;
    if (d.mode === "move") {
      onFacecamChange({ x: round(clamp(r.x + dx, 0, 1 - r.w), 3), y: round(clamp(r.y + dy, 0, 1 - r.h), 3), w: r.w, h: r.h });
    } else {
      onFacecamChange({ x: r.x, y: r.y, w: round(clamp(r.w + dx, 0.05, 1 - r.x), 3), h: round(clamp(r.h + dy, 0.05, 1 - r.y), 3) });
    }
  };
  const end = () => {
    drag.current = null;
  };

  let crop: { left: number; width: number } | null = null;
  if (cropWindow && cropWindow.width < 0.999) {
    const left = clamp(cropWindow.center - cropWindow.width / 2, 0, 1 - cropWindow.width);
    crop = { left, width: cropWindow.width };
  }

  return (
    <div ref={boxRef} className="source-frame" style={{ aspectRatio: String(aspect) }}>
      {failed || !hasFile ? (
        !noPoster && <img src={media.videoPoster(videoId)} alt="Quadro do vídeo original" onError={() => setNoPoster(true)} />
      ) : (
        <video ref={videoRef} src={media.videoFile(videoId)} muted playsInline preload="metadata" onLoadedMetadata={() => setReady(true)} onError={() => setFailed(true)} aria-label="Quadro do vídeo original" />
      )}
      {crop && (
        <>
          <div className="crop-shade" style={{ left: 0, width: `${crop.left * 100}%` }} />
          <div className="crop-shade" style={{ left: `${(crop.left + crop.width) * 100}%`, right: 0 }} />
          <div className="crop-window" style={{ left: `${crop.left * 100}%`, width: `${crop.width * 100}%` }} />
        </>
      )}
      {facecam && (
        <div
          className={`facecam-rect ${onFacecamChange ? "is-editable" : ""}`}
          style={{ left: `${facecam.x * 100}%`, top: `${facecam.y * 100}%`, width: `${facecam.w * 100}%`, height: `${facecam.h * 100}%` }}
          onPointerDown={begin("move")}
          onPointerMove={onMove}
          onPointerUp={end}
          onPointerCancel={end}
        >
          <span>facecam</span>
          {onFacecamChange && <div className="facecam-handle" onPointerDown={begin("resize")} onPointerMove={onMove} onPointerUp={end} onPointerCancel={end} />}
        </div>
      )}
    </div>
  );
}
