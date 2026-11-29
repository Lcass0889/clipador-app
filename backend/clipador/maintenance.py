"""Tarefas periodicas: limpeza de temporarios, atualizacao de referencias e sessoes vencidas."""

from __future__ import annotations

import time
from datetime import timedelta

from sqlalchemy import delete, select

from . import storage
from .config import get_settings
from .db import session_scope, utcnow
from .jobs.queue import JobContext, PermanentError, enqueue, handler
from .models import AuthSession, Clip, Job, Notification, Project, ReferenceVideo, Video
from .notify import notify
from .pipeline import prefs_of
from .research.service import purge_old_references, refresh_references
from .research.youtube import QuotaExceeded, ResearchError

ORPHAN_MIN_AGE_SECONDS = 3600


def sweep_orphans() -> int:
    """Apaga pastas data/videos/<id> e data/clips/<id> cujo registro nao existe mais.

    Sobram quando uma exclusao nao consegue apagar um arquivo ainda aberto (FFmpeg no Windows). Pastas mexidas
    ha pouco ficam de fora: num envio, a pasta e criada instantes antes de o registro ser gravado.
    """
    s = get_settings()
    with session_scope() as db:
        known = ((s.videos_dir, set(db.scalars(select(Video.id)).all())),
                 (s.clips_dir, set(db.scalars(select(Clip.id)).all())))
    cutoff = time.time() - ORPHAN_MIN_AGE_SECONDS
    removed = 0
    for root, ids in known:
        for item in root.iterdir() if root.exists() else []:
            try:
                if not item.is_dir() or not item.name.isdigit() or int(item.name) in ids:
                    continue
                if item.stat().st_mtime > cutoff:
                    continue
            except (OSError, ValueError):
                continue
            if storage.remove_tree(item):  # recusa qualquer caminho fora da pasta de dados
                removed += 1
    return removed


@handler("maintenance.cleanup", lane="light", max_attempts=1)
def cleanup(ctx: JobContext) -> None:
    freed = storage.cleanup_temp()
    sweep_orphans()
    purge_old_references()
    with session_scope() as db:
        db.execute(delete(AuthSession).where(AuthSession.expires_at < utcnow()))
        old = utcnow() - timedelta(days=30)
        db.execute(delete(Job).where(Job.status.in_(("succeeded", "cancelled")), Job.finished_at < old))
        db.execute(delete(Notification).where(Notification.read.is_(True), Notification.created_at < old))
    usage = storage.storage_usage()
    if usage["used_bytes"] > usage["limit_bytes"] * 0.9:
        notify(None, "action", "Armazenamento quase cheio",
               f"O Clipador está usando {usage['used_bytes'] / 1024 ** 3:.1f} GB de "
               f"{usage['limit_bytes'] / 1024 ** 3:.0f} GB. Exclua vídeos ou cortes antigos.", "/configuracoes",
               "storage-high")
    ctx.progress(1.0, f"{freed / 1024 ** 2:.0f} MB de temporários removidos", force=True)


@handler("references.refresh", lane="light", max_attempts=2)
def refresh(ctx: JobContext) -> None:
    game, language = str(ctx.payload.get("game", "")), str(ctx.payload.get("language", "pt"))
    ctx.progress(0.05, f"Pesquisando Shorts de {game}", force=True)
    try:
        result = refresh_references(game, language, is_cancelled=ctx.is_cancelled)
    except QuotaExceeded as exc:
        raise PermanentError(str(exc)) from exc
    except ResearchError as exc:
        raise PermanentError(str(exc), needs_action="não configurada" in str(exc)) from exc
    ctx.progress(1.0, f"{result['kept']} referências analisadas", force=True)


@handler("references.refresh_all", lane="light", max_attempts=1)
def refresh_all(ctx: JobContext) -> None:
    """Atualiza as referencias dos projetos cuja frequencia configurada ja venceu."""
    from .config import get_settings

    if not get_settings().youtube_api_key:
        return
    with session_scope() as db:
        projects = [(p.game, (p.language or "pt")[:2], int(prefs_of(p)["reference_refresh_days"]))
                    for p in db.scalars(select(Project)).all() if p.game]
        todo: list[tuple[str, str]] = []
        for game, lang, days in projects:
            newest = db.scalar(select(ReferenceVideo.fetched_at).where(
                ReferenceVideo.game == game, ReferenceVideo.language == lang)
                .order_by(ReferenceVideo.fetched_at.desc()).limit(1))
            if newest is None or newest < utcnow() - timedelta(days=max(1, min(30, days))):
                todo.append((game, lang))
        for game, lang in dict.fromkeys(todo):
            enqueue(db, "references.refresh", {"game": game, "language": lang},
                    dedupe_key=f"references:{game}:{lang}", priority=210)
