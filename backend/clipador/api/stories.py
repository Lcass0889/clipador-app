"""Fabrica de Historias, IA local (hardware e modelos do Ollama) e desligar o PC ao fim da fila.

Recursos trazidos do Clipador Pro Mark 3 para dentro do Clipador.
"""

from __future__ import annotations

import re
import shutil
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from .. import idle_shutdown, local_ai
from ..ai import llm
from ..config import get_settings
from ..jobs.queue import enqueue, request_cancel
from ..media.ffmpeg import FFmpegError, probe
from ..models import Job, Story
from ..security import DbSession, get_current_user
from ..stories import render as story_render
from ..stories import voices, writer
from .serializers import iso

router = APIRouter(prefix="/api", tags=["historias"], dependencies=[Depends(get_current_user)])
MAX_BACKGROUND_MB = 1500


# ============================================================================ historias
def _job_info(db, s: Story) -> dict | None:
    if not s.job_id:
        return None
    j = db.get(Job, s.job_id)
    if j is None:
        return None
    return {"id": j.id, "status": j.status, "progress": j.progress, "stage": j.stage, "error": j.error}


def story_out(db, s: Story) -> dict:
    outs = dict(s.outputs or {})
    cuts = [{k: v for k, v in c.items() if k != "path"} for c in outs.get("cuts", [])]
    status = s.status
    job = _job_info(db, s)
    if status in ("queued", "running") and job and job["status"] in ("failed", "cancelled"):
        status = job["status"]  # a tarefa acabou sem passar pelo handler (ex.: cancelada ainda na fila)
    return {
        "id": s.id, "title": s.title, "status": status, "params": s.params or {}, "synopsis": s.synopsis,
        "description": s.description, "hashtags": s.hashtags, "duration": s.duration, "words": s.words,
        "engine": s.engine, "ai_model": s.ai_model, "error": s.error or (job or {}).get("error", ""),
        "job": job, "has_full": bool(outs.get("full")), "cuts": cuts, "export_dir": outs.get("export_dir", ""),
        "created_at": iso(s.created_at), "finished_at": iso(s.finished_at),
    }


@router.get("/stories/options")
def story_options() -> dict:
    info = llm.resolve()
    return {
        "genres": [{"id": k, "label": v} for k, v in writer.NICHES.items()],
        "voices": [{"id": v.id, "label": v.label, "engine": v.engine, "gender": v.gender, "online": v.online,
                    "installed": voices.installed(v), "download_mb": v.download_mb} for v in voices.VOICES],
        "default_voice": voices.DEFAULT_VOICE,
        "caption_styles": [{"id": k, "label": v[0]} for k, v in story_render.CAPTION_STYLES.items()],
        "backgrounds": [{"name": p.name, "size_mb": round(p.stat().st_size / 2**20, 1)}
                        for p in story_render.list_backgrounds()],
        "ai": {"provider": info.provider, "model": info.model, "detail": info.detail},
    }


@router.get("/stories")
def list_stories(db: DbSession) -> list[dict]:
    rows = db.scalars(select(Story).order_by(Story.id.desc()).limit(100)).all()
    return [story_out(db, s) for s in rows]


class StoryIn(BaseModel):
    genre: str = Field("drama", max_length=300)
    premise: str = Field("", max_length=1500)
    voice: str = Field(voices.DEFAULT_VOICE, max_length=80)
    speed: float = Field(1.1, ge=0.8, le=1.4)
    minutes: float = Field(15, ge=3, le=45)
    cuts: int = Field(5, ge=0, le=10)
    allow_online: bool = True
    caption_style: str = Field("karaoke", max_length=20)
    highlight: str = Field("#FFD60A", pattern=r"^#[0-9a-fA-F]{6}$")
    background: str = Field("all", max_length=255)


@router.post("/stories")
def create_story(body: StoryIn, db: DbSession) -> dict:
    if llm.resolve().provider == "none":
        raise HTTPException(409, "A Fábrica de Histórias precisa de uma IA para escrever. Ligue o Claude ou o "
                                 "Ollama em Configurações → Chaves e integrações.")
    if body.voice not in voices.VOICE_BY_ID:
        raise HTTPException(400, "Voz desconhecida.")
    if body.caption_style not in story_render.CAPTION_STYLES:
        raise HTTPException(400, "Estilo de legenda desconhecido.")
    s = Story(title="", status="queued", params=body.model_dump())
    db.add(s)
    db.flush()
    job = enqueue(db, "story.produce", {"story_id": s.id}, dedupe_key=f"story:{s.id}")
    s.job_id = job.id
    db.commit()
    return story_out(db, s)


