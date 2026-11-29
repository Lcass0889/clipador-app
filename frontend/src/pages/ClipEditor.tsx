// Editor do corte: prévia à esquerda, controles em abas à direita. Tudo edita o `plan` e salva com PATCH.
import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, media, type Clip, type ClipFull, type Plan, type Signals } from "../api";
import { ClipAiTextsDialog } from "../components/AiTools";
import { useConfirm, useToast } from "../components/Feedback";
import { PublishDialog } from "../components/publication";
import { ClipBadges, PlatformName, PubStatusBadge } from "../components/status";
import { Dialog } from "../components/Dialog";
import { Button, ButtonLink, Checkbox, Empty, IconButton, Kbd, LoadError, Loading, Notice, PageHeader, Panel, Tabs } from "../components/ui";
import { isDesktop } from "../desktop";
import { approvedMessage, fmtDayTime, sameJson } from "../format";
import { guardedNavigate, setNavGuard } from "../hooks/navGuard";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";
import { AudioTab } from "./editor/AudioTab";
import { CaptionsTab } from "./editor/CaptionsTab";
import { CutTab } from "./editor/CutTab";
import { buildPatch, isHorizontal, isModified, makeDraft, rangeProblem, rebase, type Draft } from "./editor/draft";
import { EffectsTab } from "./editor/EffectsTab";
import { FramingTab } from "./editor/FramingTab";
import { MetaTab } from "./editor/MetaTab";
import { Preview } from "./editor/Preview";
import { ReferencesTab } from "./editor/ReferencesTab";
import { VariantDialog } from "./editor/VariantDialog";

type TabId = "corte" | "enquadramento" | "legendas" | "efeitos" | "audio" | "textos" | "referencias";

// Rótulos curtos para as sete abas caberem na largura do painel; `name` é o nome completo (dica do botão,
// rótulo do painel da aba e título interno). Ctrl+1…7 abre cada aba.
const TAB_LIST: { id: TabId; label: string; name: string }[] = [
  { id: "corte", label: "Corte", name: "Corte" },
  { id: "enquadramento", label: "Enquadramento", name: "Enquadramento" },
  { id: "legendas", label: "Legendas", name: "Legendas" },
  { id: "efeitos", label: "Efeitos", name: "Textos e efeitos" },
  { id: "audio", label: "Áudio e marca", name: "Áudio e marca" },
  { id: "textos", label: "Por plataforma", name: "Textos por plataforma" },
  { id: "referencias", label: "Referências", name: "Referências usadas" },
];
const TABS = TAB_LIST.map((t, i) => ({ id: t.id, label: t.label, name: t.name, title: `${t.name} (Ctrl+${i + 1})` }));

const AUTO_NEXT_KEY = "clipador.editor.autoNext";
function readAutoNext(): boolean {
  try {
    return window.localStorage.getItem(AUTO_NEXT_KEY) === "1";
  } catch {
    return false;
  }
}
function writeAutoNext(on: boolean) {
  try {
    window.localStorage.setItem(AUTO_NEXT_KEY, on ? "1" : "0");
  } catch {
    // sem armazenamento a escolha vale só enquanto a tela estiver aberta
  }
}

/** Alvos em que as teclas pertencem ao campo (digitação, listas, conteúdo editável). */
const TYPING_TARGET = 'input, textarea, select, [contenteditable]:not([contenteditable="false"])';
/** Alvos em que o Espaço já tem função própria (botões, links, abas, alças da linha do tempo, players). */
const SPACE_TARGET = 'button, a[href], summary, video, audio, [role="tab"], [role="slider"], [role="button"], [role="checkbox"], [role="switch"]';

const SHORTCUTS: { keys: string[][]; label: string }[] = [
  { keys: [["Ctrl", "S"]], label: "Salvar as alterações" },
  { keys: [["Ctrl", "Enter"]], label: "Renderizar (salva antes, se preciso)" },
  { keys: [["A"]], label: "Aprovar o corte" },
  { keys: [["R"]], label: "Rejeitar o corte (pede confirmação)" },
  { keys: [["Alt", "←"], ["Alt", "→"]], label: "Corte anterior / próximo corte do vídeo" },
  { keys: [["Espaço"]], label: "Tocar ou pausar a prévia" },
  { keys: [["I"], ["O"]], label: "Marcar início / fim no ponto do vídeo original (aba Corte)" },
  { keys: [["Ctrl", "1…7"]], label: "Trocar de aba" },
];

