import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { api, type Job } from "../api";
import { desktop, desktopError, droppedPaths, isDesktop, isPanelPath, offerDroppedPaths, stashDroppedPaths } from "../desktop";
import { fmtPercent, jobLabel } from "../format";
import { guardedNavigate } from "../hooks/navGuard";
import { usePolling } from "../hooks/usePolling";
import { useRecorder } from "../hooks/useRecorder";
import { Dialog } from "./Dialog";
import { RecordingClock } from "./RecordingClock";
import { useToast } from "./Feedback";
import { Icon, type IconName } from "./Icon";
import { Titlebar, TitlebarBackContext, type TitlebarBack } from "./Titlebar";
import { Button, Progress } from "./ui";
import { uploadSummary, useUploads } from "./Uploads";

interface NavItem {
  to: string;
  label: string;
  icon: IconName;
  group: 1 | 2 | 3 | 4;
}
const NAV: NavItem[] = [
  { to: "/", label: "Painel", icon: "panel", group: 1 },
  { to: "/biblioteca", label: "Biblioteca", icon: "film", group: 1 },
  { to: "/gravar", label: "Gravar live", icon: "record", group: 1 },
  { to: "/historias", label: "Histórias", icon: "book", group: 1 },
  { to: "/publicacoes", label: "Publicações", icon: "send", group: 2 },
  { to: "/calendario", label: "Calendário", icon: "calendar", group: 2 },
  { to: "/metricas", label: "Desempenho", icon: "chart", group: 2 },
  { to: "/contas", label: "Contas", icon: "user", group: 2 },
  { to: "/projetos", label: "Projetos", icon: "folder", group: 3 },
  { to: "/referencias", label: "Referências", icon: "search", group: 3 },
  { to: "/tarefas", label: "Tarefas", icon: "tasks", group: 4 },
  { to: "/notificacoes", label: "Notificações", icon: "bell", group: 4 },
  { to: "/configuracoes", label: "Configurações", icon: "sliders", group: 4 },
];
const NAV_GROUPS: { group: NavItem["group"]; label: string | null }[] = [
  { group: 1, label: null },
  { group: 2, label: "Publicar" },
  { group: 3, label: "Organizar" },
  { group: 4, label: "Sistema" },
];
const MOBILE_MAIN = ["/", "/biblioteca", "/calendario", "/publicacoes"];

/** Nome da seção aberta, mostrado na barra de título do app desktop. */
function sectionName(pathname: string): string {
  if (pathname.startsWith("/videos/")) return "Vídeo";
  if (pathname.startsWith("/clips/")) return "Editor de corte";
  return NAV.find((n) => n.to === pathname)?.label ?? "Clipador";
}

/** Tarefas em andamento, no pé da lateral: leva ao vídeo (uma tarefa só) ou à fila de tarefas. */
function ActivityPill({ jobs }: { jobs: Job[] }) {
  if (jobs.length === 0) return null;
  const single = jobs.length === 1 ? jobs[0] : null;
  const running = jobs.find((j) => j.status === "running") ?? jobs[0];
  const to = single?.video_id ? `/videos/${single.video_id}` : "/tarefas";
  const known = running.status === "running";
  return (
    <Link to={to} className="upload-pill activity-pill" title={single ? jobLabel(single) : `${jobs.length} tarefas em andamento`}>
      <span className="activity-title">{single ? jobLabel(single) : `${jobs.length} tarefas em andamento`}</span>
      <span className="activity-stage">
        <span className="activity-stage-text">{known ? running.stage || jobLabel(running) : "Na fila"}</span>
        {known && <span className="mono">{fmtPercent(running.progress)}</span>}
      </span>
      <Progress value={known ? running.progress : null} label={jobLabel(running)} />
    </Link>
  );
}

