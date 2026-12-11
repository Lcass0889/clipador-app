"""Processo trabalhador: consome a fila e roda o agendador.

Uso:  python -m clipador.worker

Duas faixas de execucao:
- heavy : transcricao, analise e render (uma por vez, para nao disputar a GPU);
- light : publicacao, pesquisa, metricas e manutencao.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time

from .config import get_settings
from .db import init_db, session_scope
from .jobs import queue
from .profiles import ensure_base_profiles

log = logging.getLogger("clipador.worker")
_stop = threading.Event()


def register_handlers() -> None:
    """Importa os modulos que registram handlers na fila."""
    from . import live, maintenance, pipeline  # noqa: F401
    from . import local_ai  # noqa: F401
    from .stories import pipeline as stories_pipeline  # noqa: F401
    from .publish import scheduler  # noqa: F401


def _loop(name: str, lanes: tuple[str, ...]) -> None:
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{name}"
    idle = 0.0
    while not _stop.is_set():
        try:
            job_id = queue.claim(worker_id, lanes)
        except Exception:  # noqa: BLE001
            log.exception("falha ao reservar tarefa")
            _stop.wait(2.0)
            continue
        if job_id is None:
            idle = min(2.0, idle + 0.25)
            _stop.wait(idle)
            continue
        idle = 0.0
        beat_stop = threading.Event()

        def heartbeat(jid: int = job_id, stop: threading.Event = beat_stop) -> None:
            from sqlalchemy import update

            from .db import utcnow
            from .models import Job

            while not stop.wait(20):
                try:
                    with session_scope() as db:
                        db.execute(update(Job).where(Job.id == jid, Job.status == "running")
                                   .values(heartbeat_at=utcnow()))
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=heartbeat, daemon=True).start()
        try:
            status = queue.run_job(job_id)
            log.info("tarefa %s -> %s", job_id, status)
        except Exception:  # noqa: BLE001
            log.exception("erro inesperado na tarefa %s", job_id)
        finally:
            beat_stop.set()


def _scheduler_loop() -> None:
    from .publish.scheduler import tick

    while not _stop.is_set():
        try:
            tick()
        except Exception:  # noqa: BLE001
            log.exception("falha no agendador")
        try:
            from .idle_shutdown import check as idle_check

            idle_check()
        except Exception:  # noqa: BLE001
            log.exception("falha ao conferir o desligamento ao fim da fila")
        _stop.wait(20)


def run(install_signals: bool = True) -> None:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(settings.logs_dir / "worker.log", encoding="utf-8")])
    for noisy in ("httpx", "httpx2", "httpcore", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # URLs podem conter chaves/tokens: fora dos logs
    init_db()
    register_handlers()
    with session_scope() as db:
        ensure_base_profiles(db)
    # tarefas que ficaram "running" de uma execucao anterior voltam para a fila imediatamente
    recovered = queue.recover_stale(stale_after=0 if os.environ.get("CLIPADOR_RECOVER_ALL", "1") == "1" else 180)
    if recovered:
        log.info("%s tarefa(s) retomada(s) após reinicialização", recovered)
    threads = [threading.Thread(target=_loop, args=("heavy", ("heavy",)), daemon=True, name="heavy")]
    for i in range(max(1, settings.worker_concurrency)):
        threads.append(threading.Thread(target=_loop, args=(f"light{i}", ("light",)), daemon=True,
                                        name=f"light{i}"))
    threads.append(threading.Thread(target=_scheduler_loop, daemon=True, name="scheduler"))
    for t in threads:
        t.start()
    if install_signals:
        signal.signal(signal.SIGINT, lambda *_: _stop.set())
        signal.signal(signal.SIGTERM, lambda *_: _stop.set())
    log.info("worker iniciado (%s threads)", len(threads))
    try:
        while not _stop.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        _stop.set()
    log.info("worker encerrando")


if __name__ == "__main__":
    run()
