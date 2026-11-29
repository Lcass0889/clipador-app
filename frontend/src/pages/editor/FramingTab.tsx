// Aba "Enquadramento": layout, posição horizontal do recorte, área da facecam e altura da faixa da câmera.
import { useState } from "react";
import type { Plan, Rect } from "../../api";
import { Badge, Button, Field, Notice, NumberInput, RangeField, Select } from "../../components/ui";
import { clamp, fmtClockPrecise, fmtPercent, round } from "../../format";
import { optionsFrom, useMeta } from "../../hooks/context";
import { clipLength, isHorizontal, SPLIT_CAM_H, SPLIT_CAM_MAX, SPLIT_CAM_MIN, type TabProps } from "./draft";
import { SourceFrame } from "./SourceFrame";

interface Props extends TabProps {
  /** Volta ao recorte automático (recalculado no servidor quando necessário). */
  onAutoCrop: () => void;
  reframePending: boolean;
}

const DEFAULT_FACECAM: Rect = { x: 0.7, y: 0.64, w: 0.28, h: 0.33 };

/** Largura da janela recortada do original, como fração da largura do vídeo (null = sem recorte). */
function windowWidth(layout: string, aspect: number, camH: number): number | null {
  // no layout dividido o jogo ocupa o que sobra abaixo da faixa da câmera
  const target: Record<string, number> = { fill: 9 / 16, interview: 9 / 16, focus: 1, wide: 4 / 3, facecam_split: 1080 / (1920 - camH) };
  const a = target[layout];
  return a ? Math.min(1, a / aspect) : null;
}
function centerAt(keyframes: [number, number][], t: number): number {
  if (keyframes.length === 0) return 0.5;
  if (t <= keyframes[0][0]) return keyframes[0][1];
  for (let i = 1; i < keyframes.length; i++) {
    const [t0, x0] = keyframes[i - 1];
    const [t1, x1] = keyframes[i];
    if (t <= t1) return x0 + ((x1 - x0) * (t - t0)) / Math.max(0.001, t1 - t0);
  }
  return keyframes[keyframes.length - 1][1];
}

