// Referências pesquisadas (dados públicos do YouTube) e perfis de edição derivados delas.
// Tudo aqui é tratado como hipótese para testar, nunca como garantia de desempenho.
import { useEffect, useMemo, useState } from "react";
import { api, type DerivedItem, type Job, type Meta, type Profile, type ProfileValues, type Reference } from "../api";
import { useToast } from "../components/Feedback";
import { Icon } from "../components/Icon";
import { Badge, Button, ButtonLink, Empty, Field, LoadError, Loading, Notice, PageHeader, Panel, Progress, Select, Skeleton, Switch, TextInput } from "../components/ui";
import { isDesktop } from "../desktop";
import { LANGUAGES, fmtClock, fmtDate, fmtNumber, fmtPercent, languageLabel } from "../format";
import { useMeta } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { usePolling } from "../hooks/usePolling";

const SCORE_PARTS: [string, string][] = [
  ["velocidade", "Velocidade"],
  ["relativo_ao_canal", "Relativo ao canal"],
  ["engajamento", "Engajamento"],
  ["volume", "Volume"],
];
const SCOPE_LABEL: Record<string, string> = { game: "do próprio jogo", similar: "de jogo parecido", genre: "do mesmo gênero" };
const SOURCE_LABEL: Record<string, string> = { ia: "classificado por IA", "heurística": "classificado por palavras do título" };
const ZOOM_STYLE: Record<string, string> = { punch: "impacto rápido", smooth: "aproximação suave" };
const INTRO_LABEL: Record<string, string> = { none: "sem efeito de entrada", flash: "flash na entrada", zoom_in: "zoom de entrada" };
const OUTRO_LABEL: Record<string, string> = { none: "sem efeito de saída", fade: "escurece no fim" };
/** Padrões que o backend guarda só como informação: ligar ou desligar não muda os cortes. */
const INFO_ONLY = new Set(["captions.enabled_share", "layout.observed"]);

const isActive = (job: Job | null | undefined) => job != null && (job.status === "queued" || job.status === "running");

function RefThumb({ url }: { url: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [url]);
  return (
    <div className="ref-thumb">
      {url && !failed ? <img src={url} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setFailed(true)} /> : <Icon name="film" size={20} />}
    </div>
  );
}

