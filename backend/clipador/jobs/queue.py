"""Fila de tarefas persistente em SQLite.

Garantias:
- Persistencia: tudo fica na tabela `jobs`; reiniciar o processo nao perde tarefas.
- Sem duplicatas: `dedupe_key` impede duas tarefas ativas para o mesmo trabalho.
- Recuperacao: tarefas "running" sem heartbeat recente voltam para a fila (ou falham ao esgotar tentativas).
- Cancelamento seguro: o handler consulta `check_cancel()` e o FFmpeg em andamento e encerrado.
- Tentativas controladas: backoff exponencial ate `max_attempts`.
"""

from __future__ import annotations

import os
import socket
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from ..db import get_engine, session_scope, utcnow
from ..models import Job

ACTIVE = ("queued", "running")
STALE_AFTER_SECONDS = 180


class JobCancelled(Exception):
    """Levantada dentro de um handler quando o usuario pediu cancelamento."""


class PermanentError(Exception):
    """Falha que nao adianta tentar de novo (arquivo invalido, credencial ausente...)."""

    def __init__(self, message: str, *, needs_action: bool = False):
        super().__init__(message)
        self.needs_action = needs_action


class RetryLater(Exception):
    """Pede novo agendamento sem contar como falha (ex.: limite diario atingido)."""

    def __init__(self, message: str, delay_seconds: int):
        super().__init__(message)
        self.delay_seconds = delay_seconds


@dataclass
class HandlerSpec:
    func: Callable[[JobContext], Any]
    lane: str
    max_attempts: int


HANDLERS: dict[str, HandlerSpec] = {}


def handler(job_type: str, *, lane: str = "light", max_attempts: int = 3):
    def deco(func: Callable[[JobContext], Any]):
        HANDLERS[job_type] = HandlerSpec(func=func, lane=lane, max_attempts=max_attempts)
        return func

    return deco


def enqueue(
    db: Session,
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    dedupe_key: str = "",
    priority: int = 100,
    max_attempts: int | None = None,
    run_after: datetime | None = None,
    video_id: int | None = None,
    clip_id: int | None = None,
) -> Job:
    """Cria a tarefa; se ja houver uma ativa com a mesma `dedupe_key`, devolve a existente."""
    if dedupe_key:
        existing = db.scalars(
            select(Job).where(Job.dedupe_key == dedupe_key, Job.status.in_(ACTIVE)).limit(1)
        ).first()
        if existing:
            return existing
    spec = HANDLERS.get(job_type)
    job = Job(
        type=job_type,
        payload=payload or {},
        dedupe_key=dedupe_key,
        priority=priority,
        max_attempts=max_attempts or (spec.max_attempts if spec else 3),
        run_after=run_after or utcnow(),
        video_id=video_id,
        clip_id=clip_id,
    )
    db.add(job)
    db.commit()
    return job


def claim(worker_id: str, lanes: tuple[str, ...]) -> int | None:
    """Reserva atomicamente a proxima tarefa das faixas indicadas (um unico UPDATE no SQLite)."""
    types = [t for t, spec in HANDLERS.items() if spec.lane in lanes]
    if not types:
        return None
    now = utcnow()
    placeholders = ", ".join(f":t{i}" for i in range(len(types)))
    params: dict[str, Any] = {f"t{i}": t for i, t in enumerate(types)}
    params.update(worker=worker_id, now=now)
    sql = text(
        f"""
        UPDATE jobs
           SET status = 'running', locked_by = :worker, heartbeat_at = :now,
               started_at = :now, attempts = attempts + 1, error = '', cancel_requested = 0
         WHERE id = (
               SELECT id FROM jobs
                WHERE status = 'queued' AND run_after <= :now AND type IN ({placeholders})
                ORDER BY priority ASC, id ASC LIMIT 1)
        RETURNING id
        """
    )
    with get_engine().begin() as conn:
        row = conn.execute(sql, params).first()
    return int(row[0]) if row else None


def recover_stale(stale_after: int = STALE_AFTER_SECONDS) -> int:
    """Devolve a fila tarefas orfas (processo morreu). Chamado na inicializacao e periodicamente."""
    cutoff = utcnow() - timedelta(seconds=stale_after)
    recovered = 0
    ended: list[tuple[JobContext, str, str]] = []  # tarefas que terminaram aqui, sem passar por run_job
    with session_scope() as db:
        rows = db.scalars(
            select(Job).where(Job.status == "running", (Job.heartbeat_at.is_(None)) | (Job.heartbeat_at < cutoff))
        ).all()
        for job in rows:
            recovered += 1
            if job.cancel_requested:
                job.status = "cancelled"
                job.finished_at = utcnow()
                ended.append((_context_of(job), "cancelled", ""))
            elif job.attempts >= job.max_attempts:
                job.status = "failed"
                job.error = "A tarefa foi interrompida repetidas vezes (o processo reiniciou durante a execução)."
                job.finished_at = utcnow()
                ended.append((_context_of(job), "failed", job.error))
            else:
                job.status = "queued"
                job.locked_by = ""
                job.stage = "Retomando após reinicialização"
                job.run_after = utcnow()
    # so depois de gravar: os ganchos abrem a propria transacao para refletir o desfecho no video/corte/publicacao
    for ctx, status, message in ended:
        _notify_hook(ctx, status, message)
    return recovered