function UploadPill({ className }: { className?: string }) {
  const { items } = useUploads();
  const { pending, active, position, totalInBatch } = uploadSummary(items);
  if (pending === 0) return null;
  const frac = active && active.total > 0 ? active.loaded / active.total : 0;
  return (
    <Link to="/biblioteca" className={`upload-pill ${className ?? ""}`}>
      <span>
        {active ? `Enviando ${position} de ${totalInBatch}` : `${pending} na fila de envio`}
        {active && <span className="num muted"> ({fmtPercent(frac)})</span>}
      </span>
      <Progress value={active ? frac : null} label="Envio de vídeo" />
    </Link>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [menuOpen, setMenuOpen] = useState(false);
  const [back, setBack] = useState<TitlebarBack | null>(null);
  const content = useRef<HTMLDivElement>(null);
  const unread = usePolling(() => api.notifications({ unread: true, limit: 50 }), []);
  const unreadCount = unread.data?.length ?? 0;
  const reloadUnread = unread.reload;
  // estado geral para a barra de título e os contadores da lateral (mais rápido enquanto há tarefas ativas)
  const dash = usePolling(() => api.dashboard(), [], { active: (d) => d.active_jobs.length > 0 });
  const activeJobs = dash.data?.active_jobs ?? [];
  const rec = useRecorder();
  const pendingReview = dash.data?.counts.clips_pending_review ?? 0;
  const automationPaused = dash.data?.automation_paused === true;
  const reloadDash = dash.reload;
  const toast = useToast();

  const openAddVideo = () => guardedNavigate(() => navigate("/biblioteca?adicionar=1"));

  // Ctrl+O: escolher vídeos para adicionar (no desktop abre a janela de arquivos do Windows)
  const pickingRef = useRef(false);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== "o") return;
      if (document.body.classList.contains("has-dialog")) return;
      e.preventDefault();
      if (!desktop) {
        guardedNavigate(() => navigate("/biblioteca?adicionar=1"));
        return;
      }
      if (pickingRef.current) return;
      pickingRef.current = true;
      desktop
        .pickVideoFiles()
        .then((paths) => {
          if (paths.length === 0 || offerDroppedPaths(paths)) return;
          guardedNavigate(() => {
            stashDroppedPaths(paths);
            navigate("/biblioteca?adicionar=1");
          });
        })
        .catch((err) => toast.error(desktopError(err)))
        .finally(() => {
          pickingRef.current = false;
        });
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [navigate, toast]);

  useEffect(() => {
    setMenuOpen(false);
    window.scrollTo(0, 0);
    content.current?.scrollTo(0, 0); // no desktop quem rola é a coluna de conteúdo, não a janela
    void reloadUnread();
    void reloadDash();
  }, [location.pathname, reloadUnread, reloadDash]);

  // Desktop: a bandeja e as notificações do Windows pedem uma rota do painel.
  useEffect(
    () =>
      desktop?.onNavigate((path) => {
        if (isPanelPath(path)) guardedNavigate(() => navigate(path));
      }),
    [navigate],
  );

  // Desktop: vídeos soltos em qualquer ponto da janela vão para "Adicionar vídeo".
  // Sem isto, soltar um arquivo fora de uma área própria faria a janela tentar abri-lo.
  useEffect(() => {
    if (!desktop) return;
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes("Files");
    const onDragOver = (e: DragEvent) => {
      if (hasFiles(e)) e.preventDefault();
    };
    const onDrop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      const handled = e.defaultPrevented; // uma área de soltar da página já cuidou
      e.preventDefault();
      if (handled) return;
      const paths = droppedPaths(e.dataTransfer?.files);
      if (paths.length === 0 || offerDroppedPaths(paths)) return;
      guardedNavigate(() => {
        stashDroppedPaths(paths);
        navigate("/biblioteca?adicionar=1");
      });
    };
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("drop", onDrop);
    };
  }, [navigate]);

  const countLabel = unreadCount >= 50 ? "50+" : unreadCount;
  const bellLabel = unreadCount > 0 ? `Notificações: ${unreadCount} não lidas` : "Notificações";
  const link = (item: NavItem) => (
    <NavLink key={item.to} to={item.to} end={item.to === "/"} className="nav-link">
      <Icon name={item.icon} size={16} />
      <span>{item.label}</span>
      {item.to === "/biblioteca" && pendingReview > 0 && (
        <span className="nav-count nav-count-warn" aria-label={`${pendingReview} cortes aguardando revisão`} title={`${pendingReview} cortes aguardando revisão`}>
          {pendingReview > 99 ? "99+" : pendingReview}
        </span>
      )}
      {item.to === "/tarefas" && activeJobs.length > 0 && (
        <span className="nav-count nav-count-neutral" aria-label={`${activeJobs.length} tarefas em andamento`} title={`${activeJobs.length} tarefas em andamento`}>
          {activeJobs.length}
        </span>
      )}
      {item.to === "/notificacoes" && unreadCount > 0 && (
        <span className="nav-count num" aria-label={`${unreadCount} não lidas`}>
          {countLabel}
        </span>
      )}
    </NavLink>
  );
  const recording = rec.state.status !== "idle";
  const statusPills =
    activeJobs.length > 0 || automationPaused || recording ? (
      <>
        {recording && (
          <Link to="/gravar" className="tb-pill tb-pill-rec" title="Gravando a live: abrir a gravação">
            <span className="tb-dot tb-dot-rec" aria-hidden="true" />
            {rec.state.status === "stopping" ? "Encerrando gravação" : rec.state.status === "reconnecting" ? "Reconectando a gravação" : <>Gravando <span className="num"><RecordingClock state={rec.state} receivedAt={rec.receivedAt} /></span></>}
          </Link>
        )}
        {activeJobs.length > 0 && (
          <Link to="/tarefas" className="tb-pill" title="Ver tarefas em andamento">
            <span className="spinner tb-spinner" aria-hidden="true" />
            Processando {activeJobs.length}
          </Link>
        )}
        {automationPaused && (
          <Link to="/" className="tb-pill tb-pill-warn" title="A automação está pausada: nada é publicado nem agendado sozinho">
            <span className="tb-dot" aria-hidden="true" />
            Automação pausada
          </Link>
        )}
      </>
    ) : null;

  return (
    <div className="app">
      {/* primeiro item da ordem do Tab: leva o foco direto ao conteúdo, sem passar pelas seções */}
      <a
        className="skip-link"
        href="#conteudo"
        onClick={(e) => {
          e.preventDefault();
          document.getElementById("conteudo")?.focus();
        }}
      >
        Pular para o conteúdo
      </a>
      {isDesktop && (
        <Titlebar section={sectionName(location.pathname)} back={back} status={statusPills}>
          {/* janela estreita: sem coluna lateral, o sino fica aqui (a barra superior do modo web não aparece) */}
          <Link to="/notificacoes" className="icon-btn" aria-label={bellLabel} title={bellLabel}>
            <Icon name="bell" />
          </Link>
          {unreadCount > 0 && <span className="nav-count num">{countLabel}</span>}
        </Titlebar>
      )}

      <aside className="sidebar">
        <Link to="/" className="brand">
          <span className="brand-mark" aria-hidden="true" />
          Clipador
        </Link>
        <Button icon="plus" className="sidebar-add" title="Adicionar vídeo (Ctrl+O)" onClick={openAddVideo}>
          Adicionar vídeo
        </Button>
        <nav aria-label="Principal">
          {NAV_GROUPS.map(({ group, label }) => (
            <div key={group} className="nav-group">
              {label && (
                <div className="nav-group-label" aria-hidden="true">
                  {label}
                </div>
              )}
              {NAV.filter((n) => n.group === group).map(link)}
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          <ActivityPill jobs={activeJobs} />
          <UploadPill />
        </div>
      </aside>

      <header className="topbar">
        <Link to="/" className="brand">
          <span className="brand-mark" aria-hidden="true" />
          Clipador
        </Link>
        <div className="topbar-actions">
          <Link to="/notificacoes" className="icon-btn" aria-label={bellLabel}>
            <Icon name="bell" />
          </Link>
          {unreadCount > 0 && <span className="nav-count num">{countLabel}</span>}
        </div>
      </header>

      <div className="content" ref={content}>
        <main className="main" id="conteudo" tabIndex={-1}>
          <TitlebarBackContext.Provider value={isDesktop ? setBack : null}>{children}</TitlebarBackContext.Provider>
        </main>
      </div>

      <UploadPill className="mobile-upload" />
      <nav className="bottombar" aria-label="Principal">
        {NAV.filter((n) => MOBILE_MAIN.includes(n.to)).map((item) => (
          <NavLink key={item.to} to={item.to} end={item.to === "/"}>
            <Icon name={item.icon} size={20} />
            {item.label}
          </NavLink>
        ))}
        <button type="button" onClick={() => setMenuOpen(true)} aria-haspopup="dialog">
          <Icon name="menu" size={20} />
          Mais
        </button>
      </nav>
      {menuOpen && (
        <Dialog title="Menu" onClose={() => setMenuOpen(false)} size="sm">
          <nav className="menu-list" aria-label="Todas as seções">
            {NAV.map(link)}
          </nav>
        </Dialog>
      )}
    </div>
  );
}
