// "Cortes desta live": os cortes de todas as partes e momentos da gravação, o mais novo primeiro, para aprovar
// ou rejeitar enquanto a live ainda está quente. Teclas: A aprova, R rejeita, espaço ou → passa para o próximo.
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { api, type LiveClip } from "../../api";
import { ClipCard } from "../../components/ClipCard";
import { useConfirm, useToast } from "../../components/Feedback";
import { Badge, Kbd } from "../../components/ui";
import { approvedMessage, fmtClock } from "../../format";
import { usePolling } from "../../hooks/usePolling";

const canApprove = (c: LiveClip) => c.status === "rendered" && c.has_output && !c.dirty && c.approval !== "approved";
const typing = (el: EventTarget | null) =>
  el instanceof HTMLElement && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));

// memo: o painel da gravação redesenha a cada aviso do programa; a lista de cortes só muda com os dados dela (P6)
export const LiveClips = memo(function LiveClips({ sessionId, fast, title = "Cortes desta live" }: { sessionId: number; fast: boolean; title?: string }) {
  const toast = useToast();
  const confirm = useConfirm();
  const clips = usePolling(() => api.liveClips(sessionId), [sessionId], { active: () => fast });
  const list = useMemo(() => [...(clips.data ?? [])].sort((a, b) => b.id - a.id), [clips.data]);

  // selo "novo": cortes que chegaram depois que esta tela abriu e ainda não foram revisados
  const seen = useRef<Set<number> | null>(null);
  const [fresh, setFresh] = useState<ReadonlySet<number>>(new Set());
  useEffect(() => {
    if (!clips.data) return;
    if (!seen.current) {
      seen.current = new Set(clips.data.map((c) => c.id));
      return;
    }
    const added = clips.data.filter((c) => !seen.current!.has(c.id)).map((c) => c.id);
    if (added.length === 0) return;
    added.forEach((id) => seen.current!.add(id));
    setFresh((cur) => new Set([...cur, ...added]));
  }, [clips.data]);

  // Corte selecionado para as teclas: começa no mais novo que espera revisão e fica nele. Um corte que chega
  // depois só ganha o selo "novo"; A/R nunca pulam sozinhos para um corte que a pessoa não viu (P5).
  const [selected, setSelected] = useState<number | null>(null);
  const fallback = list.find((c) => c.approval === "pending") ?? list[0] ?? null;
  const current = list.find((c) => c.id === selected) ?? fallback;
  useEffect(() => {
    if (fallback && (selected == null || !list.some((c) => c.id === selected))) setSelected(fallback.id);
  }, [list, fallback, selected]);
  const listRef = useRef(list);
  listRef.current = list;
  const currentRef = useRef(current);
  currentRef.current = current;
  const busyRef = useRef(false);

  useEffect(() => {
    const step = (dir: 1 | -1) => {
      const l = listRef.current;
      if (l.length === 0) return;
      const i = Math.max(0, l.findIndex((c) => c.id === currentRef.current?.id));
      const next = l[Math.min(l.length - 1, Math.max(0, i + dir))];
      setSelected(next.id);
      document.getElementById(`live-clip-${next.id}`)?.scrollIntoView({ block: "nearest" });
    };
    const review = async (approve: boolean) => {
      const c = currentRef.current;
      if (!c || busyRef.current) return;
      if (approve && !canApprove(c)) {
        toast.info(c.approval === "approved" ? "Este corte já está aprovado." : "Este corte ainda não ficou pronto para aprovar.");
        return;
      }
      if (!approve && c.approval === "rejected") return;
      // R num corte já aprovado cancela as publicações agendadas: pede a mesma confirmação do botão (P4)
      if (!approve && c.approval !== "pending") {
        const ok = await confirm({
          title: "Rejeitar corte aprovado",
          message: "O corte fica marcado como rejeitado e as publicações dele que estiverem agendadas ou aguardando aprovação são canceladas.",
          confirmLabel: "Rejeitar",
          danger: true,
        });
        if (!ok) return;
      }
      busyRef.current = true;
      try {
        if (approve) {
          const r = await api.approveClip(c.id);
          toast.ok(approvedMessage(r));
        } else {
          await api.rejectClip(c.id);
          toast.ok("Corte rejeitado.");
        }
        step(1);
        void clips.reload();
      } catch (e) {
        toast.error(e);
      } finally {
        busyRef.current = false;
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.repeat || typing(e.target)) return;
      if (document.body.classList.contains("has-dialog") || listRef.current.length === 0) return;
      const onControl = e.target instanceof HTMLElement && !!e.target.closest("button, a");
      const key = e.key.toLowerCase();
      if (key === "a") {
        e.preventDefault();
        void review(true);
      } else if (key === "r") {
        e.preventDefault();
        void review(false);
      } else if ((key === " " && !onControl) || key === "arrowright") {
        e.preventDefault();
        step(1);
      } else if (key === "arrowleft") {
        e.preventDefault();
        step(-1);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [toast, confirm, clips.reload]);

  const pendingReview = list.filter((c) => c.approval === "pending").length;
  return (
    <section className="rec-clips" aria-label={title}>
      <div className="rec-clips-head">
        <h3 className="rec-detail-title">
          {title}
          {list.length > 0 && <span className="muted"> · {list.length} {list.length === 1 ? "corte" : "cortes"}{pendingReview > 0 ? `, ${pendingReview} para revisar` : ""}</span>}
        </h3>
        {list.length > 0 && (
          <span className="small muted">
            <Kbd>A</Kbd> aprova, <Kbd>R</Kbd> rejeita, <Kbd>espaço</Kbd> passa para o próximo
          </span>
        )}
      </div>
      {clips.error && !clips.data ? (
        <p className="small muted">Os cortes não carregaram: {clips.error}</p>
      ) : list.length === 0 ? (
        <p className="small muted">{clips.loading ? "Carregando…" : "Os cortes aparecem aqui assim que ficarem prontos."}</p>
      ) : (
        <div className="clip-grid rec-clip-grid">
          {list.map((c) => {
            const isNew = fresh.has(c.id) && c.approval === "pending";
            return (
              <div
                key={c.id}
                id={`live-clip-${c.id}`}
                className={`rec-clip ${current?.id === c.id ? "is-selected" : ""}`}
                aria-current={current?.id === c.id ? "true" : undefined}
                aria-label={`Corte de ${fmtClock(c.live_start)} da live${current?.id === c.id ? ", selecionado para as teclas A e R" : ""}`}
                onMouseDown={() => setSelected(c.id)}
                onFocus={() => setSelected(c.id)}
              >
                <div className="rec-clip-tags">
                  {isNew && <Badge tone="warn">novo</Badge>}
                  <span className="small muted mono" title="Instante da live em que o corte começa">
                    {fmtClock(c.live_start)} da live
                  </span>
                  <span className="small muted">{c.origin === "mark" ? `momento nº ${c.mark_n ?? "?"}` : "parte"}</span>
                </div>
                <ClipCard clip={c} onChanged={() => void clips.reload()} />
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
});