function ScoreCell({ item }: { item: Reference }) {
  return (
    <div className="score-cell">
      <span className="score mono">{fmtNumber(item.score, 1)}</span>
      <dl className="score-parts">
        {SCORE_PARTS.map(([key, label]) => {
          const value = item.score_parts?.[key];
          return (
            <div key={key}>
              <dt>{label}</dt>
              <dd className={value == null ? undefined : "mono"}>{value == null ? "sem dado" : fmtPercent(value)}</dd>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

function ReferencesTable({ items }: { items: Reference[] }) {
  return (
    <div className="table-wrap">
      <table className="table ref-table">
        <thead>
          <tr>
            <th>Vídeo</th>
            <th className="right">Duração</th>
            <th className="right">
              Visualizações<span className="th-sub">dado do YouTube</span>
            </th>
            <th className="right">
              Curtidas<span className="th-sub">dado do YouTube</span>
            </th>
            <th className="right">
              Comentários<span className="th-sub">dado do YouTube</span>
            </th>
            <th className="right is-derived">
              Views/dia<span className="th-sub">métrica do Clipador</span>
            </th>
            <th className="is-derived">
              Relação com o canal<span className="th-sub">métrica do Clipador</span>
            </th>
            <th className="is-derived">
              Nota<span className="th-sub">métrica do Clipador</span>
            </th>
            <th>Categoria</th>
            <th>Analisado em</th>
          </tr>
        </thead>
        <tbody>
          {items.map((r) => (
            <tr key={r.id}>
              <td>
                <div className="ref-video">
                  <RefThumb url={r.thumbnail_url} />
                  <div className="stack-sm">
                    <a href={r.url} target="_blank" rel="noreferrer" className="strong clamp-2">
                      {r.title || "Vídeo sem título"}
                    </a>
                    <span className="small">
                      <a href={r.channel_url} target="_blank" rel="noreferrer" className="soft">
                        {r.channel_title || "Canal"}
                      </a>
                      {r.channel_subs != null && (
                        <span className="muted">
                          {" "}
                          (<span className="mono">{fmtNumber(r.channel_subs)}</span> inscritos)
                        </span>
                      )}
                    </span>
                    <span className="small muted">
                      Publicado em <span className="mono">{fmtDate(r.published_at)}</span>
                    </span>
                  </div>
                </div>
              </td>
              <td className="right mono">{fmtClock(r.duration)}</td>
              <td className="right mono">{fmtNumber(r.views)}</td>
              <td className="right mono">{fmtNumber(r.likes)}</td>
              <td className="right mono">{fmtNumber(r.comments)}</td>
              <td className="right mono is-derived">{fmtNumber(r.views_per_day)}</td>
              <td className="is-derived">
                {r.outlier_ratio == null ? (
                  <span className="muted" title="Sem histórico público suficiente do canal para comparar.">
                    —
                  </span>
                ) : (
                  <span>
                    <span className="mono">{fmtNumber(r.outlier_ratio, 1)}×</span> a mediana do canal
                  </span>
                )}
              </td>
              <td className="is-derived">
                <ScoreCell item={r} />
              </td>
              <td>
                <div className="stack-sm ref-category">
                  <span>{r.category_name || "—"}</span>
                  <span className="small muted">{SOURCE_LABEL[r.category_source] ?? r.category_source}</span>
                  {SCOPE_LABEL[r.scope] && <span className="small muted">Referência {SCOPE_LABEL[r.scope]}</span>}
                  {Boolean(r.features?.visual) && <span className="small muted">Padrão visual estimado pela miniatura</span>}
                </div>
              </td>
              <td className="mono nowrap">{fmtDate(r.analyzed_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------- perfis
function describeValues(v: ProfileValues, meta: Meta): Record<string, string> {
  const yesNo = (b: boolean | undefined) => (b == null ? "—" : b ? "sim" : "não");
  const sec = (n: number | undefined) => (n == null ? "—" : `${fmtNumber(n, 2)} s`);
  const c = v.captions ?? {};
  const z = v.zoom ?? {};
  const s = v.sfx ?? {};
  const sfxName = (key: string | undefined) => (key ? (meta.sfx[key] ?? key) : "nenhum");
  return {
    "Duração (mínima, alvo, máxima)": v.duration ? `${fmtNumber(v.duration.min)} / ${fmtNumber(v.duration.target)} / ${fmtNumber(v.duration.max)} s` : "—",
    "Tempo mantido antes do pico": sec(v.pre_roll),
    "Tempo mantido depois do pico": sec(v.post_roll),
    "Estilo da legenda": c.style ? (meta.caption_styles[c.style] ?? c.style) : "—",
    "Fonte e tamanho da legenda": c.font ? `${c.font}, tamanho ${fmtNumber(c.size)}` : "—",
    "Cores da legenda (texto, destaque, contorno)": [c.primary, c.highlight, c.outline].filter(Boolean).join(", ") || "—",
    "Legenda em maiúsculas": yesNo(c.uppercase),
    "Posição vertical da legenda": c.position == null ? "—" : `${fmtPercent(c.position)} da altura`,
    "Palavras por tela": c.max_words == null ? "—" : `até ${fmtNumber(c.max_words)}`,
    Zoom: !z.max ? "sem zoom" : `${ZOOM_STYLE[z.style ?? ""] ?? z.style ?? "—"}, até ${fmtNumber(z.max)} por corte, escala ${fmtNumber(z.scale, 2)}×`,
    "Efeitos sonoros": !s.max ? "sem efeitos" : `no gancho: ${sfxName(s.hook)}; no pico: ${sfxName(s.peak)}; até ${fmtNumber(s.max)} por corte; volume ${fmtNumber(s.gain_db)} dB`,
    "Remoção de pausas": v.silence?.enabled ? `encurta pausas maiores que ${sec(v.silence.max_pause)}` : "pausas preservadas",
    "Texto de gancho": v.hook?.enabled === false ? "desativado" : `${sec(v.hook?.duration)} na tela${v.hook?.font ? `, fonte ${v.hook.font}` : ""}`,
    Transições: `${INTRO_LABEL[v.transitions?.intro ?? "none"] ?? v.transitions?.intro}, ${OUTRO_LABEL[v.transitions?.outro ?? "none"] ?? v.transitions?.outro}`,
  };
}

function derivedDisplay(item: DerivedItem): string {
  if (item.display) return item.display;
  if (typeof item.value === "boolean") return item.value ? "sim" : "não";
  return item.value == null ? "—" : String(item.value);
}

function ProfileDetail({ profileId, onChanged }: { profileId: number; onChanged: () => void }) {
  const meta = useMeta();
  const busy = useBusy();
  const detail = usePolling(() => api.profile(profileId), [profileId]);
  const p = detail.data;

  const rows = useMemo(() => {
    if (!p) return [];
    const base = describeValues(p.base ?? {}, meta);
    const used = describeValues(p.values ?? {}, meta);
    return Object.keys(base).map((label) => ({ label, base: base[label], used: used[label] }));
  }, [p, meta]);

  if (detail.loading && !p) return <Loading label="Carregando o perfil…" />;
  if (!p) return <LoadError message={detail.error ?? "Perfil indisponível."} onRetry={detail.reload} />;

  const derived = Object.entries(p.derived ?? {}).filter(([, item]) => item && typeof item === "object" && "value" in item);
  const toggle = (path: string, apply: boolean) =>
    busy
      .run(`apply-${path}`, () => api.patchProfile(p.id, { derived_apply: { [path]: apply } }), apply ? "Padrão ligado para os próximos cortes." : "Padrão desligado.")
      .then((updated) => {
        if (!updated) return;
        detail.setData((prev) => (prev ? { ...prev, ...updated, references: prev.references, disclosure: prev.disclosure } : prev));
        onChanged();
      });

  return (
    <div className="stack profile-detail">
      {(p.values?.notes || p.base?.notes) && (
        <p className="soft">
          <span className="strong">Diretriz do perfil: </span>
          {p.values?.notes || p.base?.notes}
        </p>
      )}

      <section className="stack-sm">
        <h3>Valores do perfil</h3>
        <p className="small muted">A base editorial é o ponto de partida do Clipador. “Em uso” já considera os padrões das referências que estão ligados abaixo.</p>
        <div className="table-wrap">
          <table className="table values-table">
            <thead>
              <tr>
                <th>Parâmetro</th>
                <th>Base editorial</th>
                <th>Em uso</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.label}>
                  <td className="soft">{row.label}</td>
                  <td className="num">{row.base}</td>
                  <td className={`num ${row.base !== row.used ? "is-changed" : ""}`}>
                    {row.used}
                    {row.base !== row.used && <span className="small muted"> (ajustado pelas referências)</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="stack-sm">
        <h3>Padrões observados nas referências</h3>
        {derived.length === 0 ? (
          <p className="soft">
            {p.game
              ? "A última pesquisa não trouxe referências suficientes desta categoria para sugerir padrões. O perfil usa só a base editorial."
              : "Este é o perfil genérico: ele usa só a base editorial. Pesquise um jogo acima para gerar hipóteses específicas."}
          </p>
        ) : (
          <>
            <p className="small muted">São hipóteses tiradas de vídeos públicos, não regras. Ligue ou desligue cada uma; a mudança vale para os próximos cortes planejados.</p>
            <ul className="list derived-list">
              {derived.map(([path, item]) => (
                <li key={path}>
                  <div className="derived-text">
                    <p>
                      <span className="strong">{item.label ?? path}: </span>
                      <span className="num">{derivedDisplay(item)}</span>
                    </p>
                    {item.evidence && <p className="small soft">{item.evidence}</p>}
                    <div className="badges">
                      <Badge tone={item.confidence?.startsWith("amostra insuficiente") ? "warn" : "neutral"}>{item.confidence ?? "hipótese"}</Badge>
                      <Badge>
                        <span className="num">{fmtNumber(item.n ?? 0)}</span>&nbsp;{(item.n ?? 0) === 1 ? "vídeo na amostra" : "vídeos na amostra"}
                      </Badge>
                    </div>
                  </div>
                  {INFO_ONLY.has(path) ? (
                    <span className="small muted derived-info">Apenas informativo</span>
                  ) : (
                    <Switch label="Aplicar nos cortes" checked={item.apply !== false} disabled={busy.is(`apply-${path}`)} onChange={(checked) => void toggle(path, checked)} />
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
      </section>

      <section className="stack-sm">
        <h3>Referências que sustentam este perfil</h3>
        {p.references.length === 0 ? (
          <p className="soft">Nenhuma referência ligada a este perfil.</p>
        ) : (
          <ul className="list backing-list">
            {p.references.map((r) => (
              <li key={r.id}>
                <a href={r.url} target="_blank" rel="noreferrer" className="strong">
                  {r.title || "Vídeo sem título"}
                </a>
                <div className="meta-line">
                  <span>{r.channel_title}</span>
                  <span>
                    <span className="mono">{fmtNumber(r.views)}</span> visualizações (YouTube)
                  </span>
                  <span>
                    nota <span className="mono">{fmtNumber(r.score, 1)}</span> (métrica do Clipador)
                  </span>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function ProfileCard({ profile, open, onToggle, onChanged }: { profile: Profile; open: boolean; onToggle: () => void; onChanged: () => void }) {
  const derivedCount = Object.keys(profile.derived ?? {}).length;
  return (
    <article className={`card profile-card ${open ? "is-open" : ""}`}>
      <div className="row-between">
        <div className="stack-sm">
          <h3 className="card-title profile-name">{profile.name}</h3>
          <div className="meta-line">
            <span>{profile.game || "Genérico (todos os jogos)"}</span>
            <span>{profile.language ? languageLabel(profile.language) : "todos os idiomas"}</span>
            <span className="num">
              {profile.sample_size > 0 ? `${fmtNumber(profile.sample_size)} ${profile.sample_size === 1 ? "referência" : "referências"}` : "sem referências (base editorial)"}
            </span>
            {profile.analyzed_at && <span className="num">analisado em {fmtDate(profile.analyzed_at)}</span>}
            {derivedCount > 0 && <span className="num">{derivedCount === 1 ? "1 padrão observado" : `${derivedCount} padrões observados`}</span>}
          </div>
        </div>
        <Button size="sm" variant={open ? "ghost" : "default"} icon={open ? "x" : "eye"} onClick={onToggle} aria-expanded={open}>
          {open ? "Fechar" : "Ver detalhes"}
        </Button>
      </div>
      {open && <ProfileDetail profileId={profile.id} onChanged={onChanged} />}
    </article>
  );
}

// ---------------------------------------------------------------------------- página
export function ReferencesPage() {
  const meta = useMeta();
  const toast = useToast();
  const busy = useBusy();
  const [gameDraft, setGameDraft] = useState("");
  const [game, setGame] = useState("");
  const [language, setLanguage] = useState("pt");
  const [category, setCategory] = useState("");
  const [projectGames, setProjectGames] = useState<string[]>([]);
  const [tracked, setTracked] = useState<Job | null>(null);
  const [openProfile, setOpenProfile] = useState<number | null>(null);

  // o filtro acompanha a digitação com um pequeno atraso
  useEffect(() => {
    const t = window.setTimeout(() => setGame(gameDraft.trim()), 400);
    return () => window.clearTimeout(t);
  }, [gameDraft]);

  const refs = usePolling(() => api.references({ game, language, category, limit: 150 }), [game, language, category]);
  const profiles = usePolling(() => api.profiles(game || undefined), [game]);
  const reloadRefs = refs.reload;
  const reloadProfiles = profiles.reload;

  useEffect(() => {
    let cancelled = false;
    api.projects().then(
      (list) => !cancelled && setProjectGames(list.map((p) => p.game).filter(Boolean)),
      () => undefined,
    );
    // retoma o acompanhamento se já houver uma pesquisa em andamento
    api.jobs({ active: true, limit: 30 }).then(
      (jobs) => {
        const running = jobs.find((j) => j.type === "references.refresh");
        if (!cancelled && running) setTracked((current) => current ?? running);
      },
      () => undefined,
    );
    return () => {
      cancelled = true;
    };
  }, []);

  // acompanha a tarefa de pesquisa até ela terminar
  const trackedId = tracked?.id ?? null;
  const tracker = usePolling(() => api.jobs({ limit: 30 }), [trackedId], { enabled: trackedId != null, active: () => true });
  useEffect(() => {
    if (trackedId == null || !tracker.data) return;
    const job = tracker.data.find((j) => j.id === trackedId);
    if (job && isActive(job)) {
      setTracked(job);
      return;
    }
    setTracked(null);
    void reloadRefs();
    void reloadProfiles();
    if (!job || job.status === "succeeded") toast.ok("Pesquisa concluída. Referências e perfis atualizados.");
    else if (job.status === "failed") toast.error(job.error || "A pesquisa de referências falhou.");
    else toast.info("Pesquisa cancelada.");
  }, [tracker.data, trackedId, reloadRefs, reloadProfiles, toast]);

  const data = refs.data;
  const configured = data?.configured ?? true;
  const gameOptions = useMemo(() => {
    const set = new Set<string>([...(data?.games ?? []).map((g) => g.game), ...projectGames].filter(Boolean));
    return [...set].sort((a, b) => a.localeCompare(b, "pt-BR"));
  }, [data?.games, projectGames]);
  const groups = useMemo(() => [...(data?.games ?? [])].sort((a, b) => a.game.localeCompare(b.game, "pt-BR") || a.language.localeCompare(b.language)), [data?.games]);
  const languageOptions = useMemo(() => {
    const codes = new Set<string>([...Object.keys(LANGUAGES), ...groups.map((g) => g.language).filter(Boolean)]);
    return [...codes];
  }, [groups]);

  const canSearch = configured && gameDraft.trim().length > 0 && language !== "" && !tracked;
  const search = () =>
    busy
      .run("refresh", () => api.refreshReferences(gameDraft.trim(), language), "Pesquisa colocada na fila.")
      .then((res) => {
        if (res) setTracked(res.job);
      });
  const pickGroup = (g: { game: string; language: string }) => {
    setGameDraft(g.game);
    setGame(g.game);
    setLanguage(g.language || "");
  };

  // sem a chave e sem nada pesquisado antes, os painéis de pesquisa e de vídeos dão lugar a uma linha
  const searchOff = data != null && !configured && data.items.length === 0 && groups.length === 0;

  return (
    <div className="stack-lg">
      <PageHeader
        title="Referências e perfis"
        description="Shorts públicos do mesmo jogo e idioma, usados para ajustar os perfis de edição."
        help={
          <>
            <p>
              O Clipador pesquisa Shorts públicos do mesmo jogo e idioma para ajustar os perfis de edição. Visualizações, curtidas, comentários e inscritos são medidos pelo YouTube.
              Views/dia, relação com o canal e nota são calculadas pelo Clipador. Padrões visuais, como legenda e layout, são estimados pela miniatura pública. Tudo entra como hipótese
              para testar, nunca como garantia de resultado.
            </p>
            {data?.disclosure && (
              <p>
                <span className="strong">De onde vêm estes dados: </span>
                {data.disclosure}
              </p>
            )}
          </>
        }
      />

      {data && !configured && (
        <Notice
          tone="warn"
          title="Pesquisa de referências desativada"
          action={
            isDesktop ? (
              <ButtonLink size="sm" icon="sliders" to="/configuracoes?aba=chaves">
                Abrir Chaves e integrações
              </ButtonLink>
            ) : undefined
          }
        >
          {isDesktop ? (
            <>
              <p>Adicione a chave da YouTube Data API em Configurações › Chaves e integrações. Enquanto isso, os perfis usam só a base editorial padrão.</p>
              <p className="mono ref-env-line">CLIPADOR_YOUTUBE_API_KEY</p>
            </>
          ) : (
            <>
              Adicione a variável <code className="env-name">CLIPADOR_YOUTUBE_API_KEY</code> (chave da YouTube Data API v3) ao arquivo <code className="env-name">.env</code> do Clipador e reinicie o
              servidor. Enquanto isso, os perfis usam só a base editorial padrão.
            </>
          )}
        </Notice>
      )}
      {searchOff && <Empty compact title="Vídeos de referência aparecem depois que a chave for configurada." />}

      {!searchOff && (
        <Panel title="Pesquisar e filtrar">
          <div className="stack">
            <div className="filters ref-filters">
              <Field label="Jogo" className="grow">
                <TextInput value={gameDraft} onChange={setGameDraft} list="ref-games" placeholder="Ex.: Valorant" maxLength={160} />
              </Field>
              <datalist id="ref-games">
                {gameOptions.map((g) => (
                  <option key={g} value={g} />
                ))}
              </datalist>
              <Field label="Idioma">
                <Select value={language} onChange={setLanguage}>
                  <option value="">Todos os idiomas</option>
                  {languageOptions.map((code) => (
                    <option key={code} value={code}>
                      {languageLabel(code)}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Categoria">
                <Select value={category} onChange={setCategory}>
                  <option value="">Todas as categorias</option>
                  {Object.entries(meta.profiles).map(([key, name]) => (
                    <option key={key} value={key}>
                      {name}
                    </option>
                  ))}
                </Select>
              </Field>
              <Button variant="primary" icon="search" busy={busy.is("refresh")} disabled={!canSearch} onClick={search}>
                Pesquisar agora
              </Button>
            </div>
            {!tracked && configured && (gameDraft.trim() === "" || language === "") && (
              <p className="field-hint">Para pesquisar, informe o jogo e escolha um idioma. A pesquisa usa a cota diária da YouTube Data API.</p>
            )}

            {tracked && (
              <div className="research-job" role="status">
                <div className="row-between">
                  <span className="strong">{tracked.status === "queued" ? "Pesquisa na fila" : "Pesquisando referências"}</span>
                  <span className="row">
                    {tracked.status === "running" && <span className="mono soft">{fmtPercent(tracked.progress)}</span>}
                    <Button
                      size="sm"
                      busy={busy.is("cancel-research")}
                      disabled={tracked.cancel_requested}
                      onClick={() => busy.run("cancel-research", () => api.cancelJob(tracked.id), "Cancelamento pedido.").then((job) => job && setTracked(job))}
                    >
                      {tracked.cancel_requested ? "Cancelando" : "Cancelar pesquisa"}
                    </Button>
                  </span>
                </div>
                <Progress value={tracked.status === "running" ? tracked.progress : null} label="Pesquisa de referências" />
                {tracked.stage && <p className="small muted">{tracked.stage}</p>}
              </div>
            )}

            {groups.length > 0 && (
              <div className="stack-sm">
                <p className="field-label">Jogos já pesquisados</p>
                <div className="toggle-set">
                  {groups.map((g) => {
                    const selected = game.toLowerCase() === g.game.toLowerCase() && language === g.language;
                    return (
                      <button key={`${g.game}|${g.language}`} type="button" className="toggle group-toggle" aria-pressed={selected} onClick={() => pickGroup(g)}>
                        <span>{g.game || "Sem jogo definido"}</span>
                        <span className="muted">
                          {" "}
                          ({languageLabel(g.language)}, <span className="mono">{fmtNumber(g.count)}</span> {g.count === 1 ? "referência" : "referências"}, <span className="mono">{fmtDate(g.analyzed_at)}</span>)
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </Panel>
      )}

      {!searchOff && (
        <Panel
          title="Vídeos de referência"
          actions={data && data.items.length > 0 ? <span className="small muted">{data.items.length === 1 ? "1 vídeo" : `${data.items.length} vídeos`}, da maior para a menor nota</span> : undefined}
          flush
        >
          <div className="ref-panel-body">
            {refs.loading && !data ? (
              <Loading />
            ) : !data ? (
              <LoadError message={refs.error ?? "Referências indisponíveis."} onRetry={refs.reload} />
            ) : data.items.length === 0 ? (
              <Empty compact title="Nenhuma referência para este filtro.">
                {configured
                  ? "Informe o jogo, escolha o idioma e clique em Pesquisar agora. A pesquisa também roda sozinha quando um vídeo novo desse jogo é processado."
                  : "Configure a chave da YouTube Data API para o Clipador pesquisar referências."}
              </Empty>
            ) : (
              <>
                <p className="small muted ref-legend">
                  A nota vai de 0 a 100 e combina velocidade (30%), desempenho relativo ao canal (32%), engajamento (18%) e volume (20%). Cada parte mostra o percentil do vídeo dentro do lote pesquisado. É uma métrica do
                  Clipador, não um dado do YouTube.
                </p>
                <ReferencesTable items={data.items} />
              </>
            )}
          </div>
        </Panel>
      )}

      <section className="stack ref-profiles">
        <div className="stack-sm">
          <h2>Perfis de edição</h2>
          <p className="section-desc">
            Cada perfil parte de uma base editorial e recebe ajustes vindos das referências do jogo. {game ? `Mostrando os perfis genéricos e os de “${game}”.` : searchOff ? "" : "Informe um jogo acima para ver só os perfis dele."}
          </p>
        </div>
        {profiles.loading && !profiles.data ? (
          <Skeleton variant="cards" count={3} />
        ) : !profiles.data ? (
          <LoadError message={profiles.error ?? "Perfis indisponíveis."} onRetry={profiles.reload} />
        ) : profiles.data.length === 0 ? (
          <Empty title="Nenhum perfil encontrado">Os perfis genéricos são criados quando o servidor inicia. Recarregue a página.</Empty>
        ) : (
          <div className="cards profile-cards">
            {profiles.data.map((p) => (
              <ProfileCard key={p.id} profile={p} open={openProfile === p.id} onToggle={() => setOpenProfile((id) => (id === p.id ? null : p.id))} onChanged={() => void reloadProfiles()} />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
