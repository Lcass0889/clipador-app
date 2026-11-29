// Configurações > "Programa": só existe no app desktop. Fala com o processo principal por window.clipador
// (pasta de dados, porta, início com o Windows, bandeja, reinício do motor e pacote de aceleração NVIDIA).
import { useCallback, useEffect, useRef, useState } from "react";
import type { GpuInfo, Settings } from "../../api";
import { Dialog } from "../../components/Dialog";
import { useConfirm, useToast } from "../../components/Feedback";
import { Badge, Button, LoadError, Loading, Notice, NumberInput, Panel, Switch } from "../../components/ui";
import { desktop, desktopError, waitForBackend, type ClipadorDesktop, type DesktopState } from "../../desktop";

const PORT_MIN = 1024;
const PORT_MAX = 65535;
const LOG_LINES = 400;

type Restart = { phase: "picking" } | { phase: "restarting" } | { phase: "moved"; port: number } | { phase: "failed" };

// ---------------------------------------------------------------------------- aceleração NVIDIA
interface GpuProps {
  bridge: ClipadorDesktop;
  /** Bloco `gpu` de GET /api/settings (falta em motores antigos). */
  gpu: GpuInfo | undefined;
  state: DesktopState;
  refreshState: () => void;
  reloadSettings: () => Promise<void>;
  onRestart: () => void;
}

