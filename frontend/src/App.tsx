import { useCallback, useEffect, useMemo, useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { api, errorMessage, setUnauthorizedHandler, type AuthStatus, type User } from "./api";
import { FeedbackProvider } from "./components/Feedback";
import { Layout } from "./components/Layout";
import { Titlebar } from "./components/Titlebar";
import { Empty, LoadError, Loading, ButtonLink } from "./components/ui";
import { UploadsProvider } from "./components/Uploads";
import { isDesktop } from "./desktop";
import { MetaProvider, SessionContext } from "./hooks/context";
import { AccountsPage } from "./pages/Accounts";
import { AuthPage } from "./pages/AuthPage";
import { CalendarPage } from "./pages/Calendar";
import { ClipEditorPage } from "./pages/ClipEditor";
import { DashboardPage } from "./pages/Dashboard";
import { JobsPage } from "./pages/Jobs";
import { LibraryPage } from "./pages/Library";
import { PerformancePage } from "./pages/Performance";
import { NotificationsPage } from "./pages/Notifications";
import { ProjectsPage } from "./pages/Projects";
import { PublicationsPage } from "./pages/Publications";
import { RecordingPage } from "./pages/Recording";
import { ReferencesPage } from "./pages/References";
import { SettingsPage } from "./pages/Settings";
import { StoriesPage } from "./pages/Stories";
import { VideoDetailPage } from "./pages/VideoDetail";

function NotFound() {
  return (
    <Empty title="Página não encontrada" action={<ButtonLink to="/" variant="primary">Ir para o painel</ButtonLink>}>
      O endereço aberto não existe no Clipador.
    </Empty>
  );
}

export default function App() {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setError(null);
    api.authStatus().then(setStatus, (e) => setError(errorMessage(e)));
  }, []);
  useEffect(load, [load]);

  // Qualquer 401 da API volta para a tela de login.
  useEffect(() => {
    setUnauthorizedHandler(() => setStatus((s) => (s ? { ...s, user: null } : s)));
    return () => setUnauthorizedHandler(null);
  }, []);

  const user: User | null = status?.user ?? null;
  const session = useMemo(
    () =>
      user && {
        user,
        logout: async () => {
          await api.logout().catch(() => undefined);
          setStatus({ needs_setup: false, user: null });
        },
      },
    [user],
  );

  let content;
  if (error) {
    content = (
      <div className="auth">
        <div className="auth-box">
          <LoadError message={error} onRetry={load} />
        </div>
      </div>
    );
  } else if (!status) {
    content = (
      <div className="auth">
        <Loading />
      </div>
    );
  } else if (!session) {
    content = <AuthPage setup={status.needs_setup} onDone={(u) => setStatus({ needs_setup: false, user: u })} />;
  } else {
    content = (
      <SessionContext.Provider value={session}>
        <MetaProvider>
          <UploadsProvider>
            <BrowserRouter>
              <Layout>
                <Routes>
                  <Route path="/" element={<DashboardPage />} />
                  <Route path="/biblioteca" element={<LibraryPage />} />
                  <Route path="/gravar" element={<RecordingPage />} />
                  <Route path="/historias" element={<StoriesPage />} />
                  <Route path="/videos/:id" element={<VideoDetailPage />} />
                  <Route path="/clips/:id" element={<ClipEditorPage />} />
                  <Route path="/referencias" element={<ReferencesPage />} />
                  <Route path="/calendario" element={<CalendarPage />} />
                  <Route path="/publicacoes" element={<PublicationsPage />} />
                  <Route path="/contas" element={<AccountsPage />} />
                  <Route path="/metricas" element={<PerformancePage />} />
                  <Route path="/projetos" element={<ProjectsPage />} />
                  <Route path="/configuracoes" element={<SettingsPage />} />
                  <Route path="/notificacoes" element={<NotificationsPage />} />
                  <Route path="/tarefas" element={<JobsPage />} />
                  <Route path="*" element={<NotFound />} />
                </Routes>
              </Layout>
            </BrowserRouter>
          </UploadsProvider>
        </MetaProvider>
      </SessionContext.Provider>
    );
  }
  return (
    <FeedbackProvider>
      {/* desktop: login, carregamento e erro também precisam da faixa de arrasto; o painel logado desenha a sua por cima */}
      {isDesktop && <Titlebar plain />}
      {content}
    </FeedbackProvider>
  );
}
