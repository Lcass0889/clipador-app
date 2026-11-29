// IA pelo painel: gasto do mês com o limite editável, teste da chave da Anthropic e as janelas de
// "Refazer com IA" (vídeo e corte), sempre com a estimativa de custo antes de confirmar.
import { useEffect, useState } from "react";
import { api, errorMessage, type AiEstimate, type AiKeyTest, type AiStatus, type ClipAiPreview, type ClipAiResult, type VideoAiPreview } from "../api";
import { fmtUsd } from "../format";
import { useBusy } from "../hooks/useBusy";
import { Dialog } from "./Dialog";
import { Badge, Button, Checkbox, LoadError, Loading, Meter, Notice, NumberInput } from "./ui";

/** Valores pequenos (centavos) precisam de mais casas para não aparecerem como zero. */
export function fmtUsdFine(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n)) return "—";
  if (n >= 0.1 || n === 0) return fmtUsd(n);
  return `US$ ${n.toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
}

/** "Este mês: US$ X de US$ Y (limite)" ou "(sem limite)". */
export function spendLine(s: Pick<AiStatus, "spent_usd" | "budget_usd">): string {
  return s.budget_usd > 0 ? `Este mês: ${fmtUsdFine(s.spent_usd)} de ${fmtUsd(s.budget_usd)} (limite)` : `Este mês: ${fmtUsdFine(s.spent_usd)} (sem limite)`;
}

const BUDGET_KEY = "CLIPADOR_MONTHLY_BUDGET_USD";

// ---------------------------------------------------------------------------- gasto do mês
export function AiSpend({ status, onChanged, compact }: { status: AiStatus; onChanged: () => void; compact?: boolean }) {
  const busy = useBusy();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState<number | null>(status.budget_usd);

  useEffect(() => {
    if (!editing) setValue(status.budget_usd);
  }, [status.budget_usd, editing]);

  const save = async () => {
    if (value == null || value < 0) return;
    // o mesmo campo do grupo "Limites" em Configurações → Chaves e integrações
    const done = await busy.run("budget", () => api.saveIntegrations({ [BUDGET_KEY]: String(value) }), value > 0 ? `Limite mensal: ${fmtUsd(value)}.` : "Gasto com IA sem limite mensal.");
    if (done) {
      setEditing(false);
      onChanged();
    }
  };

  return (
    <div className="stack-sm ai-spend">
      {status.budget_usd > 0 ? (
        <Meter label="Gasto com IA" value={status.spent_usd} max={status.budget_usd} caption={spendLine(status)} />
      ) : (
        <div className="meter-head">
          <span>Gasto com IA</span>
          <span className="num muted">{spendLine(status)}</span>
        </div>
      )}
      {status.budget_reached && (
        <Notice tone="warn">Limite do mês atingido: o Clipador para de chamar o Claude e usa as regras locais até você aumentar o limite ou o mês virar.</Notice>
      )}
      {!compact && !status.paid && status.spent_usd === 0 && <p className="small muted">Sem custo com IA paga neste mês.</p>}
      {editing ? (
        <div className="row ai-budget-edit">
          <label className="small" htmlFor="ai-budget">
            Limite mensal (US$)
          </label>
          <NumberInput id="ai-budget" value={value} onChange={setValue} min={0} max={10000} step={0.5} className="mono" />
          <Button size="sm" variant="primary" busy={busy.is("budget")} disabled={value == null} onClick={save}>
            Salvar
          </Button>
          <Button size="sm" variant="ghost" disabled={busy.is("budget")} onClick={() => setEditing(false)}>
            Cancelar
          </Button>
        </div>
      ) : (
        <div className="row">
          <Button size="sm" icon="edit" onClick={() => setEditing(true)} disabled={status.budget_overridden}>
            {status.budget_usd > 0 ? "Mudar limite" : "Definir limite"}
          </Button>
          {!compact && <span className="small muted">Use 0 para não limitar. Ao atingir o limite, o Clipador volta para as regras locais.</span>}
        </div>
      )}
      {status.budget_overridden && <p className="small muted">O limite vem de uma variável de ambiente do sistema (CLIPADOR_MONTHLY_BUDGET_USD) e não pode ser mudado aqui.</p>}
    </div>
  );
}

// ---------------------------------------------------------------------------- testar a chave
const KEY_TONE: Record<string, "ok" | "warn" | "danger" | "info"> = {
  ok: "ok",
  no_key: "info",
  rate_limited: "warn",
  offline: "warn",
  unavailable: "warn",
  budget: "warn",
};

export function AiKeyTestButton({ disabled, onTested }: { disabled?: boolean; onTested?: (r: AiKeyTest) => void }) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<AiKeyTest | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.aiTestKey();
      setResult(r);
      onTested?.(r);
    } catch (e) {
      setResult(null);
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="stack-sm ai-key-test">
      <div className="row">
        <Button size="sm" icon="spark" busy={busy} disabled={disabled} onClick={run}>
          Testar chave
        </Button>
        <span className="small muted">Faz uma chamada mínima ao Claude (custa uma fração de centavo, somada ao gasto do mês).</span>
      </div>
      {error && <Notice tone="danger">{error}</Notice>}
      {result && (
        <Notice tone={KEY_TONE[result.status] ?? "danger"} title={result.ok ? "Chave funcionando" : "A chave não funcionou"}>
          {result.message}
          {result.cost_usd > 0 && <> Custo do teste: {fmtUsdFine(result.cost_usd)}.</>}
        </Notice>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- estimativa
function EstimateView({ estimate }: { estimate: AiEstimate }) {
  if (!estimate.paid) return <p className="small soft">{estimate.basis}</p>;
  return (
    <div className="stack-sm">
      <div className="row-between ai-estimate-total">
        <span className="strong">Custo estimado</span>
        <span className="mono strong">
          {fmtUsdFine(estimate.usd)} <span className="muted">(até {fmtUsdFine(estimate.usd_high)})</span>
        </span>
      </div>
      <ul className="small soft ai-estimate-items">
        {estimate.items
          .filter((i) => i.calls > 0)
          .map((i) => (
            <li key={i.key} className="row-between">
              <span>{i.label}</span>
              <span className="mono">{fmtUsdFine(i.usd)}</span>
            </li>
          ))}
      </ul>
      <p className="small muted">
        {spendLine({ spent_usd: estimate.spent_usd, budget_usd: estimate.budget_usd })}. {estimate.basis}
      </p>
      {estimate.budget_reached ? (
        <Notice tone="danger">O limite mensal de gastos com IA já foi atingido. Aumente o limite em Configurações para continuar.</Notice>
      ) : (
        !estimate.fits_budget && <Notice tone="warn">O custo pode passar do que resta do limite do mês ({fmtUsdFine(estimate.remaining_usd)}). Se o limite for atingido no meio, o resto é feito pelas regras locais.</Notice>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- refazer com IA: vídeo
export function VideoAiRedoDialog({ videoId, onClose, onDone }: { videoId: number; onClose: () => void; onDone: () => void }) {
  const busy = useBusy();
  const [preview, setPreview] = useState<VideoAiPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [replace, setReplace] = useState(true);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    api.videoAiPreview(videoId).then(
      (p) => !cancelled && setPreview(p),
      (e) => !cancelled && setError(errorMessage(e)),
    );
    return () => {
      cancelled = true;
    };
  }, [videoId, attempt]);

  const confirm = async () => {
    const done = await busy.run("redo", () => api.videoAiRedo(videoId, replace), (r) =>
      r.replaced > 0 ? `Nova seleção com IA na fila. ${r.replaced} corte${r.replaced > 1 ? "s" : ""} pendente${r.replaced > 1 ? "s" : ""} será${r.replaced > 1 ? "ão" : ""} substituído${r.replaced > 1 ? "s" : ""}.` : "Nova seleção com IA na fila.",
    );
    if (done) {
      onDone();
      onClose();
    }
  };

  const kept = preview?.kept;
  const keptTotal = kept ? kept.approved + kept.published + kept.manual + kept.other : 0;
  const blocked = preview?.estimate.budget_reached || preview?.estimate.provider === "none";
  return (
    <Dialog
      title="Refazer seleção com IA"
      onClose={onClose}
      locked={busy.is("redo")}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy.is("redo")}>
            Voltar
          </Button>
          <Button variant="primary" icon="spark" busy={busy.is("redo")} disabled={!preview || blocked} onClick={confirm}>
            Refazer com IA
          </Button>
        </>
      }
    >
      {error ? (
        <LoadError message={error} onRetry={() => setAttempt((n) => n + 1)} />
      ) : !preview ? (
        <Loading label="Calculando a estimativa…" />
      ) : (
        <div className="stack">
          <p>
            A IA ({preview.estimate.model || preview.estimate.provider}) relê a transcrição inteira e escolhe os momentos de novo, com as preferências atuais do projeto. Os cortes
            novos são renderizados e ganham títulos e textos.
          </p>
          <EstimateView estimate={preview.estimate} />
          {preview.replace.length > 0 ? (
            <Checkbox
              label={`Substituir os ${preview.replace.length} corte${preview.replace.length > 1 ? "s" : ""} automático${preview.replace.length > 1 ? "s" : ""} ainda pendente${preview.replace.length > 1 ? "s" : ""} (o arquivo renderizado deles é apagado)`}
              checked={replace}
              onChange={setReplace}
            />
          ) : (
            <p className="small soft">Nenhum corte pendente para substituir: só entram momentos novos.</p>
          )}
          {!replace && preview.replace.length > 0 && <p className="small muted">Sem substituir, a IA não repete trechos que já têm corte: só entram momentos novos.</p>}
          {keptTotal > 0 && kept && (
            <p className="small soft">
              Ficam como estão:{" "}
              {[
                kept.approved && `${kept.approved} aprovado${kept.approved > 1 ? "s" : ""}`,
                kept.published && `${kept.published} com publicação`,
                kept.manual && `${kept.manual} manual${kept.manual > 1 ? "is" : ""} ou longo${kept.manual > 1 ? "s" : ""}`,
                kept.other && `${kept.other} rejeitado${kept.other > 1 ? "s" : ""}, variação${kept.other > 1 ? "ões" : ""} ou em render`,
              ]
                .filter(Boolean)
                .join(", ")}
              .
            </p>
          )}
        </div>
      )}
    </Dialog>
  );
}

// ---------------------------------------------------------------------------- refazer com IA: corte
export function ClipAiTextsDialog({ clipId, onClose, onDone }: { clipId: number; onClose: () => void; onDone: (r: ClipAiResult) => void }) {
  const [preview, setPreview] = useState<ClipAiPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setError(null);
    api.clipAiPreview(clipId).then(
      (p) => !cancelled && setPreview(p),
      (e) => !cancelled && setError(errorMessage(e)),
    );
    return () => {
      cancelled = true;
    };
  }, [clipId, attempt]);

  const confirm = async () => {
    setRunning(true);
    setFailure(null);
    try {
      const r = await api.clipAiTexts(clipId);
      onDone(r);
      onClose();
    } catch (e) {
      setFailure(errorMessage(e));
    } finally {
      setRunning(false);
    }
  };

  const blocked = !!preview?.blocked || !!preview?.estimate.budget_reached || preview?.estimate.provider === "none";
  return (
    <Dialog
      title="Refazer textos com IA"
      onClose={onClose}
      locked={running}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={running}>
            Voltar
          </Button>
          <Button variant="primary" icon="spark" busy={running} disabled={!preview || blocked} onClick={confirm}>
            Refazer textos
          </Button>
        </>
      }
    >
      {error ? (
        <LoadError message={error} onRetry={() => setAttempt((n) => n + 1)} />
      ) : !preview ? (
        <Loading label="Calculando a estimativa…" />
      ) : (
        <div className="stack">
          {preview.blocked ? (
            <Notice tone="warn">{preview.blocked}</Notice>
          ) : (
            <p>
              A IA escreve de novo o título, o gancho na tela, a descrição, as legendas e as hashtags deste corte a partir do que é falado no trecho. O trecho e a edição não
              mudam. Se o gancho mudar, o corte precisa ser renderizado de novo.
            </p>
          )}
          <EstimateView estimate={preview.estimate} />
          {running && (
            <p className="small soft row">
              <Badge tone="info">Aguarde</Badge> O Claude está escrevendo (costuma levar de 10 a 40 segundos).
            </p>
          )}
          {failure && <Notice tone="danger">{failure}</Notice>}
        </div>
      )}
    </Dialog>
  );
}
