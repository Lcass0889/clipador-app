"""Gravação de live pelo programa (veja live.py e docs/gravacao-contrato-v2.md): sessões, trechos, momentos."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select

from .. import live, livechat, livelink, storage  # noqa: F401  (livechat se liga às sessões ao ser importado)
from ..db import utcnow
from ..jobs.queue import ACTIVE, PermanentError, request_cancel
from ..models import Clip, Job, LiveSession, Project, Video
from ..security import DbSession, get_current_user
from .serializers import clip_out, iso

router = APIRouter(prefix="/api/lives", tags=["gravacao"], dependencies=[Depends(get_current_user)])


def _get(db, session_id: int) -> LiveSession:
    row = db.get(LiveSession, session_id)
    if row is None:
        raise HTTPException(404, "Gravação não encontrada.")
    return row


def _videos(db, row: LiveSession) -> list[Video]:
    return live.session_videos(db, row.id, row.project_id)


def _sources(videos: list[Video]) -> set[Path]:
    """Arquivos que ainda são a fonte de vídeos da biblioteca (partes de sessões antigas moravam na pasta)."""
    return {Path(v.path) for v in videos if v.path}


class _Activity:
    """Tarefas ativas (na fila ou rodando) de uma gravação: o que ainda está sendo cortado de verdade.

    O estado gravado no JSON sozinho não basta: marca "done" de versões antigas, tarefa cancelada na tela de
    tarefas ou corte excluído deixavam marca "extracted" e trecho "processing" sem tarefa nenhuma, e aí "Liberar
    espaço" ficava bloqueado para sempre (M2, M3)."""

    def __init__(self, row: LiveSession, videos: list[Video], jobs: list[Job]):
        ids = {v.id for v in videos}
        self.segments: set[int] = set()  # índices de trechos sendo remontados
        self.marks: set[int] = set()  # marcas sendo recortadas
        self.videos: set[int] = set()  # vídeos da sessão com tarefa
        self.other = False  # outra tarefa da gravação
        for j in jobs:
            p = j.payload or {}
            if j.type.startswith("live."):
                if int(p.get("session_id") or 0) != row.id:
                    continue
                if j.type == "live.segment":
                    self.segments.add(int(p.get("index", -1)))
                elif j.type == "live.mark":
                    self.marks.add(int(p.get("n") or 0))
                elif j.type != "live.raw_cleanup":  # só apaga um bruto que já virou parte
                    self.other = True
            elif j.video_id in ids:
                self.videos.add(int(j.video_id))

    def mark_busy(self, m: dict) -> bool:
        if live.mark_status(m) not in ("waiting", "extracted"):
            return False
        vid = m.get("video_id")
        return int(m.get("n") or 0) in self.marks or (vid is not None and int(vid) in self.videos)

    def segment_busy(self, s: dict) -> bool:
        return s.get("state") == "processing" and int(s["index"]) in self.segments


def _active_jobs(db) -> list[Job]:
    return list(db.scalars(select(Job).where(Job.status.in_(ACTIVE))).all())


def _pending(row: LiveSession, videos: list[Video], act: _Activity) -> int:
    """Partes e marcas ainda sendo cortadas (só as que têm tarefa ativa)."""
    parts = sum(1 for s in (row.segments or []) if act.segment_busy(s))
    parts += sum(1 for v in videos if ((v.summary or {}).get("live") or {}).get("kind") == "segment"
                 and v.id in act.videos)
    marks = sum(1 for m in (row.marks or []) if act.mark_busy(m))
    return parts + marks