def _story(db, story_id: int) -> Story:
    s = db.get(Story, story_id)
    if s is None:
        raise HTTPException(404, "História não encontrada.")
    return s


@router.get("/stories/{story_id}")
def get_story(story_id: int, db: DbSession) -> dict:
    return story_out(db, _story(db, story_id))


@router.post("/stories/{story_id}/cancel")
def cancel_story(story_id: int, db: DbSession) -> dict:
    s = _story(db, story_id)
    j = db.get(Job, s.job_id) if s.job_id else None
    if j is None or j.status not in ("queued", "running"):
        raise HTTPException(409, "A história não está em produção.")
    request_cancel(db, j)
    if j.status == "cancelled":
        s.status, s.error = "cancelled", "Cancelada."
    db.commit()
    return story_out(db, s)


@router.post("/stories/{story_id}/retry")
def retry_story(story_id: int, db: DbSession) -> dict:
    s = _story(db, story_id)
    if s.status not in ("failed", "cancelled"):
        j = db.get(Job, s.job_id) if s.job_id else None
        if not (j and j.status in ("failed", "cancelled")):
            raise HTTPException(409, "Só dá para repetir uma história que falhou ou foi cancelada.")
    s.status, s.error, s.outputs, s.finished_at = "queued", "", {}, None
    job = enqueue(db, "story.produce", {"story_id": s.id}, dedupe_key=f"story:{s.id}")
    s.job_id = job.id
    db.commit()
    return story_out(db, s)


@router.delete("/stories/{story_id}")
def delete_story(story_id: int, db: DbSession) -> dict:
    s = _story(db, story_id)
    j = db.get(Job, s.job_id) if s.job_id else None
    if j is not None and j.status in ("queued", "running"):
        raise HTTPException(409, "Cancele a produção antes de apagar a história.")
    from ..stories.pipeline import story_dir

    shutil.rmtree(story_dir(s.id), ignore_errors=True)
    db.delete(s)
    db.commit()
    return {"ok": True}


def _output_path(s: Story, kind: str, n: int) -> Path:
    outs = dict(s.outputs or {})
    if kind == "full":
        path = (outs.get("full") or {}).get("path")
    elif kind == "cut":
        path = next((c["path"] for c in outs.get("cuts", []) if int(c.get("n", 0)) == n), None)
    else:
        path = None
    if not path or not Path(path).is_file():
        raise HTTPException(404, "Arquivo não encontrado.")
    # so entrega arquivos de dentro da pasta da propria historia
    from ..stories.pipeline import story_dir

    base = story_dir(s.id).resolve()
    p = Path(path).resolve()
    if base not in p.parents:
        raise HTTPException(404, "Arquivo não encontrado.")
    return p


@router.get("/stories/{story_id}/full")
def story_full(story_id: int, db: DbSession) -> FileResponse:
    return FileResponse(_output_path(_story(db, story_id), "full", 0), media_type="video/mp4")


@router.get("/stories/{story_id}/cuts/{n}")
def story_cut(story_id: int, n: int, db: DbSession) -> FileResponse:
    return FileResponse(_output_path(_story(db, story_id), "cut", n), media_type="video/mp4")


@router.get("/stories/{story_id}/script")
def story_script(story_id: int, db: DbSession) -> PlainTextResponse:
    s = _story(db, story_id)
    from ..stories.pipeline import story_dir

    path = story_dir(s.id) / "roteiro.txt"
    if not path.is_file():
        raise HTTPException(404, "O roteiro ainda não foi escrito.")
    return PlainTextResponse(path.read_text(encoding="utf-8"))


class PreviewIn(BaseModel):
    voice: str = Field(voices.DEFAULT_VOICE, max_length=80)
    speed: float = Field(1.1, ge=0.8, le=1.4)


PREVIEW_TEXT = ("Naquela noite eu percebi que alguém tinha entrado em casa. A porta estava trancada por dentro, "
                "e mesmo assim havia pegadas molhadas no corredor.")