function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog
      title="Atalhos do teclado"
      size="sm"
      onClose={onClose}
      footer={
        <Button variant="primary" onClick={onClose}>
          Fechar
        </Button>
      }
    >
      <div className="stack">
        <dl className="kv shortcut-list">
          {SHORTCUTS.map((s) => (
            <div key={s.label} className="shortcut-row">
              <dt>
                {s.keys.map((combo, i) => (
                  <span key={i} className="shortcut-combo">
                    {i > 0 && <span className="muted"> / </span>}
                    {combo.map((k, j) => (
                      <span key={k}>
                        {j > 0 && <span className="shortcut-plus">+</span>}
                        <Kbd>{k}</Kbd>
                      </span>
                    ))}
                  </span>
                ))}
              </dt>
              <dd>{s.label}</dd>
            </div>
          ))}
        </dl>
        <p className="small muted">Os atalhos de uma letra não funcionam enquanto você digita num campo. Ctrl+S funciona em qualquer lugar do editor.</p>
      </div>
    </Dialog>
  );
}

const isRendering = (c: ClipFull) => c.status === "rendering" || c.job?.status === "queued" || c.job?.status === "running";

export function ClipEditorPage() {
  const id = Number(useParams().id);
  const navigate = useNavigate();
  const toast = useToast();
  const confirm = useConfirm();
  const busy = useBusy();
  // A aba fica no endereço (?aba=legendas) para sobreviver a recarregar e a voltar/avançar; "corte" é o
  // padrão e não leva parâmetro. Valores desconhecidos são ignorados.
  const [searchParams, setSearchParams] = useSearchParams();
  const tabParam = searchParams.get("aba");
  const activeTab = TABS.find((t) => t.id === tabParam) ?? TABS[0];
  const tab = activeTab.id;
  const setTab = useCallback(
    (next: TabId) => {
      setSearchParams(
        (prev) => {
          const params = new URLSearchParams(prev);
          if (next === "corte") params.delete("aba");
          else params.set("aba", next);
          return params;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  // A barra de ações pode quebrar em duas linhas: a altura real vai para --editor-bar-h, que posiciona a
  // prévia e as abas fixas logo abaixo dela. A barra só monta depois do carregamento, por isso o ref é de callback.
  const pageRef = useRef<HTMLDivElement>(null);
  const barObserver = useRef<ResizeObserver | null>(null);
  const barRef = useCallback((bar: HTMLDivElement | null) => {
    barObserver.current?.disconnect();
    barObserver.current = null;
    if (!bar) return;
    // o ref do filho é ligado antes do ref do pai: na primeira medida a raiz ainda vem do próprio DOM
    const write = () => (pageRef.current ?? bar.parentElement)?.style.setProperty("--editor-bar-h", `${bar.offsetHeight}px`);
    write();
    if (typeof ResizeObserver === "undefined") return;
    barObserver.current = new ResizeObserver(write);
    barObserver.current.observe(bar);
  }, []);
  const [base, setBase] = useState<Draft | null>(null);
  const [draft, setDraftState] = useState<Draft | null>(null);
  const baseRef = useRef<Draft | null>(null);
  const draftRef = useRef<Draft | null>(null);
  const resetNext = useRef(false);
  // PATCHes de salvar em andamento (pode haver mais de um: "Salvar" e "Salvar e renderizar" não se bloqueiam).
  // Enquanto houver algum, o rascunho não aceita edição: a resposta do servidor substitui o rascunho inteiro.
  const savingRef = useRef(0);
  const [saving, setSaving] = useState(false);
  const autoCrop = useRef<Plan["crop"] | null>(null);
  const [keepWordsChoice, setKeepWordsChoice] = useState<boolean | null>(null);
  const [reframePending, setReframePending] = useState(false);
  const [signals, setSignals] = useState<Signals | null>(null);
  const [variantOpen, setVariantOpen] = useState(false);
  const [aiOpen, setAiOpen] = useState(false);
  const [publishOpen, setPublishOpen] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
  const [autoNext, setAutoNextState] = useState(readAutoNext);
  const setAutoNext = (on: boolean) => {
    setAutoNextState(on);
    writeAutoNext(on);
  };

  const poll = usePolling(() => api.clip(id), [id], { active: isRendering });
  const pubs = usePolling(() => api.publications({ clip_id: id }), [id], { active: (list) => list.some((p) => p.status === "queued" || p.status === "publishing") });
  const clip = poll.data;

  // A aba não precisa ser zerada aqui: os links para outro corte não levam ?aba, então ele abre em "Corte".
  useEffect(() => {
    autoCrop.current = null;
    setKeepWordsChoice(null);
    setReframePending(false);
  }, [id]);

  // Mantém o rascunho alinhado com o servidor sem apagar o que ainda não foi salvo.
  useEffect(() => {
    if (!clip) {
      baseRef.current = null;
      draftRef.current = null;
      setBase(null);
      setDraftState(null);
      return;
    }
    const next = makeDraft(clip);
    const prevBase = baseRef.current;
    const prevDraft = draftRef.current;
    if (!resetNext.current && prevBase && sameJson(next, prevBase)) return;
    const merged = !resetNext.current && prevBase && prevDraft ? rebase(prevDraft, prevBase, next) : next;
    resetNext.current = false;
    // os pontos automáticos guardados só valem para o mesmo trecho
    if (prevBase && (prevBase.start !== next.start || prevBase.end !== next.end)) autoCrop.current = null;
    baseRef.current = next;
    draftRef.current = merged;
    setBase(next);
    setDraftState(merged);
    if (!next.plan.crop_manual && next.plan.crop) autoCrop.current = next.plan.crop;
  }, [clip]);

  const videoId = clip?.video_id;
  // Fila de revisão: os cortes do mesmo vídeo, na mesma ordem da grade da página do vídeo (mesma chamada).
  const queue = usePolling(() => (videoId != null ? api.clips({ video_id: videoId }) : Promise.resolve([] as Clip[])), [videoId], { enabled: videoId != null });
  useEffect(() => {
    setSignals(null);
    if (!videoId) return;
    let cancelled = false;
    api.signals(videoId, 4000).then(
      (s) => !cancelled && setSignals(s),
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, [videoId]);

  // Do envio do PATCH até o rascunho ser trocado pela resposta do servidor (resetNext) nada novo entra:
  // o que fosse aceito nesse intervalo seria descartado sem aviso, junto com o aviso de "Alterações salvas.".
  const setDraft = useCallback((changes: Partial<Draft>) => {
    const d = draftRef.current;
    if (!d || savingRef.current > 0 || resetNext.current) return;
    draftRef.current = { ...d, ...changes };
    setDraftState(draftRef.current);
  }, []);
  const setPlan = useCallback((changes: Partial<Plan>) => {
    const d = draftRef.current;
    if (!d || savingRef.current > 0 || resetNext.current) return;
    draftRef.current = { ...d, plan: { ...d.plan, ...changes } };
    setDraftState(draftRef.current);
  }, []);

  const modified = !!draft && !!base && isModified(draft, base);

  // Avisos antes de perder alterações: ao fechar a aba, ao clicar em links do painel e quando o programa
  // pede outra rota (bandeja, notificação do Windows).
  useEffect(() => {
    if (!modified) return;
    const leave = { title: "Sair sem salvar?", message: "As alterações deste corte ainda não foram salvas e serão perdidas.", confirmLabel: "Sair sem salvar", danger: true };
    const onUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const onClick = (e: MouseEvent) => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      const a = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || a.hasAttribute("download") || a.origin !== window.location.origin) return;
      if (a.pathname === window.location.pathname || a.pathname.startsWith("/api/")) return;
      e.preventDefault();
      e.stopPropagation();
      void confirm(leave).then((ok) => ok && navigate(a.pathname + a.search));
    };
    // no app desktop o aviso do navegador não existe: o evento só impediria a janela de fechar, sem explicar
    if (!isDesktop) window.addEventListener("beforeunload", onUnload);
    document.addEventListener("click", onClick, true);
    const dropGuard = setNavGuard((proceed) => void confirm(leave).then((ok) => ok && proceed()));
    return () => {
      window.removeEventListener("beforeunload", onUnload);
      document.removeEventListener("click", onClick, true);
      dropGuard();
    };
  }, [modified, confirm, navigate]);

  // Atalhos do editor. As ações vêm de `keysRef`, preenchido a cada renderização com o estado atual.
  const keysRef = useRef<Record<string, (() => void) | undefined> | null>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const k = keysRef.current;
      if (!k || e.defaultPrevented || e.isComposing || document.body.classList.contains("has-dialog")) return;
      const target = e.target instanceof Element ? e.target : null;
      const typing = !!target?.closest(TYPING_TARGET);
      const key = e.key;
      const lower = key.length === 1 ? key.toLowerCase() : key;
      let action: (() => void) | undefined;
      let handled = false;
      if (e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && lower === "s") {
        // Ctrl+S vale também dentro dos campos: é o jeito comum de salvar enquanto se edita
        handled = true;
        action = k.save;
      } else if (typing) {
        return;
      } else if (e.ctrlKey && !e.altKey && !e.metaKey && key === "Enter") {
        handled = true;
        action = k.render;
      } else if (e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey && /^[1-7]$/.test(key)) {
        handled = true;
        action = k[`tab${key}`];
      } else if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && (key === "ArrowLeft" || key === "ArrowRight")) {
        handled = true;
        action = key === "ArrowLeft" ? k.prev : k.next;
      } else if (!e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey) {
        if (lower === "a") action = k.approve;
        else if (lower === "r") action = k.reject;
        else if (lower === "i") action = k.markIn;
        else if (lower === "o") action = k.markOut;
        else if (key === " " && !target?.closest(SPACE_TARGET)) action = k.playPause;
        handled = action != null;
      }
      if (!handled) return;
      e.preventDefault();
      // tecla segurada não repete a ação (aprovar, rejeitar, trocar de corte)
      if (!e.repeat) action?.();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  if (!clip || !draft || !base) {
    keysRef.current = null;
    if (poll.errorStatus === 404) {
      return (
        <Empty title="Este corte não existe" action={<ButtonLink to="/biblioteca" variant="primary">Ir para a Biblioteca</ButtonLink>}>
          Ele pode ter sido apagado junto com o vídeo de origem. Os cortes que existem estão na Biblioteca.
        </Empty>
      );
    }
    return poll.error ? <LoadError message={poll.error} onRetry={poll.reload} /> : <Loading />;
  }

  const rendering = isRendering(clip);
  const horizontal = isHorizontal(clip);
  const problem = rangeProblem(draft, clip.video?.duration, horizontal);
  const wordsEdited = !sameJson(draft.plan.words, base.plan.words);
  const keepWords = keepWordsChoice ?? wordsEdited;
  const renderedOk = clip.status === "rendered" && clip.has_output && !clip.dirty && !modified;
  // sem o arquivo original não há o que renderizar (o que já foi renderizado continua disponível)
  const sourceMissing = clip.video ? clip.video.has_file === false : true;
  const noSourceHint = sourceMissing ? "O arquivo original não está mais disponível neste computador." : undefined;

  const applySaved = (saved: Clip & { plan: Plan }) => {
    resetNext.current = true;
    poll.setData((prev) => (prev ? { ...prev, ...saved } : prev));
    setKeepWordsChoice(null);
    setReframePending(false);
    void poll.reload();
  };

  /** Envia só o que mudou. Devolve true se algo foi salvo; erros sobem para quem chamou. */
  const persist = async (opts: { resync?: boolean } = {}): Promise<boolean> => {
    const d = draftRef.current;
    const b = baseRef.current;
    if (!d || !b) return false;
    // "Voltar ao automático" vai no mesmo PATCH: crop_manual (ou layout_manual) = false, sem `crop` (ou `layout`),
    // e o servidor recalcula o enquadramento na hora.
    const patch = buildPatch(d, b, { keepWords, resync: opts.resync });
    if (!patch) return false;
    // o que foi enviado é `d`: o rascunho e o painel das abas ficam travados até a resposta chegar
    savingRef.current += 1;
    setSaving(true);
    try {
      applySaved(await api.patchClip(id, patch));
    } finally {
      savingRef.current -= 1;
      setSaving(savingRef.current > 0);
    }
    return true;
  };

  const reload = () => {
    void poll.reload();
    void pubs.reload();
  };
  const save = () => busy.run("save", () => persist(), (sent) => (sent ? "Alterações salvas." : "Nada para salvar."));
  const render = (refreshMeta = false) =>
    busy
      .run(
        refreshMeta ? "regen" : "render",
        async () => {
          await persist();
          await api.renderClip(id, refreshMeta);
        },
        "Render colocado na fila.",
      )
      .then(reload);
  const resync = async () => {
    const ok = await confirm({
      title: "Ressincronizar legendas",
      message: "As palavras atuais são substituídas pelas da transcrição original deste trecho. Correções de texto feitas nas palavras são perdidas. As outras alterações pendentes são salvas junto.",
      confirmLabel: "Ressincronizar",
    });
    if (ok) void busy.run("resync", () => persist({ resync: true }), "Legendas ressincronizadas com a transcrição.");
  };
  const regenerate = async () => {
    const ok = await confirm({
      title: "Gerar textos de novo",
      message: "O corte é renderizado outra vez e os títulos, descrições e hashtags atuais são substituídos por novas sugestões.",
      confirmLabel: "Gerar de novo",
    });
    if (ok) void render(true);
  };
  // Fila de revisão (cortes do mesmo vídeo, na ordem da grade) e o próximo pendente depois deste.
  const queueList = queue.data ?? [];
  const queueIndex = queueList.findIndex((c) => c.id === id);
  const prevClip = queueIndex > 0 ? queueList[queueIndex - 1] : null;
  const nextClip = queueIndex >= 0 && queueIndex < queueList.length - 1 ? queueList[queueIndex + 1] : null;
  const goToClip = (target: Clip | null) => {
    if (target) guardedNavigate(() => navigate(`/clips/${target.id}`));
  };
  const nextPending = (): Clip | null => {
    const ordered = queueIndex >= 0 ? [...queueList.slice(queueIndex + 1), ...queueList.slice(0, queueIndex)] : queueList.filter((c) => c.id !== id);
    const pending = ordered.filter((c) => c.approval === "pending" && c.status !== "failed");
    return pending.find((c) => c.status === "rendered") ?? pending[0] ?? null;
  };
  const afterDecision = (done: unknown) => {
    if (!done) return reload();
    const target = autoNext ? nextPending() : null;
    if (target) goToClip(target);
    else reload();
    void queue.reload();
  };

  const approve = () =>
    busy
      .run("approve", () => api.approveClip(id), approvedMessage)
      .then(afterDecision);
  const reject = async () => {
    const ok = await confirm({
      title: "Rejeitar corte",
      message: "O corte fica marcado como rejeitado e as publicações dele que estiverem agendadas ou aguardando aprovação são canceladas.",
      confirmLabel: "Rejeitar",
      danger: true,
    });
    if (ok) void busy.run("reject", () => api.rejectClip(id), "Corte rejeitado.").then(afterDecision);
  };
  const remove = async () => {
    const ok = await confirm({
      title: "Excluir corte",
      message: "O corte, o arquivo renderizado e as publicações agendadas dele são apagados. O que já foi publicado continua nas plataformas.",
      confirmLabel: "Excluir corte",
      danger: true,
    });
    if (!ok) return;
    const done = await busy.run("delete", () => api.deleteClip(id), "Corte excluído.");
    if (done) navigate(`/videos/${clip.video_id}`);
  };
  const cancelRender = () => busy.run("cancel", () => api.cancelClip(id), "Cancelamento do render pedido.").then(reload);
  const backToAutoCrop = () => {
    if (autoCrop.current) {
      // os pontos automáticos deste trecho ainda estão na memória: voltam sem depender do servidor
      setPlan({ crop: autoCrop.current, crop_manual: base.plan.crop_manual ? false : base.plan.crop_manual });
      setReframePending(false);
    } else {
      // `crop` volta ao que está salvo para não entrar no PATCH: só crop_manual = false faz o servidor recalcular
      setPlan({ crop: base.plan.crop, crop_manual: false });
      setReframePending(true);
    }
  };

  const tabProps = { clip, draft, base, setPlan, setDraft };
  const notReadyHint = modified ? "Salve e renderize as alterações antes." : clip.dirty ? "Renderize as últimas alterações antes." : clip.status !== "rendered" ? "Renderize o corte antes." : undefined;

  // Exatamente um botão principal na barra, conforme a próxima etapa do corte (só muda a aparência).
  const needsRender = (clip.dirty || !clip.has_output) && !sourceMissing;
  const primary: "save" | "render" | "approve" | "publish" | null = modified
    ? "save"
    : needsRender
      ? "render"
      : renderedOk && clip.approval === "pending"
        ? "approve"
        : clip.approval === "approved"
          ? "publish"
          : null;
  const copyPostText = async () => {
    const yt = clip?.meta?.youtube ?? {};
    const tags = (yt.hashtags ?? clip?.meta?.tiktok?.hashtags ?? []).map((t) => (t.startsWith("#") ? t : `#${t}`)).join(" ");
    const text = [yt.title || clip?.title || "", yt.description || clip?.meta?.tiktok?.caption || "", tags].filter(Boolean).join("\n\n");
    try {
      await navigator.clipboard.writeText(text);
      toast.ok("Texto copiado. É só colar na hora de postar.");
    } catch {
      toast.error("Não consegui copiar o texto.");
    }
  };
  const variantFor = (action: NonNullable<typeof primary>) => (primary === action ? "primary" : "default");

  const canSave = modified && problem == null && !busy.is("save");
  const canRender = !rendering && problem == null && !sourceMissing && !busy.is("render");
  const canApprove = renderedOk && clip.approval !== "approved" && !busy.is("approve");
  const canReject = clip.approval !== "rejected" && !busy.is("reject");
  const clickIn = (name: string) => pageRef.current?.querySelector<HTMLButtonElement>(`[data-shortcut="${name}"]:not(:disabled)`)?.click();
  keysRef.current = {
    save: canSave ? () => void save() : undefined,
    render: canRender ? () => void render() : undefined,
    approve: canApprove ? () => void approve() : undefined,
    reject: canReject ? () => void reject() : undefined,
    prev: prevClip ? () => goToClip(prevClip) : undefined,
    next: nextClip ? () => goToClip(nextClip) : undefined,
    markIn: tab === "corte" ? () => clickIn("mark-in") : undefined,
    markOut: tab === "corte" ? () => clickIn("mark-out") : undefined,
    playPause: () => {
      const v = pageRef.current?.querySelector<HTMLVideoElement>(".player-stage video");
      if (!v) return;
      if (v.paused) void v.play().catch(() => undefined);
      else v.pause();
    },
    ...Object.fromEntries(TABS.map((t, i) => [`tab${i + 1}`, () => setTab(t.id)])),
  };

  // uma única região de status, para o leitor de tela anunciar cada troca de estado do rascunho
  const saveState = (
    <span className={`save-state ${modified && !saving ? "is-dirty" : ""}`} role="status">
      {saving ? <span className="spinner" aria-hidden="true" /> : modified ? <span className="save-dot" aria-hidden="true" /> : null}
      {saving ? "Salvando…" : modified ? "Alterações não salvas" : "Salvo"}
    </span>
  );
  const queueNav =
    queueIndex >= 0 && queueList.length > 1 ? (
      <nav className="queue-nav" aria-label="Cortes deste vídeo">
        <IconButton icon="chevron-left" size="sm" label="Corte anterior (Alt+←)" disabled={!prevClip} onClick={() => goToClip(prevClip)} />
        <span className="queue-pos mono" aria-live="polite">
          {queueIndex + 1} de {queueList.length}
        </span>
        <IconButton icon="chevron-right" size="sm" label="Próximo corte (Alt+→)" disabled={!nextClip} onClick={() => goToClip(nextClip)} />
      </nav>
    ) : null;
  const headTitle = draft.title || `Corte ${clip.id}`;

  return (
    <div className="editor-page" ref={pageRef}>
      <PageHeader
        compact
        back={{ to: `/videos/${clip.video_id}`, label: clip.video?.title ?? "Vídeo" }}
        title={<span title={headTitle}>{headTitle}</span>}
        meta={
          <>
            {queueNav}
            <span className="editor-badges">
              <ClipBadges clip={clip} />
            </span>
          </>
        }
        description={`${clip.kind_label}, perfil ${clip.profile_name}`}
        actions={
          queueList.length > 1 ? (
            <span className="auto-next">
              <Checkbox label="Abrir o próximo pendente depois de decidir" checked={autoNext} onChange={setAutoNext} />
            </span>
          ) : undefined
        }
      />

      <div className="editor-bar" ref={barRef} role="toolbar" aria-label="Ações do corte">
        {saveState}
        <Button
          variant={variantFor("save")}
          icon="save"
          busy={busy.is("save")}
          disabled={!modified || problem != null}
          onClick={save}
          title={problem ?? "Salvar (Ctrl+S)"}
        >
          Salvar
        </Button>
        <Button
          variant={variantFor("render")}
          icon="play"
          busy={busy.is("render")}
          disabled={rendering || problem != null || sourceMissing}
          onClick={() => render()}
          title={noSourceHint ?? `${modified ? "Salvar e renderizar" : "Renderizar"} (Ctrl+Enter)`}
        >
          {modified ? "Salvar e renderizar" : "Renderizar"}
        </Button>
        <span className="editor-bar-sep" aria-hidden="true" />
        <div className="btn-group btn-pair" role="group" aria-label="Decisão sobre o corte">
          <Button
            variant={variantFor("approve")}
            icon="check"
            busy={busy.is("approve")}
            disabled={!renderedOk || clip.approval === "approved"}
            onClick={approve}
            title={clip.approval === "approved" ? "Este corte já está aprovado." : (notReadyHint ?? "Aprovar: entra na fila e posta sozinho nas contas conectadas (A)")}
          >
            Aprovar
          </Button>
          <Button icon="x" busy={busy.is("reject")} disabled={clip.approval === "rejected"} onClick={reject} title={clip.approval === "rejected" ? "Este corte já está rejeitado." : "Rejeitar (R)"}>
            Rejeitar
          </Button>
        </div>
        <span className="editor-bar-sep" aria-hidden="true" />
        {/* Aprovar posta sozinho nas contas conectadas; o vídeo e o texto continuam à mão para postar em outro lugar. */}
        {renderedOk ? (
          <ButtonLink href={media.clipDownload(clip.id)} download variant={variantFor("publish")} icon="download" title="Salva o vídeo pronto no seu computador">
            Salvar vídeo
          </ButtonLink>
        ) : (
          <Button variant={variantFor("publish")} icon="download" disabled title={notReadyHint}>
            Salvar vídeo
          </Button>
        )}
        <Button icon="copy" disabled={!clip.title && !clip.meta?.youtube?.title} onClick={() => void copyPostText()} title="Copia título, descrição e hashtags para colar na hora de postar">
          Copiar texto
        </Button>
        <Button
          icon="layers"
          disabled={modified || horizontal}
          onClick={() => setVariantOpen(true)}
          title={horizontal ? "Variações existem só para os cortes verticais." : modified ? "Salve as alterações antes de criar uma variação." : undefined}
        >
          Criar variação
        </Button>
        <Button
          icon="spark"
          disabled={modified || clip.approval === "approved"}
          onClick={() => setAiOpen(true)}
          title={
            clip.approval === "approved"
              ? "A IA não mexe em cortes aprovados."
              : modified
                ? "Salve as alterações antes de refazer os textos com IA."
                : "Título, gancho, descrição e hashtags escritos de novo pela IA (mostra o custo antes)."
          }
        >
          Refazer com IA
        </Button>
        <span className="editor-bar-grow" />
        <IconButton icon="keyboard" label="Atalhos do teclado" onClick={() => setKeysOpen(true)} />
        <Button variant="danger" icon="trash" busy={busy.is("delete")} onClick={remove}>
          Excluir
        </Button>
      </div>

      {sourceMissing && (
        <Notice tone="warn" title="O arquivo original não está mais disponível">
          O vídeo de origem foi movido ou apagado deste computador. O que já foi renderizado continua aqui para baixar e publicar, e os textos podem ser editados, mas
          não dá para renderizar o corte de novo.
        </Notice>
      )}

      <div className={`editor ${horizontal ? "is-wide" : ""}`}>
        <aside className="editor-side">
          <Preview
            clip={clip}
            draft={draft}
            modified={modified}
            rendering={rendering}
            busyRender={busy.is("render")}
            busyCancel={busy.is("cancel")}
            renderBlocked={noSourceHint}
            horizontal={horizontal}
            onRender={() => render()}
            onCancel={cancelRender}
          />

          {clip.has_output && (
            <Panel title="Baixar">
              <div className="row">
                <ButtonLink href={media.clipDownload(clip.id)} download size="sm" icon="download">
                  Vídeo MP4
                </ButtonLink>
                {clip.has_cover && (
                  <ButtonLink href={media.coverDownload(clip.id)} download size="sm" icon="image">
                    Capa
                  </ButtonLink>
                )}
                <ButtonLink href={media.clipSrt(clip.id)} download size="sm" icon="captions">
                  Legendas SRT
                </ButtonLink>
              </div>
              {clip.dirty && <p className="small text-warn">Estes arquivos são do render anterior.</p>}
            </Panel>
          )}

          {clip.variants.length > 0 && (
            <Panel title="Outras versões deste corte">
              <ul className="list">
                {clip.variants.map((v) => (
                  <li key={v.id} className="stack-sm">
                    <Link to={`/clips/${v.id}`} className="card-title">
                      {v.variant_of == null ? "Versão original" : v.variant_label || `Variação ${v.id}`}
                    </Link>
                    <ClipBadges clip={v} />
                  </li>
                ))}
              </ul>
            </Panel>
          )}

          {(pubs.data?.length ?? 0) > 0 && (
            <Panel title="Publicações deste corte" actions={<Link to="/publicacoes" className="small">Ver histórico</Link>}>
              <ul className="list">
                {pubs.data!.map((p) => (
                  <li key={p.id} className="stack-sm">
                    <div className="row-between">
                      <PlatformName platform={p.platform} name={p.account_label || p.platform_name} />
                      <span className="small muted mono">{fmtDayTime(p.published_at ?? p.scheduled_at)}</span>
                    </div>
                    <div>
                      <PubStatusBadge status={p.status} />
                    </div>
                    {p.external_url && (
                      <a href={p.external_url} target="_blank" rel="noreferrer" className="small break">
                        {p.external_url}
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            </Panel>
          )}
        </aside>

        <section className="editor-main panel panel-flush">
          <Tabs label="Controles do corte" value={tab} onChange={setTab} tabs={TABS} />
          {/* Salvando: o painel fica inerte (as abas continuam trocando). `inert` vai por spread porque os tipos
              do React 18 não têm essa propriedade; o valor "" é o que o React 18 grava como atributo. */}
          <div className="editor-tab" role="tabpanel" aria-label={activeTab.name} aria-busy={saving || undefined} {...(saving ? { inert: "" } : {})}>
            {tab === "corte" && <CutTab {...tabProps} signals={signals} keepWords={keepWords} onKeepWords={setKeepWordsChoice} />}
            {tab === "enquadramento" && <FramingTab {...tabProps} onAutoCrop={backToAutoCrop} reframePending={reframePending} />}
            {tab === "legendas" && <CaptionsTab {...tabProps} onResync={resync} busyResync={busy.is("resync")} />}
            {tab === "efeitos" && <EffectsTab {...tabProps} />}
            {tab === "audio" && <AudioTab {...tabProps} />}
            {tab === "textos" && <MetaTab {...tabProps} onRegenerate={regenerate} busyRegenerate={busy.is("regen")} rendering={rendering} />}
            {tab === "referencias" && <ReferencesTab {...tabProps} />}
          </div>
        </section>
      </div>

      {variantOpen && (
        <VariantDialog
          clip={clip}
          onClose={() => setVariantOpen(false)}
          onCreated={(created) => {
            setVariantOpen(false);
            toast.ok("Variação criada. O render já está na fila.");
            navigate(`/clips/${created.id}`);
          }}
        />
      )}
      {aiOpen && (
        <ClipAiTextsDialog
          clipId={clip.id}
          onClose={() => setAiOpen(false)}
          onDone={(r) => {
            applySaved(r.clip);
            const what = r.changed.length > 0 ? `Refeito com IA: ${Array.from(new Set(r.changed)).join(", ")}.` : "A IA não mudou nenhum texto.";
            toast.ok(`${what}${r.needs_render ? " Renderize de novo para aplicar o gancho." : ""}`);
            if (r.notes.length > 0) toast.info(r.notes.join(" "));
          }}
        />
      )}
      {keysOpen && <ShortcutsDialog onClose={() => setKeysOpen(false)} />}
      {publishOpen && (
        <PublishDialog
          clip={clip}
          onClose={() => setPublishOpen(false)}
          onCreated={() => {
            setPublishOpen(false);
            reload();
          }}
        />
      )}
    </div>
  );
}