def live_out(db, row: LiveSession, full: bool = False, jobs: list[Job] | None = None) -> dict:
    videos = _videos(db, row)
    act = _Activity(row, videos, _active_jobs(db) if jobs is None else jobs)
    ids = [v.id for v in videos]
    counts: dict[int, tuple[int, int]] = {}
    if ids:
        for vid, total, ready in db.execute(
                select(Clip.video_id, func.count(Clip.id),
                       func.sum(case((Clip.status == "rendered", 1), else_=0)))
                .where(Clip.video_id.in_(ids)).group_by(Clip.video_id)):
            counts[vid] = (int(total or 0), int(ready or 0))
    folder = live.session_dir(row.id)
    out = {
        "id": row.id, "project_id": row.project_id, "title": row.title, "source_label": row.source_label,
        "status": row.status, "segment_seconds": row.segment_seconds, "overlap_seconds": row.overlap_seconds,
        "capture": row.capture or {"crop": None, "fps": 30},
        "elapsed": round(float(row.elapsed or 0), 1), "started_at": iso(row.started_at), "ended_at": iso(row.ended_at),
        "last_seen_at": iso(row.last_seen_at), "chat": row.chat,
        "marks": [live.mark_out(m) for m in (row.marks or [])], "segments": list(row.segments or []),
        "clips": sum(c[0] for c in counts.values()), "clips_ready": sum(c[1] for c in counts.values()),
        "has_files": bool(live.leftover_files(row.id, _sources(videos))),
        "raw_bytes": live.raw_bytes(row.id), "pending": _pending(row, videos, act),
    }
    if full:
        out["folder"] = str(folder)
        out["videos"] = [{
            "id": v.id, "title": v.title, "kind": ((v.summary or {}).get("live") or {}).get("kind", ""),
            "index": ((v.summary or {}).get("live") or {}).get("index"),
            "mark": ((v.summary or {}).get("live") or {}).get("mark"),
            "status": v.status, "stage": v.stage, "progress": v.progress, "error": v.error,
            "duration": v.duration, "clips": counts.get(v.id, (0, 0))[0], "clips_ready": counts.get(v.id, (0, 0))[1],
        } for v in videos]
    return out


class CropIn(BaseModel):
    """Area da live dentro da tela ou janela gravada, em fracoes (0 a 1)."""

    x: float = Field(ge=0, le=0.9)
    y: float = Field(ge=0, le=0.9)
    w: float = Field(ge=0.1, le=1)
    h: float = Field(ge=0.1, le=1)


class CaptureIn(BaseModel):
    crop: CropIn | None = None
    fps: int = Field(default=30, ge=15, le=60)


class LiveIn(BaseModel):
    project_id: int
    title: str = Field(min_length=1, max_length=200)
    source_label: str = Field(default="", max_length=300)
    segment_seconds: int = Field(default=600, ge=live.SEGMENT_MIN, le=live.SEGMENT_MAX)
    capture: CaptureIn | None = None
    rights_confirmed: bool = False
    chat_channel: str = Field(default="", max_length=60)  # login da Twitch (chat ao vivo, só leitura)
    chat_enabled: bool | None = None  # padrão: desligado na tela; ligado com link da Twitch
    # "screen": o programa grava a tela ou janela; "link": abre a live num player escondido e grava o que toca
    source_kind: str = Field(default="screen", pattern="^(screen|link)$")
    source_url: str = Field(default="", max_length=8192)  # o tamanho de verdade é conferido no livelink