@router.post("/stories/voice-preview")
def voice_preview(body: PreviewIn) -> FileResponse:
    """Amostra curta da voz (baixa o modelo da voz local na primeira vez)."""
    if body.voice not in voices.VOICE_BY_ID:
        raise HTTPException(400, "Voz desconhecida.")
    folder = get_settings().temp_dir / "voice_preview"
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("*.wav"):
        old.unlink(missing_ok=True)
    out = folder / f"{uuid.uuid4().hex}.wav"
    try:
        voices.synthesize(PREVIEW_TEXT, body.voice, out, speed=body.speed, allow_online_fallback=False)
    except voices.VoiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return FileResponse(out, media_type="audio/wav")


# ----------------------------------------------------------------------------- fundos das historias
_SAFE_NAME = re.compile(r"[^\w.\- ()]+", re.UNICODE)


@router.post("/stories/backgrounds")
async def upload_background(file: UploadFile) -> dict:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in story_render.VIDEO_EXTS:
        raise HTTPException(400, "Envie um vídeo MP4, MOV, MKV, WEBM, AVI ou M4V.")
    folder = get_settings().story_backgrounds_dir
    folder.mkdir(parents=True, exist_ok=True)
    stem = _SAFE_NAME.sub("_", Path(file.filename or "fundo").stem).strip(" ._")[:80] or "fundo"
    dest = folder / f"{stem}{ext}"
    k = 2
    while dest.exists():
        dest = folder / f"{stem} ({k}){ext}"
        k += 1
    with tempfile.NamedTemporaryFile(dir=folder, suffix=ext + ".part", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        size = 0
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BACKGROUND_MB * 1024 * 1024:
                tmp.close()
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(400, f"O vídeo de fundo deve ter no máximo {MAX_BACKGROUND_MB} MB.")
            tmp.write(chunk)
    try:
        info = probe(tmp_path)
    except FFmpegError as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(400, "O arquivo enviado não é um vídeo válido.") from exc
    if not info.width or info.duration < 1.5:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(400, "O vídeo de fundo precisa ter imagem e pelo menos 2 segundos.")
    tmp_path.replace(dest)
    return {"name": dest.name, "size_mb": round(dest.stat().st_size / 2**20, 1)}


@router.delete("/stories/backgrounds/{name}")
def delete_background(name: str) -> dict:
    match = next((p for p in story_render.list_backgrounds() if p.name == name), None)
    if match is None:
        raise HTTPException(404, "Fundo não encontrado.")
    match.unlink(missing_ok=True)
    return {"ok": True}


# ============================================================================ IA local
@router.get("/local-ai")
def local_ai_status(db: DbSession) -> dict:
    out = local_ai.status()
    active = db.scalars(select(Job).where(Job.type == "ollama.pull", Job.status.in_(("queued", "running")))).all()
    out["pulls"] = [{"job_id": j.id, "model": (j.payload or {}).get("model", ""), "progress": j.progress,
                     "stage": j.stage, "status": j.status} for j in active]
    info = llm.resolve()
    out["in_use"] = {"provider": info.provider, "model": info.model}
    return out


class PullIn(BaseModel):
    model: str = Field(..., min_length=2, max_length=120, pattern=r"^[A-Za-z0-9._:\-/]+$")
    confirm_large: bool = False


@router.post("/local-ai/pull")
def local_ai_pull(body: PullIn, db: DbSession) -> dict:
    size = local_ai.size_gb(body.model)
    if size >= local_ai.CONFIRM_ABOVE_GB and not body.confirm_large:
        raise HTTPException(409, f"O modelo {body.model} ocupa cerca de {size:.1f} GB. Confirme para baixar.")
    job = enqueue(db, "ollama.pull", {"model": body.model}, dedupe_key=f"ollama.pull:{body.model}")
    return {"job_id": job.id, "model": body.model, "size_gb": size}


# ============================================================================ desligar ao fim da fila
@router.get("/system/shutdown-when-idle")
def shutdown_state() -> dict:
    return idle_shutdown.state()


class ArmIn(BaseModel):
    on: bool


@router.put("/system/shutdown-when-idle")
def shutdown_arm(body: ArmIn) -> dict:
    try:
        return idle_shutdown.arm(body.on)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/system/shutdown-when-idle/cancel")
def shutdown_cancel() -> dict:
    ok = idle_shutdown.cancel_pending()
    return {**idle_shutdown.state(), "cancelled": ok}