function GpuBlock({ bridge, gpu, state, refreshState, reloadSettings, onRestart }: GpuProps) {
  const [lines, setLines] = useState<string[]>([]);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);
  const [installing, setInstalling] = useState(false);
  const log = useRef<HTMLPreElement>(null);
  // instalação iniciada antes de esta tela abrir (o programa continua instalando em segundo plano)
  const elsewhere = state.gpu.installing && !installing;
  const wasElsewhere = useRef(false);

  useEffect(
    () =>
      bridge.onGpuProgress((line) => {
        const text = String(line ?? "").replace(/\s+$/, "");
        if (text) setLines((prev) => [...prev.slice(-(LOG_LINES - 1)), text]);
      }),
    [bridge],
  );
  useEffect(() => {
    const el = log.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines]);
  useEffect(() => {
    if (elsewhere) {
      wasElsewhere.current = true;
      const timer = window.setInterval(refreshState, 3000);
      return () => window.clearInterval(timer);
    }
    if (wasElsewhere.current) {
      wasElsewhere.current = false;
      void reloadSettings();
    }
  }, [elsewhere, refreshState, reloadSettings]);

  const install = async () => {
    setResult(null);
    setLines([]);
    setInstalling(true);
    try {
      const res = await bridge.installGpuPack();
      // o programa já reiniciou o motor: a situação da placa é lida de novo antes de mostrar o resultado,
      // para o aviso não pedir um reinício que já aconteceu
      if (res?.ok) await reloadSettings();
      setResult({ ok: !!res?.ok, message: res?.message || (res?.ok ? "Instalação concluída." : "A instalação falhou.") });
    } catch (e) {
      setResult({ ok: false, message: desktopError(e) });
    } finally {
      setInstalling(false);
      refreshState();
    }
  };

  const busy = installing || elsewhere;
  const hasCard = (gpu?.device_count ?? 0) > 0;
  const canInstall = !!gpu && hasCard && !gpu.cuda_libs;
  const needsRestart = canInstall && state.gpu.installed && !busy;

  return (
    <div className="stack-sm set-gpu">
      <div className="row-between">
        <h3>Aceleração por placa NVIDIA</h3>
        {gpu && <Badge tone={gpu.cuda_libs ? "neutral" : hasCard ? "warn" : "neutral"}>{gpu.cuda_libs ? "Ativa" : hasCard ? "Não instalada" : "Sem placa NVIDIA"}</Badge>}
      </div>
      {!gpu ? (
        <p className="muted">O motor em execução não informa a situação da placa de vídeo.</p>
      ) : (
        <>
          {gpu.detail && <p className="set-hint">{gpu.detail}</p>}
          <dl className="kv set-kv-end">
            <dt>Placas NVIDIA encontradas</dt>
            <dd className="mono">{gpu.device_count}</dd>
            <dt>Transcrição na placa (bibliotecas CUDA)</dt>
            <dd>{gpu.cuda_libs ? "Instaladas" : "Não instaladas"}</dd>
            <dt>Codificação de vídeo pela placa (NVENC)</dt>
            <dd>{gpu.nvenc ? "Disponível" : "Indisponível"}</dd>
            <dt>Pasta do pacote</dt>
            <dd className="mono set-kv-path" title={gpu.gpu_dir || state.gpu.dir || undefined}>
              {gpu.gpu_dir || state.gpu.dir || "não informada"}
            </dd>
          </dl>
        </>
      )}

      {needsRestart && !result && (
        <Notice
          tone="info"
          title="O pacote já está instalado"
          action={
            <Button size="sm" icon="refresh" onClick={onRestart}>
              Reiniciar o motor
            </Button>
          }
        >
          O motor ainda não carregou as bibliotecas. Reinicie o motor para ativar a transcrição na placa.
        </Notice>
      )}
      {canInstall && !busy && (
        <div className="row">
          <Button variant={state.gpu.installed ? "default" : "primary"} icon="download" onClick={install}>
            {state.gpu.installed ? "Instalar de novo (cerca de 2 GB)" : "Instalar aceleração (cerca de 2 GB)"}
          </Button>
          <span className="small muted">Acelera a transcrição. Sem o pacote ela roda no processador, mais devagar.</span>
        </div>
      )}
      {busy && <Loading label="Instalando a aceleração. O download é grande e pode levar vários minutos; você pode continuar usando o Clipador." />}
      {lines.length > 0 && (
        <pre ref={log} className="set-log" tabIndex={0} role="log" aria-label="Andamento da instalação">
          {lines.join("\n")}
        </pre>
      )}
      {result && (
        <Notice
          tone={result.ok ? "ok" : "danger"}
          title={result.ok ? "Aceleração instalada" : "A instalação não foi concluída"}
          action={
            result.ok && gpu && !gpu.cuda_libs ? (
              <Button size="sm" icon="refresh" onClick={onRestart}>
                Reiniciar o motor
              </Button>
            ) : undefined
          }
        >
          {result.message}
          {result.ok && gpu && !gpu.cuda_libs && " Reinicie o motor para começar a usar."}
        </Notice>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- seção
interface Props {
  settings: Settings | null;
  /** Busca GET /api/settings de novo (o bloco `gpu` muda depois de instalar a aceleração). */
  reloadSettings: () => Promise<void>;
}

export function ProgramSection({ settings, reloadSettings }: Props) {
  const bridge = desktop;
  const toast = useToast();
  const confirm = useConfirm();
  const [state, setState] = useState<DesktopState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [restart, setRestart] = useState<Restart | null>(null);
  const [port, setPort] = useState<number | null>(null);

  const load = useCallback(() => {
    if (!bridge) return;
    setError(null);
    bridge.getState().then(
      (s) => {
        setState(s);
        setPort((current) => current ?? s.port);
      },
      (e) => setError(desktopError(e)),
    );
  }, [bridge]);
  useEffect(load, [load]);

  if (!bridge) return null;

  const run = async <T,>(key: string, fn: () => Promise<T>): Promise<T | undefined> => {
    setPending(key);
    try {
      return await fn();
    } catch (e) {
      toast.error(desktopError(e));
      return undefined;
    } finally {
      setPending(null);
    }
  };
  const toggle = async (key: string, fn: (enabled: boolean) => Promise<DesktopState>, enabled: boolean, done: string) => {
    const next = await run(key, () => fn(enabled));
    if (next) {
      setState(next);
      toast.ok(done);
    }
  };
  const open = (kind: "data" | "logs") => void run(`open-${kind}`, () => bridge.openPath(kind));

  /** Depois de o programa reiniciar o motor: espera ele responder e recarrega o painel. */
  const finishRestart = async (newPort?: number) => {
    if (newPort != null && String(newPort) !== window.location.port) {
      // outra porta é outro endereço: quem leva a janela até lá é o próprio programa
      setRestart({ phase: "moved", port: newPort });
      return;
    }
    setRestart({ phase: "restarting" });
    if (await waitForBackend()) window.location.reload();
    else setRestart({ phase: "failed" });
  };
  const failRestart = (e: unknown) => {
    setRestart(null);
    toast.error(desktopError(e));
  };

  const changeDataDir = async () => {
    const ok = await confirm({
      title: "Trocar a pasta de dados",
      message: (
        <div className="stack-sm">
          <p>O motor do Clipador é reiniciado e passa a usar a pasta que você escolher. Tarefas em andamento são interrompidas.</p>
          <p>
            Nada é copiado nem apagado: vídeos, cortes, contas conectadas, chaves e o usuário de acesso <span className="strong">continuam na pasta antiga</span>. Se a
            pasta nova estiver vazia, o Clipador começa do zero nela.
          </p>
        </div>
      ),
      confirmLabel: "Escolher pasta…",
    });
    if (!ok) return;
    setRestart({ phase: "picking" });
    try {
      const res = await bridge.chooseDataDir();
      setState(res.state);
      if (!res.changed) return setRestart(null);
      await finishRestart();
    } catch (e) {
      failRestart(e);
    }
  };
  const applyPort = async () => {
    if (!state || port == null || port === state.port) return;
    const ok = await confirm({
      title: "Trocar a porta",
      message: (
        <div className="stack-sm">
          <p>
            O motor é reiniciado e o painel passa a abrir em <span className="strong num">http://localhost:{port}</span>.
          </p>
          <p>
            Os endereços de redirecionamento do OAuth cadastrados no YouTube, no Instagram e no TikTok usam a porta atual ({state.port}). Depois da troca, atualize cada
            um para a porta {port}, ou conectar contas deixa de funcionar.
          </p>
        </div>
      ),
      confirmLabel: "Trocar e reiniciar",
    });
    if (!ok) return;
    setRestart({ phase: "restarting" });
    try {
      const next = await bridge.setPort(port);
      setState(next);
      await finishRestart(next.port);
    } catch (e) {
      failRestart(e);
    }
  };
  const restartEngine = async () => {
    const ok = await confirm({
      title: "Reiniciar o motor",
      message: "O processamento, a fila e o agendador param por alguns segundos e voltam. As tarefas em andamento são retomadas pela fila.",
      confirmLabel: "Reiniciar",
    });
    if (!ok) return;
    setRestart({ phase: "restarting" });
    try {
      await bridge.restartBackend();
      await finishRestart();
    } catch (e) {
      failRestart(e);
    }
  };

  const portChanged = state != null && port != null && port !== state.port;
  const closable = restart?.phase === "moved" || restart?.phase === "failed";

  return (
    <Panel title="Programa" actions={<span className="small muted">Versão <span className="mono">{bridge.version}</span></span>}>
      {error && !state ? (
        <LoadError message={error} onRetry={load} />
      ) : !state ? (
        <Loading />
      ) : (
        <div className="stack">
          <div className="set-rows">
            <div className="set-row">
              <div className="set-row-text">
                <span className="set-row-title">Pasta de dados</span>
                <span className="set-path" title={state.dataDir}>
                  {state.dataDir}
                </span>
                <span className="set-hint">Vídeos, cortes, banco de dados, chaves e modelos de IA ficam aqui.</span>
              </div>
              <div className="set-row-actions">
                <Button size="sm" icon="folder" busy={pending === "open-data"} onClick={() => open("data")}>
                  Abrir pasta
                </Button>
                <Button size="sm" onClick={changeDataDir}>
                  Trocar pasta…
                </Button>
              </div>
            </div>
            <div className="set-row">
              <div className="set-row-text">
                <span className="set-row-title">Pasta de logs</span>
                <span className="set-path" title={state.logsDir}>
                  {state.logsDir}
                </span>
                <span className="set-hint">Registros do motor, úteis para entender uma falha.</span>
              </div>
              <div className="set-row-actions">
                <Button size="sm" icon="folder" busy={pending === "open-logs"} onClick={() => open("logs")}>
                  Abrir pasta
                </Button>
              </div>
            </div>
            <div className="set-row">
              <div className="set-row-text">
                <label className="set-row-title" htmlFor="set-porta">
                  Porta
                </label>
                <span className="set-hint">
                  Os endereços de redirecionamento do OAuth dependem dela (<span className="mono">http://localhost:{state.port}/api/oauth/…/callback</span>). Se trocar a porta,
                  atualize esses endereços no painel de cada plataforma.
                </span>
              </div>
              <div className="set-port">
                <NumberInput id="set-porta" className="mono" value={port} onChange={(v) => setPort(Math.round(v))} min={PORT_MIN} max={PORT_MAX} step={1} />
                <Button size="sm" disabled={!portChanged} onClick={applyPort}>
                  Aplicar
                </Button>
              </div>
            </div>
            <div className="set-row">
              <div className="set-row-text">
                <span className="set-row-title">Motor</span>
                <span className="set-hint">Reinicia o processamento, a fila e o agendador sem fechar o programa.</span>
              </div>
              <div className="set-row-actions">
                <Button size="sm" icon="refresh" onClick={restartEngine}>
                  Reiniciar o motor
                </Button>
              </div>
            </div>
            <div className="set-row set-switch-row">
              <Switch
                label="Iniciar com o Windows"
                hint="O Clipador abre sozinho quando você liga o computador, para não perder publicações agendadas."
                checked={state.autoStart}
                disabled={pending === "autostart"}
                onChange={(v) => toggle("autostart", (on) => bridge.setAutoStart(on), v, v ? "O Clipador vai iniciar com o Windows." : "O Clipador não inicia mais com o Windows.")}
              />
            </div>
            <div className="set-row set-switch-row">
              <Switch
                label="Manter em segundo plano ao fechar"
                hint="Fechar a janela deixa o Clipador na bandeja, processando e publicando nos horários marcados."
                checked={state.closeToTray}
                disabled={pending === "tray"}
                onChange={(v) => toggle("tray", (on) => bridge.setCloseToTray(on), v, v ? "Ao fechar a janela, o Clipador continua na bandeja." : "Fechar a janela agora encerra o Clipador.")}
              />
            </div>
          </div>

          <GpuBlock bridge={bridge} gpu={settings?.gpu} state={state} refreshState={load} reloadSettings={reloadSettings} onRestart={restartEngine} />
        </div>
      )}

      {restart && (
        <Dialog
          title={restart.phase === "picking" ? "Trocar a pasta de dados" : restart.phase === "failed" ? "O motor não respondeu" : restart.phase === "moved" ? "Porta trocada" : "Reiniciando o motor"}
          size="sm"
          locked={!closable}
          onClose={() => closable && setRestart(null)}
          footer={
            restart.phase === "failed" ? (
              <>
                <Button onClick={() => open("logs")}>Abrir pasta de logs</Button>
                <Button variant="primary" icon="refresh" onClick={() => window.location.reload()}>
                  Recarregar o painel
                </Button>
              </>
            ) : undefined
          }
        >
          {restart.phase === "picking" && <Loading label="Escolha a nova pasta na janela que abriu. Depois da escolha o motor é reiniciado." />}
          {restart.phase === "restarting" && <Loading label="Aguarde. O painel recarrega sozinho quando o motor voltar." />}
          {restart.phase === "moved" && (
            <p className="confirm-body">
              O motor agora usa a porta <span className="strong num">{restart.port}</span> e a janela recarrega sozinha no novo endereço. Se nada acontecer em alguns
              segundos, feche e abra o Clipador.
            </p>
          )}
          {restart.phase === "failed" && <p className="confirm-body">O motor não voltou a responder depois de um minuto e meio. Veja os registros na pasta de logs ou tente recarregar o painel.</p>}
        </Dialog>
      )}
    </Panel>
  );
}