def _chat_channel(raw: str) -> str:
    """Login da Twitch: aceita "#canal", "@canal" ou o link do canal."""
    name = raw.strip().lower().rstrip("/")
    for prefix in ("https://", "http://", "www.", "twitch.tv/", "m.twitch.tv/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    name = name.lstrip("#@")
    if name and not live.CHANNEL_RE.match(name):
        raise HTTPException(400, "Canal da Twitch inválido. Use o nome do canal, como aparece no link.")
    return name


@router.get("")
def list_lives(db: DbSession) -> list[dict]:
    rows = db.scalars(select(LiveSession).order_by(LiveSession.id.desc()).limit(50)).all()
    jobs = _active_jobs(db)
    return [live_out(db, r, jobs=jobs) for r in rows]


@router.post("")
def create_live(body: LiveIn, db: DbSession) -> dict:
    if db.get(Project, body.project_id) is None:
        raise HTTPException(400, "Projeto inexistente.")
    if not body.title.strip():
        raise HTTPException(400, "Dê um título à gravação.")
    if not body.rights_confirmed:
        raise HTTPException(400, "Confirme que a live é sua ou que você tem autorização para cortá-la.")
    link = None
    if body.source_kind == "link":
        try:
            link = livelink.parse(body.source_url)
        except livelink.LinkError as exc:
            raise HTTPException(400, str(exc)) from exc
    channel = _chat_channel(body.chat_channel)
    chat_enabled = bool(body.chat_enabled)
    if link and link["platform"] == "twitch":
        channel = channel or link["channel"]  # o chat da própria live do link
        chat_enabled = True if body.chat_enabled is None else body.chat_enabled
    chat_platform = "twitch"
    if link and link["platform"] == "youtube" and not channel:
        # chat público da própria live do YouTube (só leitura, sem login): vídeo, @canal ou channel/UC...
        target = link.get("video_id") or link.get("handle") or (
            f"channel/{link['channel_id']}" if link.get("channel_id") else "")
        if target:
            channel, chat_platform = str(target), "youtube"
            chat_enabled = True if body.chat_enabled is None else body.chat_enabled
    try:
        storage.check_storage(4 * 1024 ** 3)  # ~1 h de gravação em 1080p cabe com folga
    except PermanentError as exc:
        raise HTTPException(400, str(exc)) from exc
    ended = live.interrupt_others(db)  # só uma gravação por vez
    # a sobreposição cobre um momento marcado inteiro (1 min antes + 20 s depois) com folga
    overlap = int(min(120, max(90, body.segment_seconds // 5)))
    cap = body.capture or CaptureIn()
    crop = None
    if cap.crop is not None and link is None:  # no modo link o player já é só a live: nada a recortar
        c = cap.crop
        crop = {"x": round(c.x, 4), "y": round(c.y, 4), "w": round(min(c.w, 1 - c.x), 4),
                "h": round(min(c.h, 1 - c.y), 4)}
        if crop["w"] > 0.995 and crop["h"] > 0.995:
            crop = None  # a fonte inteira: nada a recortar
    chat = None
    if channel:
        chat = {"platform": chat_platform, "channel": channel, "enabled": chat_enabled, "status": "off",
                "messages": 0, "suggestions": 0, "error": ""}
    capture: dict = {"crop": crop, "fps": cap.fps}
    label = body.source_label.strip()
    if link is not None:
        capture = {"kind": "link", "url": link["url"], "platform": link["platform"], "crop": None, "fps": cap.fps,
                   **{k: link[k] for k in ("channel", "video_id", "handle", "channel_id") if k in link}}
        label = link["label"]
    row = LiveSession(id=live.reserve_session_id(db), project_id=body.project_id, title=body.title.strip(), source_label=label,
                      segment_seconds=body.segment_seconds, overlap_seconds=overlap, status="recording",
                      rights_confirmed=True, segments=[], marks=[], capture=capture,
                      chat=chat, last_seen_at=utcnow())
    db.add(row)
    db.commit()
    live.session_dir(row.id).mkdir(parents=True, exist_ok=True)
    for sid in ended:
        live.on_session_ended(sid)
    live.on_session_started(row.id)
    return live_out(db, row, full=True)


@router.get("/{session_id}")
def get_live(session_id: int, db: DbSession) -> dict:
    return live_out(db, _get(db, session_id), full=True)


@router.get("/{session_id}/clips")
def live_clips(session_id: int, db: DbSession) -> list[dict]:
    """Cortes de todos os vídeos da sessão, com o instante na live (`live_start`), o mais novo primeiro."""
    row = _get(db, session_id)
    videos = {v.id: v for v in _videos(db, row)}
    if not videos:
        return []
    sources = {int(m.get("n") or 0): m.get("source") or "key" for m in (row.marks or [])}
    out = []
    for c in db.scalars(select(Clip).where(Clip.video_id.in_(list(videos)))).all():
        lv = (videos[c.video_id].summary or {}).get("live") or {}
        is_mark = lv.get("kind") == "mark"
        n = int(lv.get("mark") or 0) if is_mark else None
        out.append({**clip_out(c), "live_start": round(float(lv.get("offset") or 0) + float(c.start), 2),
                    "origin": "mark" if is_mark else "segment", "mark_n": n, "video_id": c.video_id,
                    "mark_source": sources.get(n) if is_mark else None})
    out.sort(key=lambda x: (x["created_at"] or "", x["id"]), reverse=True)
    return out


def _started_again(revived: bool, row: LiveSession) -> None:
    if revived and row.status == "recording":
        live.on_session_started(row.id)  # o backend reiniciou e o programa deu sinal: o chat volta


MAX_ELAPSED = 7 * 24 * 3600  # relogio da gravacao: NaN, infinito e valores absurdos nao entram


class HeartbeatIn(BaseModel):
    elapsed: float = Field(default=0, ge=0, le=MAX_ELAPSED, allow_inf_nan=False)


@router.post("/{session_id}/heartbeat")
def post_heartbeat(session_id: int, body: HeartbeatIn, db: DbSession) -> dict:
    row = _get(db, session_id)
    revived = row.status == "orphan"
    try:
        status = live.heartbeat(db, row, body.elapsed)
    except live.LiveConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    _started_again(revived, row)
    return {"status": status}


@router.post("/{session_id}/resume")
def resume_live(session_id: int, db: DbSession) -> dict:
    row = _get(db, session_id)
    try:
        out, ended = live.resume(db, row)
    except live.LiveConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    for sid in ended:
        live.on_session_ended(sid)
    live.on_session_started(row.id)
    return out


class SegmentIn(BaseModel):
    index: int = Field(ge=0, le=100_000)
    file: str = Field(min_length=5, max_length=40)
    start: float = Field(ge=0, le=MAX_ELAPSED, allow_inf_nan=False)
    state: str = Field(pattern="^(open|closed|discarded)$")
    final: bool = False
    duration: float = Field(default=0, ge=0, le=MAX_ELAPSED, allow_inf_nan=False)
    damaged: bool = False  # o programa perdeu um pedaço deste trecho


@router.post("/{session_id}/segments")
def post_segment(session_id: int, body: SegmentIn, db: DbSession) -> dict:
    row = _get(db, session_id)
    revived = row.status == "orphan"
    try:
        queued = live.register_segment(db, row, index=body.index, name=body.file, start=body.start,
                                       state=body.state, final=body.final, duration=body.duration,
                                       damaged=body.damaged, seen=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    _started_again(revived, row)
    return {"ok": True, "queued": queued}


class MarkIn(BaseModel):
    t: float = Field(ge=0, le=MAX_ELAPSED, allow_inf_nan=False)
    before: float | None = Field(default=None, ge=0, le=3600, allow_inf_nan=False)
    after: float | None = Field(default=None, ge=0, le=3600, allow_inf_nan=False)
    label: str = Field(default="", max_length=200)
    source: str = Field(default="key", pattern="^(key|panel|tray|chat)$")
    client_id: str = Field(default="", max_length=64)


@router.post("/{session_id}/marks")
def post_mark(session_id: int, body: MarkIn, db: DbSession) -> dict:
    """Devolve {mark, merged, duplicate}; 409 se a gravação não está gravando (um reenvio do mesmo `client_id`
    ainda devolve a marca)."""
    row = _get(db, session_id)
    revived = row.status == "orphan"
    try:
        result = live.add_mark(db, row, body.t, before=body.before, after=body.after, label=body.label,
                               source=body.source, client_id=body.client_id, seen=True)
    except live.LiveConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    _started_again(revived, row)
    return result


class MarkPatch(BaseModel):
    label: str | None = Field(default=None, max_length=200)
    before: float | None = Field(default=None, ge=0, le=3600, allow_inf_nan=False)
    after: float | None = Field(default=None, ge=0, le=3600, allow_inf_nan=False)


def _mark_call(fn, db, session_id: int, n: int, **kw) -> dict:
    row = _get(db, session_id)
    try:
        mark = fn(db, row, n, **kw)
    except live.MarkNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except live.LiveConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return mark


@router.patch("/{session_id}/marks/{n}")
def patch_mark(session_id: int, n: int, body: MarkPatch, db: DbSession) -> dict:
    return _mark_call(live.update_mark, db, session_id, n, label=body.label, before=body.before, after=body.after)


@router.delete("/{session_id}/marks/{n}")
def delete_mark(session_id: int, n: int, db: DbSession) -> dict:
    """Desfaz o momento: cancela o recorte pendente. Se já virou vídeo, o vídeo fica."""
    return _mark_call(live.cancel_mark, db, session_id, n)


@router.post("/{session_id}/marks/{n}/accept")
def accept_mark(session_id: int, n: int, db: DbSession) -> dict:
    return _mark_call(live.accept_suggestion, db, session_id, n)


@router.post("/{session_id}/marks/{n}/dismiss")
def dismiss_mark(session_id: int, n: int, db: DbSession) -> dict:
    return _mark_call(live.dismiss_suggestion, db, session_id, n)


class StopIn(BaseModel):
    elapsed: float = Field(default=0, ge=0, le=MAX_ELAPSED, allow_inf_nan=False)
    status: str = Field(default="stopped", pattern="^(stopped|interrupted)$")


@router.post("/{session_id}/stop")
def stop_live(session_id: int, body: StopIn, db: DbSession) -> dict:
    row = _get(db, session_id)
    was_active = row.status in live.LIVE_ACTIVE
    if was_active:
        row.status, row.ended_at = body.status, utcnow()
    row.elapsed = max(float(row.elapsed or 0), body.elapsed)
    live.close_open_segments(db, row)  # o que o programa não chegou a fechar (queda no meio) também segue
    db.commit()
    if was_active:
        live.on_session_ended(row.id)
    return live_out(db, row, full=True)


def _busy_reason(db, row: LiveSession, videos: list[Video]) -> str:
    """Por que ainda não dá para apagar a gravação bruta (vazio = pode). Decide pelas tarefas ativas (M2)."""
    if row.status in live.LIVE_ACTIVE:
        return "Pare a gravação antes de apagar os arquivos."
    act = _Activity(row, videos, _active_jobs(db))
    if any(act.segment_busy(s) for s in (row.segments or [])):
        return "Ainda há partes da gravação sendo remontadas. Espere terminar."
    if any(act.mark_busy(m) for m in (row.marks or [])):
        return "Ainda há momentos marcados sendo cortados. Espere terminar."
    if act.other or act.segments or act.marks:
        return "Ainda há partes ou momentos da gravação sendo preparados. Espere terminar."
    if act.videos:
        return "Os vídeos desta gravação ainda estão sendo processados. Espere terminar."
    return ""


@router.delete("/{session_id}/files")
def delete_files(session_id: int, db: DbSession) -> dict:
    """Apaga a gravação bruta (os trechos). As partes e os cortes ficam na biblioteca."""
    row = _get(db, session_id)
    videos = _videos(db, row)
    reason = _busy_reason(db, row, videos)
    if reason:
        raise HTTPException(409, reason)
    live.remove_files(row.id, keep=_sources(videos))
    return live_out(db, row, full=True)


@router.delete("/{session_id}")
def delete_live(session_id: int, db: DbSession) -> dict:
    row = _get(db, session_id)
    if row.status in live.LIVE_ACTIVE:
        raise HTTPException(409, "Pare a gravação antes de excluí-la.")
    # os vídeos e cortes ficam na biblioteca, desligados da gravação (M1); as tarefas dela são canceladas
    jobs = live.forget_session(db, row)
    db.flush()
    folder = live.session_dir(row.id).resolve()
    keep = {Path(v.path) for v in db.scalars(select(Video).where(  # parte antiga que não deu para mover (em uso)
        Video.source_type == "live",
        func.json_extract(Video.summary, "$.live.deleted_session") == row.id)).all()
        if v.path and Path(v.path).resolve().parent == folder}
    db.delete(row)
    db.commit()
    for job in jobs:
        db.refresh(job)
        if job.status in ACTIVE:
            request_cancel(db, job)
    live.remove_files(session_id, keep=keep, everything=True)
    live.on_session_ended(session_id)
    return {"ok": True}