export function FramingTab({ clip, draft, base, setPlan, onAutoCrop, reframePending }: Props) {
  const meta = useMeta();
  const video = clip.video;
  const aspect = video && video.width > 0 && video.height > 0 ? video.width / video.height : 16 / 9;
  const plan = draft.plan;
  const layout = plan.layout ?? "fill";
  const length = clipLength(draft);
  const [refT, setRefT] = useState(Math.min(1, length / 2));
  const keyframes = plan.crop?.keyframes ?? [];
  const manual = !!plan.crop_manual;
  const camH = plan.split?.cam_h ?? SPLIT_CAM_H;
  const width = windowWidth(layout, aspect, camH);
  const center = centerAt(keyframes, refT);
  const facecam = plan.facecam ?? null;
  const layoutChanged = layout !== (base.plan.layout ?? "fill");
  const hasFile = video?.has_file !== false;
  // "voltar ao layout automático" pedido e ainda não salvo: o PATCH leva layout_manual = false, sem `layout`
  const autoLayoutPending = !!base.plan.layout_manual && plan.layout_manual === false && !layoutChanged;

  const chooseLayout = (next: string) => {
    const changes: Parameters<typeof setPlan>[0] = { layout: next, layout_manual: base.plan.layout_manual };
    if (next === "facecam_split" && !plan.facecam) changes.facecam = stripRect(video?.facecam) ?? DEFAULT_FACECAM;
    setPlan(changes);
  };
  const setFacecam = (rect: Rect) => setPlan({ facecam: { x: rect.x, y: rect.y, w: rect.w, h: rect.h } });
  const setFacecamField = (key: keyof Rect, value: number) => {
    const r = { ...(facecam ?? DEFAULT_FACECAM), [key]: clamp(round(value, 3), 0, 1) } as Rect;
    setFacecam({ x: r.x, y: r.y, w: Math.min(r.w, 1 - r.x), h: Math.min(r.h, 1 - r.y) });
  };
  const setCamH = (next: number) => {
    const value = Math.round(clamp(next, SPLIT_CAM_MIN, SPLIT_CAM_MAX) / 2) * 2;
    const changes: Partial<Plan> = { split: { cam_h: value } };
    // legenda e gancho que estão na posição automática da emenda (a mesma conta do servidor) acompanham a faixa
    const cap = plan.captions;
    if (cap && atSeam(cap.position, camH + 190)) changes.captions = { ...cap, position: round((value + 190) / 1920, 3) };
    const hook = plan.hook;
    if (hook && atSeam(hook.position, camH)) changes.hook = { ...hook, position: round(value / 1920, 3) };
    setPlan(changes);
  };

  if (isHorizontal(clip)) {
    return (
      <div className="stack">
        <Notice tone="info" title="Corte horizontal 16:9">
          Este corte sai no formato da live, com o quadro inteiro, o overlay e a câmera como foram transmitidos. Layout, recorte lateral, área da facecam e altura da câmera são ajustes dos
          cortes verticais e não se aplicam aqui.
        </Notice>
      </div>
    );
  }

  return (
    <div className="stack">
      <Field
        label="Layout"
        hint={layoutChanged ? "Layout definido manualmente. Ao salvar, a legenda é reposicionada para combinar com ele." : plan.layout_reason || undefined}
      >
        <Select value={layout} onChange={chooseLayout} options={optionsFrom(meta.layouts)} />
      </Field>
      {plan.layout_manual && !layoutChanged && (
        <p className="small muted">
          Você escolheu este layout; ele é mantido mesmo se o início ou o fim mudarem.{" "}
          <button type="button" className="link-btn" onClick={() => setPlan({ layout_manual: false })}>
            Voltar ao layout automático
          </button>
        </p>
      )}
      {autoLayoutPending && (
        <p className="small muted">
          O Clipador escolhe o layout de novo quando você salvar.{" "}
          <button type="button" className="link-btn" onClick={() => setPlan({ layout_manual: base.plan.layout_manual })}>
            Manter o layout atual
          </button>
        </p>
      )}

      {video ? (
        <div className="stack-sm">
          {!hasFile && <p className="small muted">O arquivo original não está mais neste computador: o quadro abaixo é só a miniatura do vídeo.</p>}
          <SourceFrame
            videoId={clip.video_id}
            hasFile={hasFile}
            aspect={aspect}
            time={draft.start + refT}
            cropWindow={width != null ? { center, width } : null}
            facecam={layout === "facecam_split" ? facecam : null}
            onFacecamChange={layout === "facecam_split" ? setFacecam : undefined}
          />
          <RangeField
            label="Quadro de referência"
            value={clamp(refT, 0, length)}
            min={0}
            max={Math.max(0.1, round(length, 1))}
            step={0.1}
            onChange={setRefT}
            format={(v) => fmtClockPrecise(draft.start + v)}
            hint="Só muda o quadro mostrado acima, para conferir o enquadramento em outros momentos do corte."
          />
        </div>
      ) : (
        <Notice tone="warn">O vídeo original deste corte não foi encontrado.</Notice>
      )}

      <section className="stack-sm">
        <div className="row-between">
          <h3>Recorte horizontal</h3>
          {width != null && <Badge tone={manual ? "outline" : "neutral"}>{manual ? "Manual: posição fixa" : "Automático: acompanha a ação"}</Badge>}
        </div>
        {width == null ? (
          <p className="muted">Este layout mostra o quadro inteiro do original, sem recorte lateral.</p>
        ) : width >= 0.999 ? (
          <p className="muted">O original já é estreito o bastante: não há o que deslocar para os lados.</p>
        ) : (
          <>
            <RangeField
              label="Posição horizontal"
              value={round(clamp(manual ? (keyframes[0]?.[1] ?? 0.5) : center, 0, 1), 3)}
              min={0}
              max={1}
              step={0.005}
              onChange={(x) => setPlan({ crop: { keyframes: [[0, round(x, 4)]] }, crop_manual: true })}
              format={(v) => (v < 0.45 ? `${fmtPercent(v)} (esquerda)` : v > 0.55 ? `${fmtPercent(v)} (direita)` : `${fmtPercent(v)} (centro)`)}
              hint={manual ? "A janela fica parada nessa posição durante todo o corte." : `Mover o controle fixa a janela e desliga o acompanhamento automático (${keyframes.length} pontos calculados).`}
            />
            {manual && (
              <div className="row">
                <Button size="sm" icon="undo" onClick={onAutoCrop}>
                  Voltar ao automático
                </Button>
              </div>
            )}
            {reframePending && !manual && <p className="small muted">O acompanhamento automático será recalculado pelo servidor quando você salvar.</p>}
          </>
        )}
      </section>

      {layout === "facecam_split" && (
        <section className="stack-sm">
          <h3>Altura da câmera</h3>
          <RangeField
            label="Parte da tela ocupada pela câmera"
            value={camH}
            min={SPLIT_CAM_MIN}
            max={SPLIT_CAM_MAX}
            step={2}
            onChange={setCamH}
            format={(v) => `${fmtPercent(v / 1920)} da altura`}
            hint="A câmera fica em cima e o jogo ocupa o resto. Nos canais de cortes a câmera fica entre 29% e 50% da altura, na maioria entre 33% e 45%. A legenda e o gancho que estão na emenda acompanham a mudança."
          />
        </section>
      )}

      {layout === "facecam_split" && (
        <section className="stack-sm">
          <h3>Área da facecam</h3>
          <p className="small muted">Obrigatória neste layout: é o pedaço do original que vai para a faixa de cima. Arraste o retângulo no quadro acima (canto inferior direito redimensiona) ou ajuste os números, de 0 a 1.</p>
          <div className="grid-4">
            {(
              [
                ["x", "Esquerda"],
                ["y", "Topo"],
                ["w", "Largura"],
                ["h", "Altura"],
              ] as const
            ).map(([key, label]) => (
              <Field key={key} label={label}>
                <NumberInput value={(facecam ?? DEFAULT_FACECAM)[key]} onChange={(v) => setFacecamField(key, v)} min={key === "w" || key === "h" ? 0.03 : 0} max={1} step={0.01} />
              </Field>
            ))}
          </div>
          {video?.facecam && (
            <div className="row">
              <Button size="sm" onClick={() => setFacecam(stripRect(video.facecam)!)}>
                {video.facecam.manual ? "Usar a área definida no vídeo" : "Usar a área detectada no vídeo"}
              </Button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}

/** A posição (0..1) está no ponto automático `px` de um quadro de 1920 (o servidor arredonda para 3 casas). */
function atSeam(position: number | undefined, px: number): boolean {
  return position != null && Math.abs(position - px / 1920) < 0.004;
}

function stripRect(rect: Rect | null | undefined): Rect | null {
  return rect ? { x: rect.x, y: rect.y, w: rect.w, h: rect.h } : null;
}
