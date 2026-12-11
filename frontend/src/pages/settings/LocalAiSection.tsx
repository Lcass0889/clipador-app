// IA local (trazida do Clipador Pro Mark 3): hardware desta máquina, modelos recomendados e download pelo Ollama.
import { useState } from "react";
import { api, type LocalAiStatus } from "../../api";
import { desktop, desktopError } from "../../desktop";
import { useConfirm, useToast } from "../../components/Feedback";
import { Badge, Button, LoadError, Notice, Panel, Progress, Skeleton } from "../../components/ui";
import { fmtPercent } from "../../format";
import { usePolling } from "../../hooks/usePolling";

const VENDOR: Record<string, string> = { nvidia: "NVIDIA", amd: "AMD", intel: "Intel", none: "Sem placa dedicada" };

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="hw-tile">
      <span className="hw-label">{label}</span>
      <span className="hw-value num">{value}</span>
      {sub && (
        <span className="hw-sub" title={sub}>
          {sub}
        </span>
      )}
    </div>
  );
}

export function LocalAiSection() {
  const toast = useToast();
  const confirm = useConfirm();
  const st = usePolling(() => api.localAi(), [], { active: (d) => d.pulls.length > 0 });
  const [asking, setAsking] = useState<string | null>(null);

  if (st.loading && !st.data) return <Skeleton variant="stats" />;
  if (st.error && !st.data) return <LoadError message={st.error} onRetry={st.reload} />;
  const d: LocalAiStatus = st.data!;
  const hw = d.hardware;

  const pull = async (name: string, size: number) => {
    const big = size >= d.confirm_above_gb;
    if (big) {
      const ok = await confirm({
        title: `Baixar ${name}?`,
        message: `O modelo ocupa cerca de ${size.toFixed(1)} GB no disco (livres: ${hw.disk_free_gb.toFixed(0)} GB). O download roda na fila e pode levar vários minutos.`,
        confirmLabel: "Baixar",
      });
      if (!ok) return;
    }
    setAsking(name);
    try {
      await api.pullModel(name, big);
      toast.ok(`Download de ${name} na fila.`);
      void st.reload();
    } catch (err) {
      toast.error(err);
    } finally {
      setAsking(null);
    }
  };

  const openOllamaSite = () => {
    if (desktop) void desktop.openExternal("https://ollama.com/download/windows").catch((e) => toast.error(desktopError(e)));
  };

  return (
    <div className="stack">
      <Panel title="Esta máquina">
        <div className="hw-grid">
          <Tile label="Memória RAM" value={`${hw.ram_total_gb.toFixed(0)} GB`} sub={`${hw.ram_free_gb.toFixed(1)} GB livres agora`} />
          <Tile
            label="Placa de vídeo"
            value={hw.vram_gb ? `${hw.vram_gb.toFixed(0)} GB` : VENDOR[hw.gpu_vendor] ?? hw.gpu_vendor}
            sub={hw.gpus.join(", ") || "Nenhuma encontrada"}
          />
          <Tile label="Processador" value={`${hw.threads} threads`} sub={hw.cpu} />
          <Tile label="Disco livre" value={`${hw.disk_free_gb.toFixed(0)} GB`} sub="na pasta de dados do Clipador" />
        </div>
        {hw.notes.map((n) => (
          <p key={n} className="small muted">
            {n}
          </p>
        ))}
      </Panel>

      <Panel
        title="Modelos do Ollama"
        actions={
          d.ollama.running ? (
            <Badge tone="ok">Ollama aberto</Badge>
          ) : (
            <Badge tone="warn">Ollama fechado</Badge>
          )
        }
      >
        <div className="stack">
          {!d.ollama.running && (
            <Notice
              tone="warn"
              title="O Ollama não está respondendo"
              action={
                desktop ? (
                  <Button size="sm" icon="external" onClick={openOllamaSite}>
                    Baixar o Ollama
                  </Button>
                ) : undefined
              }
            >
              O Ollama roda a IA no seu computador, sem custo por uso. Instale (ollama.com) e deixe aberto; o Clipador encontra sozinho
              em {d.ollama.url}.
            </Notice>
          )}
          <p className="small muted">
            Em uso agora:{" "}
            <span className="mono">{d.in_use.provider === "none" ? "nenhuma IA (regras locais)" : `${d.in_use.provider} · ${d.in_use.model}`}</span>. Recomendado para
            esta máquina: <span className="mono">{hw.recommended_text}</span> (texto) e <span className="mono">{hw.recommended_vision}</span> (imagens).
          </p>
          <div className="model-list">
            {d.catalog.map((m) => {
              const job = d.pulls.find((p) => p.model === m.name);
              return (
                <div key={m.name} className="model-row">
                  <div>
                    <div className="model-name">
                      <span className="mono">{m.name}</span>
                      {m.recommended && <Badge tone="accent">Recomendado</Badge>}
                      {m.installed && <Badge tone="ok">Instalado</Badge>}
                      <span className="small muted num">~{m.size_gb.toFixed(1)} GB · {m.kind === "vision" ? "imagens" : "texto"}</span>
                    </div>
                    <p className="small muted model-desc">{m.desc}</p>
                    {job && (
                      <>
                        <Progress value={job.status === "running" ? job.progress : null} label={`Download de ${m.name}`} />
                        <p className="small muted model-desc">
                          {job.status === "queued" ? "Na fila" : `${job.stage} · ${fmtPercent(job.progress)}`}
                        </p>
                      </>
                    )}
                  </div>
                  {!m.installed && !job && (
                    <Button
                      size="sm"
                      icon="download"
                      variant={m.recommended ? "primary" : "default"}
                      disabled={!d.ollama.running}
                      busy={asking === m.name}
                      onClick={() => void pull(m.name, m.size_gb)}
                    >
                      Baixar
                    </Button>
                  )}
                </div>
              );
            })}
          </div>
          {d.ollama.installed.length > 0 && (
            <p className="small muted">
              Instalados no Ollama: {d.ollama.installed.map((m) => `${m.name} (${m.size_gb} GB)`).join(", ")}. Para fixar um modelo, use
              Chaves e integrações → Inteligência artificial.
            </p>
          )}
        </div>
      </Panel>
    </div>
  );
}
