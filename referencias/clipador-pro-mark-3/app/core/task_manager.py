import os
import shutil
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional

from app.core.config import TEMP_DIR
from app.core.logger import get_logger

logger = get_logger("task_manager")


@dataclass
class JobRecord:
    job_id: str
    name: str
    module: str
    status: str = "running"  # running, completed, failed, cancelled
    stage: str = "Iniciando"
    progress: float = 0.0
    started_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    error_message: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event)
    temp_dir: Optional[Path] = None


class TaskManager:
    """Gerencia execucao concorrente, diretorios temporarios isolados, cancelamento e desligamento seguro."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, JobRecord] = {}

    def create_job(self, name: str, module: str) -> JobRecord:
        job_id = f"{module}_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        job_temp = TEMP_DIR / f"job_{job_id}"
        job_temp.mkdir(parents=True, exist_ok=True)
        record = JobRecord(job_id=job_id, name=name, module=module, temp_dir=job_temp)
        with self._lock:
            self._jobs[job_id] = record
        logger.info("Job criado: %s (%s) | temp=%s", job_id, name, job_temp)
        return record

    def update_stage(self, job_id: str, stage: str, progress: Optional[float] = None) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.stage = stage
                if progress is not None:
                    job.progress = max(0.0, min(100.0, float(progress)))

    def request_cancel(self, job_id: Optional[str] = None) -> int:
        count = 0
        with self._lock:
            for jid, job in self._jobs.items():
                if job.status == "running" and (job_id is None or jid == job_id):
                    job.cancel_event.set()
                    job.stage = "Cancelamento solicitado..."
                    count += 1
        logger.warning("Cancelamento solicitado para %d tarefa(s).", count)
        return count

    def finish_job(self, job_id: str, status: str, error_message: str = "") -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job.status = status
                job.finished_at = time.time()
                job.error_message = error_message
                if status == "completed":
                    job.progress = 100.0
        logger.info("Job finalizado: %s | status=%s | erro=%s", job_id, status, error_message or "-")

    def cleanup_job_temp(self, job: JobRecord) -> None:
        if job.temp_dir and job.temp_dir.exists():
            try:
                shutil.rmtree(job.temp_dir, ignore_errors=False)
                logger.debug("Temp isolado removido: %s", job.temp_dir)
            except Exception as exc:
                logger.warning("Falha parcial ao limpar temp %s: %s", job.temp_dir, exc)
                shutil.rmtree(job.temp_dir, ignore_errors=True)

    @contextmanager
    def job_context(self, name: str, module: str):
        job = self.create_job(name, module)
        try:
            yield job
        except InterruptedError as exc:
            self.finish_job(job.job_id, "cancelled", str(exc))
            raise
        except Exception as exc:
            self.finish_job(job.job_id, "failed", str(exc))
            raise
        finally:
            self.cleanup_job_temp(job)

    def has_active_jobs(self, exclude_job_id: Optional[str] = None) -> bool:
        with self._lock:
            return any(
                j.status == "running" and j.job_id != exclude_job_id
                for j in self._jobs.values()
            )

    def can_auto_shutdown(self, current_job: JobRecord, had_errors: bool) -> tuple[bool, str]:
        if current_job.cancel_event.is_set() or current_job.status == "cancelled":
            return False, "Desligamento cancelado: a tarefa foi interrompida pelo usuário."
        if had_errors or current_job.status == "failed":
            return False, "Desligamento bloqueado: houve erros ou renderizações incompletas."
        if self.has_active_jobs(exclude_job_id=current_job.job_id):
            return False, "Desligamento adiado: existem outras tarefas em andamento."
        return True, "Todas as tarefas concluídas com sucesso sem pendências."

    def list_jobs_summary(self) -> list[list[str]]:
        with self._lock:
            rows = []
            for j in reversed(list(self._jobs.values())[-30:]):
                dur = (j.finished_at or time.time()) - j.started_at
                rows.append([
                    j.job_id,
                    j.module,
                    j.name,
                    j.status,
                    f"{j.progress:.0f}%",
                    j.stage,
                    f"{dur:.1f}s",
                ])
            return rows or [["-", "-", "Nenhuma tarefa executada nesta sessão", "-", "-", "-", "-"]]


TASK_MANAGER = TaskManager()


def trigger_pc_shutdown(delay_seconds: int = 60) -> tuple[bool, str]:
    if os.name != "nt":
        logger.info("Simulação de desligamento (ambiente não-Windows): shutdown /s /t %d", delay_seconds)
        return False, "Desligamento automático disponível apenas no Windows."
    res = subprocess.run(["shutdown", "/s", "/t", str(int(delay_seconds))], capture_output=True, text=True, check=False)
    if res.returncode == 0:
        logger.warning("Desligamento do Windows agendado para %d segundos.", delay_seconds)
        return True, f"Desligamento agendado em {delay_seconds}s. Use 'Cancelar Desligamento' se precisar."
    err = res.stderr.strip() or res.stdout.strip()
    logger.error("Falha ao agendar desligamento: %s", err)
    return False, f"Não foi possível agendar desligamento: {err}"


def cancel_pc_shutdown() -> str:
    if os.name != "nt":
        return "Cancelamento de desligamento aplicável apenas ao Windows."
    res = subprocess.run(["shutdown", "/a"], capture_output=True, text=True, check=False)
    if res.returncode == 0:
        logger.info("Desligamento automático do Windows cancelado pelo usuário.")
        return "✅ Desligamento automático cancelado!"
    return "ℹ️ Nenhum desligamento pendente no sistema."
