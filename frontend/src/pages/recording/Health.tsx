// Bloco "Saúde" da gravação: prévia ao vivo da área gravada, quadros por segundo, nível do som, codificador,
// disco e os avisos do gravador (tela preta, imagem congelada, som mudo, tamanho da janela mudou...).
// Os números vêm do processo principal (desktop/src/recorder.js); aqui só mostramos.
import { Notice, Meter } from "../../components/ui";
import type { RecordingState } from "../../desktop";
import { fmtBytes, fmtClock } from "../../format";
import { fmtDb, fmtHours } from "./shared";

const ENCODER: Record<string, string> = { hardware: "placa de vídeo", software: "processador", unknown: "não informado" };
const FLOOR_DB = -60; // abaixo disso o medidor fica vazio (silêncio)

/** Avisos do gravador sem repetição (o formato antigo mandava um só, em `warning`). */
export function healthWarnings(state: RecordingState): string[] {
  const list = [...(state.health?.warnings ?? [])];
  if (state.warning && !list.includes(state.warning)) list.push(state.warning);
  return list.filter(Boolean);
}

export function HealthBlock({ state }: { state: RecordingState }) {
  const h = state.health;
  const db = h?.audioDb ?? null;
  const level = db == null || !Number.isFinite(db) ? 0 : Math.max(0, Math.min(-FLOOR_DB, db - FLOOR_DB));
  const target = state.fps || 0;
  const fpsLow = h?.fps != null && target > 0 && h.fps < Math.min(5, target);
  const warnings = healthWarnings(state);
  const disk = state.disk;
  const chunkAgo = h?.lastChunkAgo ?? null;
  const stale = chunkAgo != null && chunkAgo > 5;

  return (
    <section className="rec-health" aria-label="Saúde da gravação">
      <div className="rec-health-preview">
        {state.preview ? (
          <img src={state.preview} alt="Prévia do que está sendo gravado" />
        ) : (
          <span className="small muted">
            {state.sourceKind === "link" ? "A prévia aparece quando o player começar a tocar." : "A prévia aparece em alguns segundos."}
          </span>
        )}
        <span className="rec-health-preview-tag">prévia · atualiza a cada 5 s</span>
      </div>
      <div className="rec-health-body">
        <h3 className="rec-detail-title">Saúde</h3>
        {state.audio === false ? (
          <p className="small">
            <span className="text-warn">Sem som</span>:{" "}
            {state.sourceKind === "link" ? "o player não entregou o som da live." : "o Windows não liberou o áudio do computador."}
          </p>
        ) : (
          <Meter value={level} max={-FLOOR_DB} label="Som" caption={h ? fmtDb(db) : "—"} />
        )}
        <dl className="rec-stats rec-health-stats">
          <div>
            <dt>Quadros por segundo</dt>
            <dd className={`mono ${fpsLow ? "text-warn" : ""}`}>
              {h?.fps != null ? `${Math.round(h.fps)}${target ? ` de ${target}` : ""}` : "—"}
            </dd>
          </div>
          <div>
            <dt>Codificador</dt>
            <dd title={h?.codec ? `Formato: ${h.codec}` : undefined}>
              {h ? ENCODER[h.encoder] ?? h.encoder : "—"}
              {h?.codec ? <span className="muted"> · {h.codec}</span> : null}
            </dd>
          </div>
          <div>
            <dt>Ponto de corte</dt>
            <dd className="mono" title="Intervalo entre quadros-chave: quanto menor, mais rápido o recorte de cada momento">
              {h?.keyframeSec != null ? `a cada ${h.keyframeSec.toLocaleString("pt-BR", { maximumFractionDigits: 1 })} s` : "—"}
            </dd>
          </div>
          <div>
            <dt>Último pedaço</dt>
            <dd className={`mono ${stale ? "text-warn" : ""}`}>{chunkAgo == null ? "—" : chunkAgo <= 1 ? "agora" : `há ${fmtClock(chunkAgo)}`}</dd>
          </div>
          <div>
            <dt>Ritmo</dt>
            <dd className="mono">{state.rate ? `${fmtBytes(state.rate)}/min` : "—"}</dd>
          </div>
          <div>
            <dt>Disco livre</dt>
            <dd className={`mono ${disk?.hoursLeft != null && disk.hoursLeft < 1 ? "text-warn" : ""}`}>
              {disk?.free != null ? `${fmtBytes(disk.free)}${disk.hoursLeft != null ? ` · cabe ~${fmtHours(disk.hoursLeft)}` : ""}` : "—"}
            </dd>
          </div>
        </dl>
        {warnings.length > 0 && (
          <Notice tone="warn" title={warnings.length === 1 ? "Confira a captura" : `Confira a captura (${warnings.length} avisos)`}>
            <ul className="rec-warnings">
              {warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </Notice>
        )}
      </div>
    </section>
  );
}