def request_cancel(db: Session, job: Job) -> None:
    was_queued = job.status == "queued"
    if was_queued:
        job.status = "cancelled"
        job.finished_at = utcnow()
    elif job.status == "running":
        job.cancel_requested = True
    ctx = _context_of(job) if was_queued else None
    db.commit()
    if ctx is not None:
        # a tarefa nunca vai rodar: sem isto o video/corte ficaria "processando" a espera dela
        _notify_hook(ctx, "cancelled", "")


ORPHAN_AFTER_SECONDS = 60  # tres batidas de 20 s perdidas (worker._loop)


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel32.GetLastError() == 5  # acesso negado: o processo existe
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def worker_alive(locked_by: str) -> bool | None:
    """O trabalhador que reservou a tarefa ainda existe? (None quando nao da para saber: outra maquina ou outro
    formato de identificador). O identificador e "maquina:pid:faixa" (worker._loop)."""
    parts = (locked_by or "").split(":")
    if len(parts) < 3 or parts[0] != socket.gethostname() or not parts[1].isdigit():
        return None
    return _pid_alive(int(parts[1]))


def close_orphans(db: Session, *, video_id: int | None = None, clip_id: int | None = None) -> int:
    """Encerra como canceladas as tarefas "running" com cancelamento pedido cujo trabalhador ja nao existe (processo
    encerrado ou sem batida ha mais de um minuto). Ninguem mais vai ler o pedido de cancelamento delas: sem isto a
    tarefa ficava "running" no painel e a exclusao esperava o limite de tempo inteiro."""
    q = select(Job).where(Job.status == "running", Job.cancel_requested.is_(True))
    if video_id is not None:
        q = q.where(Job.video_id == video_id)
    if clip_id is not None:
        q = q.where(Job.clip_id == clip_id)
    cutoff = utcnow() - timedelta(seconds=ORPHAN_AFTER_SECONDS)
    ended: list[JobContext] = []
    for job in db.scalars(q).all():
        stale = job.heartbeat_at is None or job.heartbeat_at < cutoff
        if worker_alive(job.locked_by) is False or stale:
            job.status, job.finished_at = "cancelled", utcnow()
            job.error = "Cancelada: o processo que executava a tarefa não estava mais ativo."
            ended.append(_context_of(job))
    db.commit()
    for ctx in ended:
        _notify_hook(ctx, "cancelled", "")
    return len(ended)


def cancel_for(db: Session, *, video_id: int | None = None, clip_id: int | None = None,
               job_type: str | None = None) -> int:
    q = select(Job).where(Job.status.in_(ACTIVE))
    if video_id is not None:
        q = q.where(Job.video_id == video_id)
    if clip_id is not None:
        q = q.where(Job.clip_id == clip_id)
    if job_type is not None:
        q = q.where(Job.type == job_type)
    jobs = db.scalars(q).all()
    for job in jobs:
        request_cancel(db, job)
    return len(jobs)


class JobContext:
    """Passado aos handlers: progresso, cancelamento e acesso ao payload."""

    def __init__(self, job_id: int, job_type: str, payload: dict[str, Any], attempts: int, max_attempts: int):
        self.job_id = job_id
        self.type = job_type
        self.payload = payload
        self.attempts = attempts
        self.max_attempts = max_attempts
        self._last_write = 0.0
        self._cancelled = False

    def progress(self, fraction: float, stage: str | None = None, *, force: bool = False) -> None:
        """Atualiza progresso/heartbeat (no maximo ~1x por segundo) e verifica cancelamento."""
        import time

        now = time.monotonic()
        if not force and now - self._last_write < 1.0:
            return
        self._last_write = now
        values: dict[str, Any] = {"progress": max(0.0, min(1.0, fraction)), "heartbeat_at": utcnow()}
        if stage is not None:
            values["stage"] = stage[:200]
        with session_scope() as db:
            db.execute(update(Job).where(Job.id == self.job_id).values(**values))
            flag = db.scalar(select(Job.cancel_requested).where(Job.id == self.job_id))
        if flag:
            self._cancelled = True
            raise JobCancelled()

    def is_cancelled(self) -> bool:
        if self._cancelled:
            return True
        with session_scope() as db:
            self._cancelled = bool(db.scalar(select(Job.cancel_requested).where(Job.id == self.job_id)))
        return self._cancelled

    def check_cancel(self) -> None:
        if self.is_cancelled():
            raise JobCancelled()


