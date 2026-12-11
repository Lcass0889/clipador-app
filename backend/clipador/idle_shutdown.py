"""Desligar o PC quando a fila terminar (do Clipador Pro Mark 3, opcional e de uma vez so).

Regras de seguranca:
- so e armado pelo usuario, e so quando ha trabalho na fila para esperar;
- desliga apenas se TODO o trabalho terminou sem falha nem cancelamento depois de armado; senao, desarma e avisa;
- o Windows recebe "shutdown /s /t 120": dois minutos de aviso, cancelaveis pelo painel (ou "shutdown /a");
- dispara uma vez e desarma.

Trabalho = renderizacao, transcricao, analise, historias, importacao por link e download de modelos. Tarefas
periodicas (metricas, pesquisa, manutencao, publicacao) nao seguram nem disparam o desligamento.
"""

from __future__ import annotations

import logging
import os
import subprocess
from datetime import datetime

from sqlalchemy import select

from .db import session_scope, utcnow
from .jobs.queue import HANDLERS
from .models import Job

log = logging.getLogger("clipador.idle_shutdown")
KEY = "shutdown_when_idle"
DELAY_SECONDS = 120
EXTRA_WORK = {"video.import_url", "ollama.pull", "story.produce"}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def work_types() -> set[str]:
    return {t for t, spec in HANDLERS.items() if spec.lane == "heavy"} | EXTRA_WORK


def _get(db) -> dict:
    from .publish.scheduler import get_setting

    return dict(get_setting(db, KEY, {}) or {})


def _set(db, value: dict) -> None:
    from .publish.scheduler import set_setting

    set_setting(db, KEY, value)


def active_work(db) -> int:
    return len(db.scalars(select(Job.id).where(Job.type.in_(work_types()),
                                               Job.status.in_(("queued", "running")))).all())


def state() -> dict:
    with session_scope() as db:
        st = _get(db)
        return {"armed": bool(st.get("armed")), "armed_at": st.get("armed_at"), "fired_at": st.get("fired_at"),
                "pending": active_work(db), "delay_seconds": DELAY_SECONDS}


def arm(on: bool) -> dict:
    """Arma (ou desarma). Armar com a fila vazia e recusado: desligaria na hora."""
    with session_scope() as db:
        if on and active_work(db) == 0:
            raise ValueError("Não há nada na fila para esperar: adicione um vídeo ou uma história primeiro.")
        st = _get(db)
        st.update({"armed": on, "armed_at": utcnow().isoformat() if on else None})
        _set(db, st)
    return state()


def _run_shutdown(args: list[str]) -> bool:
    if os.name != "nt" or os.environ.get("CLIPADOR_SHUTDOWN_DRY_RUN") == "1":
        log.warning("desligamento simulado: shutdown %s", " ".join(args))
        return True
    try:
        r = subprocess.run(["shutdown", *args], capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
                           timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def cancel_pending() -> bool:
    """Cancela um desligamento ja agendado no Windows (shutdown /a)."""
    ok = _run_shutdown(["/a"])
    with session_scope() as db:
        st = _get(db)
        st["fired_at"] = None
        _set(db, st)
    return ok


def check() -> str:
    """Chamado pelo agendador a cada ~20 s. Devolve o que fez: idle | waiting | fired | aborted."""
    from .notify import notify

    with session_scope() as db:
        st = _get(db)
        if not st.get("armed"):
            return "idle"
        if active_work(db):
            return "waiting"
        since = datetime.fromisoformat(st["armed_at"]) if st.get("armed_at") else utcnow()
        bad = db.scalars(select(Job).where(Job.type.in_(work_types()), Job.status.in_(("failed", "cancelled")),
                                           Job.finished_at.is_not(None), Job.finished_at >= since).limit(1)).first()
        st["armed"] = False
        if bad is not None:
            _set(db, st)
            notify(db, "warning", "O PC não foi desligado",
                   "Uma tarefa falhou ou foi cancelada depois que você pediu para desligar; confira a fila de tarefas.",
                   link="/tarefas")
            return "aborted"
        ok = _run_shutdown(["/s", "/t", str(DELAY_SECONDS), "/c",
                            "Clipador: a fila terminou. O computador vai desligar em 2 minutos."])
        st["fired_at"] = utcnow().isoformat() if ok else None
        _set(db, st)
        notify(db, "action" if ok else "warning",
               "O PC vai desligar em 2 minutos" if ok else "Não foi possível desligar o PC",
               "A fila terminou sem erros. Cancele em Tarefas se ainda for usar o computador." if ok else
               "O Windows recusou o pedido de desligamento.", link="/tarefas")
        return "fired" if ok else "aborted"