def _context_of(job: Job) -> JobContext:
    return JobContext(job.id, job.type, dict(job.payload or {}), job.attempts, job.max_attempts)


def backoff_seconds(attempts: int) -> int:
    return min(30 * (2 ** max(0, attempts - 1)), 1800)


def run_job(job_id: int) -> str:
    """Executa uma tarefa ja reservada e grava o desfecho. Devolve o status final."""
    with session_scope() as db:
        job = db.get(Job, job_id)
        if job is None:
            return "missing"
        ctx = JobContext(job.id, job.type, dict(job.payload or {}), job.attempts, job.max_attempts)
        spec = HANDLERS.get(job.type)

    if spec is None:
        _finish(job_id, "failed", error=f"Tipo de tarefa desconhecido: {ctx.type}")
        return "failed"

    try:
        spec.func(ctx)
    except JobCancelled:
        _finish(job_id, "cancelled", error="Cancelada pelo usuário.")
        _notify_hook(ctx, "cancelled", "")
        return "cancelled"
    except RetryLater as exc:
        with session_scope() as db:
            job = db.get(Job, job_id)
            if job:
                job.status = "queued"
                job.attempts = max(0, job.attempts - 1)
                job.run_after = utcnow() + timedelta(seconds=exc.delay_seconds)
                job.stage = str(exc)[:200]
                job.locked_by = ""
        return "queued"
    except PermanentError as exc:
        _finish(job_id, "failed", error=str(exc), detail=traceback.format_exc())
        _notify_hook(ctx, "failed", str(exc), needs_action=exc.needs_action)
        return "failed"
    except Exception as exc:  # noqa: BLE001
        message = friendly_error(exc)
        if ctx.attempts < ctx.max_attempts:
            with session_scope() as db:
                job = db.get(Job, job_id)
                if job:
                    job.status = "queued"
                    job.locked_by = ""
                    job.error = message
                    job.error_detail = traceback.format_exc()[-6000:]
                    job.run_after = utcnow() + timedelta(seconds=backoff_seconds(ctx.attempts))
                    job.stage = f"Nova tentativa agendada ({ctx.attempts}/{ctx.max_attempts})"
            return "queued"
        _finish(job_id, "failed", error=message, detail=traceback.format_exc())
        _notify_hook(ctx, "failed", message)
        return "failed"
    else:
        _finish(job_id, "succeeded")
        return "succeeded"


def _finish(job_id: int, status: str, *, error: str = "", detail: str = "") -> None:
    with session_scope() as db:
        job = db.get(Job, job_id)
        if not job:
            return
        job.status = status
        job.finished_at = utcnow()
        job.locked_by = ""
        if status == "succeeded":
            job.progress = 1.0
            job.error = ""
        else:
            job.error = error[:2000]
            job.error_detail = detail[-6000:]


# Ganchos registrados por outros modulos para refletir falhas no video/corte/publicacao.
FAILURE_HOOKS: list[Callable[[JobContext, str, str, bool], None]] = []


def _notify_hook(ctx: JobContext, status: str, message: str, needs_action: bool = False) -> None:
    for hook in FAILURE_HOOKS:
        try:
            hook(ctx, status, message, needs_action)
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def friendly_error(exc: Exception) -> str:
    """Traduz excecoes tecnicas para mensagens que o usuario entende."""
    from ..media.ffmpeg import FFmpegError

    name = type(exc).__name__
    text_ = str(exc)
    if isinstance(exc, FFmpegError):
        return f"O FFmpeg não conseguiu processar o vídeo: {exc.summary}"
    if isinstance(exc, FileNotFoundError):
        return f"Arquivo não encontrado: {getattr(exc, 'filename', None) or text_}"
    if isinstance(exc, PermissionError):
        return "Sem permissão para acessar um arquivo (ele pode estar aberto em outro programa)."
    if isinstance(exc, MemoryError):
        return "Faltou memória para concluir a tarefa. Feche outros programas ou reduza a duração do vídeo."
    if "CUDA" in text_ or "cudnn" in text_.lower() or "out of memory" in text_.lower():
        return "A placa de vídeo ficou sem memória ou o driver CUDA falhou. A tarefa será repetida usando a CPU."
    if isinstance(exc, (ConnectionError, TimeoutError)) or name in {
            "ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "RemoteProtocolError", "ReadError"}:
        return "Falha de conexão com um serviço externo. Verifique a internet; a tarefa será repetida."
    return f"{name}: {text_}"[:600]
