"""Painel, tarefas, notificacoes, configuracoes, custos, metricas e musicas licenciadas."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select

from .. import gpu, insights, storage
from ..ai import llm
from ..config import get_settings
from ..db import utcnow
from ..jobs.queue import enqueue, request_cancel
from ..media.ffmpeg import FFmpegError, pick_video_encoder, probe
from ..models import Account, Clip, Job, MusicTrack, Notification, Project, Publication, UsageEvent, Video
from ..publish import instagram, tiktok, youtube
from ..publish.scheduler import get_setting, set_setting
from ..security import DbSession, get_current_user
from .serializers import iso, job_out, notification_out, publication_out

router = APIRouter(prefix="/api", tags=["sistema"], dependencies=[Depends(get_current_user)])

JOB_LABELS = {
    "video.import_url": "Importação por link", "video.ingest": "Validação do vídeo",
    "video.transcribe": "Transcrição", "video.analyze": "Análise de áudio e imagem",
    "video.select": "Seleção dos cortes", "clip.render": "Renderização do corte",
    "publication.publish": "Publicação", "references.refresh": "Pesquisa de referências",
    "references.refresh_all": "Atualização periódica de referências", "metrics.collect": "Coleta de métricas",
    "tiktok.verify": "Conferência dos posts do TikTok",
    "accounts.check": "Conferência das contas conectadas",
    "maintenance.cleanup": "Limpeza de arquivos temporários",
    "live.segment": "Gravação da live: preparo de uma parte", "live.mark": "Gravação da live: corte do momento marcado",
    "live.orphan_check": "Gravação da live: verificação de gravação interrompida",
    "live.raw_cleanup": "Gravação da live: limpeza da gravação bruta",
    "story.produce": "Fábrica de Histórias", "ollama.pull": "Download de modelo de IA local",
}


def _job(j: Job) -> dict:
    return {**job_out(j), "label": JOB_LABELS.get(j.type, j.type)}


# ============================================================================ painel
@router.get("/dashboard")
def dashboard(db: DbSession) -> dict:
    now = utcnow()
    active = db.scalars(select(Job).where(Job.status.in_(("queued", "running")))
                        .order_by(Job.status.desc(), Job.priority, Job.id).limit(30)).all()
    upcoming = db.scalars(select(Publication).where(
        Publication.status.in_(("scheduled", "pending_approval", "queued", "publishing")))
        .order_by(Publication.scheduled_at).limit(8)).all()
    attention = db.scalars(select(Publication).where(
        Publication.status.in_(("needs_action", "failed", "sent_to_inbox", "ready_manual")))
        .order_by(Publication.id.desc()).limit(8)).all()

    def pub(p: Publication) -> dict:
        return publication_out(p, db.get(Clip, p.clip_id), db.get(Account, p.account_id) if p.account_id else None)

    return {
        "counts": {
            "projects": db.scalar(select(func.count(Project.id))) or 0,
            "videos": db.scalar(select(func.count(Video.id))) or 0,
            "videos_processing": db.scalar(select(func.count(Video.id)).where(Video.status == "processing")) or 0,
            "clips": db.scalar(select(func.count(Clip.id))) or 0,
            "clips_pending_review": db.scalar(select(func.count(Clip.id)).where(
                Clip.status == "rendered", Clip.approval == "pending")) or 0,
            "published_7d": db.scalar(select(func.count(Publication.id)).where(
                Publication.status == "published", Publication.published_at >= now - timedelta(days=7))) or 0,
            "scheduled": db.scalar(select(func.count(Publication.id)).where(
                Publication.status.in_(("scheduled", "queued")))) or 0,
            "accounts": db.scalar(select(func.count(Account.id)).where(Account.status == "connected")) or 0,
            "accounts_attention": db.scalar(select(func.count(Account.id)).where(Account.status != "connected")) or 0,
        },
        "active_jobs": [_job(j) for j in active],
        "upcoming": [pub(p) for p in upcoming],
        "attention": [pub(p) for p in attention],
        "unread_notifications": db.scalar(select(func.count(Notification.id)).where(Notification.read.is_(False))) or 0,
        "automation_paused": bool(get_setting(db, "automation_paused", False)),
        "storage": storage.storage_usage(),
    }


# ============================================================================ automacao (leve)
class AutomationIn(BaseModel):
    paused: bool


@router.get("/automation")
def get_automation(db: DbSession) -> dict:
    """So o interruptor da automacao. Rota leve, usada pela bandeja do app desktop (/api/settings e pesada)."""
    return {"paused": bool(get_setting(db, "automation_paused", False))}


@router.put("/automation")
def set_automation(body: AutomationIn, db: DbSession) -> dict:
    set_setting(db, "automation_paused", bool(body.paused))
    db.commit()
    return {"paused": bool(body.paused)}


# ============================================================================ tarefas
@router.get("/jobs")
def list_jobs(db: DbSession, active: bool = False, limit: int = 60) -> list[dict]:
    q = select(Job).order_by(Job.id.desc())
    if active:
        q = q.where(Job.status.in_(("queued", "running")))
    return [_job(j) for j in db.scalars(q.limit(max(1, min(300, limit)))).all()]


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, db: DbSession) -> dict:
    j = db.get(Job, job_id)
    if j is None:
        raise HTTPException(404, "Tarefa não encontrada.")
    if j.status not in ("queued", "running"):
        raise HTTPException(409, "A tarefa já terminou.")
    request_cancel(db, j)
    if j.status == "cancelled":
        if j.video_id and j.type.startswith("video."):
            v = db.get(Video, j.video_id)
            # "cancelled": o reflexo do cancelamento (pipeline._failure_hook) ja marcou o video, sem a mensagem
            if v and v.status in ("processing", "cancelled"):
                v.status, v.error = "cancelled", "Processamento cancelado."
        if j.type == "publication.publish":
            p = db.get(Publication, int((j.payload or {}).get("publication_id", 0)))
            if p and p.status == "queued":
                p.status = "scheduled"
        db.commit()
    return _job(j)


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: int, db: DbSession) -> dict:
    j = db.get(Job, job_id)
    if j is None:
        raise HTTPException(404, "Tarefa não encontrada.")
    if j.status not in ("failed", "cancelled"):
        raise HTTPException(409, "Só tarefas com falha ou canceladas podem ser repetidas.")
    new = enqueue(db, j.type, dict(j.payload or {}), dedupe_key=j.dedupe_key, priority=j.priority,
                  video_id=j.video_id, clip_id=j.clip_id)
    if j.video_id and j.type.startswith("video."):
        v = db.get(Video, j.video_id)
        if v:
            v.status, v.error = "processing", ""
            db.commit()
    return _job(new)


# ============================================================================ notificacoes
@router.get("/notifications")
def list_notifications(db: DbSession, unread: bool = False, limit: int = 60) -> list[dict]:
    q = select(Notification).order_by(Notification.id.desc())
    if unread:
        q = q.where(Notification.read.is_(False))
    return [notification_out(n) for n in db.scalars(q.limit(max(1, min(300, limit)))).all()]


@router.post("/notifications/{notification_id}/read")
def read_notification(notification_id: int, db: DbSession) -> dict:
    n = db.get(Notification, notification_id)
    if n is None:
        raise HTTPException(404, "Notificação não encontrada.")
    n.read = True
    db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
def read_all(db: DbSession) -> dict:
    for n in db.scalars(select(Notification).where(Notification.read.is_(False))).all():
        n.read = True
    db.commit()
    return {"ok": True}


# ============================================================================ configuracoes e custos
def _encoder() -> str:
    try:
        return pick_video_encoder()
    except Exception:  # noqa: BLE001  (FFmpeg ausente: a tela de configuracoes continua abrindo)
        return "libx264"


@router.get("/settings")
def get_settings_route(db: DbSession) -> dict:
    """Estado da configuracao. Segredos nunca sao devolvidos: so se estao presentes ou nao."""
    s = get_settings()
    text_llm, vision_llm = llm.resolve(False), llm.resolve(True)
    return {
        "automation_paused": bool(get_setting(db, "automation_paused", False)),
        "default_timezone": get_setting(db, "default_timezone", "America/Sao_Paulo"),
        "base_url": s.base_url,
        "desktop": s.desktop,
        "gpu": gpu.status(),
        "integrations": {
            "youtube_research": bool(s.youtube_api_key), "youtube_oauth": youtube.configured(),
            "instagram_oauth": instagram.configured(), "tiktok_oauth": tiktok.configured(),
            "anthropic": bool(s.anthropic_api_key),
            "twitch_clips": bool(s.twitch_client_id.strip() and s.twitch_client_secret.strip()),
        },
        "ai": {"provider": text_llm.provider, "model": text_llm.model, "detail": text_llm.detail,
               "vision_provider": vision_llm.provider, "vision_model": vision_llm.model,
               "whisper_model": s.whisper_model, "whisper_device": s.whisper_device},
        "media": {"encoder": _encoder(), "render_fps": s.render_fps},
        "limits": {"max_upload_gb": s.max_upload_gb, "storage_limit_gb": s.storage_limit_gb,
                   "max_video_hours": s.max_video_hours, "monthly_budget_usd": s.monthly_budget_usd,
                   "youtube_daily_quota": s.youtube_daily_quota,
                   "youtube_search_daily_calls": s.youtube_search_daily_calls,
                   "youtube_upload_daily_calls": s.youtube_upload_daily_calls},
        "storage": storage.storage_usage(),
    }


class SettingsPatch(BaseModel):
    automation_paused: bool | None = None
    default_timezone: str | None = None


@router.patch("/settings")
def patch_settings(body: SettingsPatch, db: DbSession) -> dict:
    if body.automation_paused is not None:
        set_setting(db, "automation_paused", bool(body.automation_paused))
    if body.default_timezone is not None:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(body.default_timezone)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, "Fuso horário inválido.") from exc
        set_setting(db, "default_timezone", body.default_timezone)
    db.commit()
    return get_settings_route(db)


@router.get("/usage")
def usage(db: DbSession) -> dict:
    """Consumo medido e estimativa de custo. Valores de IA local e render custam so a sua maquina."""
    s = get_settings()
    now = utcnow()
    month = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    day = now - timedelta(hours=24)

    def total(kind: str, since) -> float:
        return float(db.scalar(select(func.coalesce(func.sum(UsageEvent.amount), 0.0)).where(
            UsageEvent.kind == kind, UsageEvent.created_at >= since)) or 0.0)

    cost_month = float(db.scalar(select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0))
                                 .where(UsageEvent.created_at >= month)) or 0.0)
    by_provider = db.execute(select(UsageEvent.provider, func.sum(UsageEvent.amount), func.sum(UsageEvent.cost_usd))
                             .where(UsageEvent.kind == "llm_tokens", UsageEvent.created_at >= month)
                             .group_by(UsageEvent.provider)).all()
    # Estimativa antes de processar: ~25 mil tokens de entrada e ~4 mil de saida por hora de video na
    # selecao, mais ~1,5 mil / 0,5 mil por corte nos textos. E uma ordem de grandeza, nao um orcamento.
    provider = llm.resolve().provider
    pin, pout = llm.ANTHROPIC_PRICES.get(s.anthropic_model, (4.0, 20.0))
    paid = provider == "anthropic"
    estimate = {
        "provider": provider,
        "per_video_hour_usd": round((25_000 * pin + 4_000 * pout) / 1e6, 3) if paid else 0.0,
        "per_clip_usd": round((1_500 * pin + 500 * pout) / 1e6, 4) if paid else 0.0,
        "basis": (f"Estimativa para {s.anthropic_model} pela tabela de preços embutida; o valor real depende do "
                  "tamanho da transcrição." if paid else
                  "IA local ou heurísticas: sem custo por uso (só o processamento na sua máquina)."),
    }
    return {
        "month_start": iso(month),
        "estimate": estimate,
        "ai": {"cost_usd_month": round(cost_month, 4), "budget_usd": s.monthly_budget_usd,
               "by_provider": [{"provider": p, "tokens": int(t or 0), "cost_usd": round(float(c or 0), 4)}
                               for p, t, c in by_provider],
               "note": "Custo estimado pela tabela de preços embutida; confira a fatura do provedor."},
        "youtube": {"search_calls_24h": int(total("youtube_search_calls", day)),
                    "search_limit": s.youtube_search_daily_calls,
                    "units_24h": int(total("youtube_units", day)), "units_limit": s.youtube_daily_quota,
                    "uploads_24h": int(total("youtube_upload_calls", day)),
                    "uploads_limit": s.youtube_upload_daily_calls},
        "processing": {"transcribed_minutes_month": round(total("transcribe_seconds", month) / 60, 1),
                       "rendered_minutes_month": round(total("render_seconds", month) / 60, 1)},
        "storage": storage.storage_usage(),
    }


# ============================================================================ metricas
@router.get("/metrics")
def metrics(db: DbSession, project_id: int | None = None, days: int = 180) -> dict:
    rows = insights.published_rows(db, project_id, max(7, min(365, days)))
    comparison = insights.compare(rows)
    return {
        "total": len(rows),
        "rows": [{**r, "published_at": iso(r["published_at"]), "collected_at": iso(r["collected_at"])}
                 for r in sorted(rows, key=lambda r: r["views"], reverse=True)[:200]],
        "comparison": comparison,
        "hypotheses": insights.hypotheses(comparison),
        "disclaimer": ("As comparações mostram associações nos seus próprios vídeos. Com poucos vídeos por grupo "
                       "elas são apenas tendências, e mais de uma característica muda ao mesmo tempo: não dá para "
                       "atribuir o resultado a um único fator. Nada aqui é promessa de desempenho."),
    }


def _iso_tree(obj):
    """Converte as datas de um resultado aninhado para ISO com 'Z'."""
    from datetime import datetime as _dt

    if isinstance(obj, _dt):
        return iso(obj)
    if isinstance(obj, dict):
        return {k: _iso_tree(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_iso_tree(v) for v in obj]
    return obj


@router.get("/metrics/dashboard")
def metrics_dashboard(db: DbSession, days: int = 30) -> dict:
    tz = get_setting(db, "default_timezone") or "America/Sao_Paulo"
    return _iso_tree(insights.dashboard(db, max(1, min(365, days)), tz))


@router.post("/metrics/collect")
def collect_now(db: DbSession) -> dict:
    job = enqueue(db, "metrics.collect", {}, dedupe_key="metrics.collect", priority=90)
    return {"job": _job(job)}


# ============================================================================ musicas licenciadas
@router.get("/music")
def list_music(db: DbSession) -> list[dict]:
    return [{"id": m.id, "name": m.name, "license_note": m.license_note, "licensed": m.licensed,
             "created_at": iso(m.created_at)} for m in db.scalars(select(MusicTrack).order_by(MusicTrack.id)).all()]


@router.post("/music")
async def upload_music(db: DbSession, file: UploadFile, name: str = Form(""), license_note: str = Form(""),
                       licensed: bool = Form(False)) -> dict:
    """So entra musica que voce declara ter licenca ou autorizacao para usar."""
    if not licensed or len(license_note.strip()) < 5:
        raise HTTPException(400, "Confirme que você tem licença para esta música e descreva a licença/origem.")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in storage.ALLOWED_AUDIO_EXT:
        raise HTTPException(400, "Envie a música em MP3, WAV, M4A, OGG ou FLAC.")
    folder = get_settings().assets_dir / "music"
    row = MusicTrack(name=(name or Path(file.filename or "musica").stem)[:200], path="",
                     license_note=license_note.strip()[:1000], licensed=True)
    db.add(row)
    db.flush()
    dest = folder / f"{row.id}{ext}"
    size = 0
    with dest.open("wb") as f:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > 60 * 1024 * 1024:
                dest.unlink(missing_ok=True)
                raise HTTPException(400, "A música deve ter no máximo 60 MB.")
            f.write(chunk)
    # a extensao nao garante nada: o arquivo precisa ter uma faixa de audio legivel, senao so falharia no render
    try:
        info = probe(dest)
    except FFmpegError as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "O arquivo enviado não é um áudio válido.") from exc
    if not info.has_audio or info.duration < 1:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "O arquivo enviado não é um áudio válido.")
    row.path = str(dest)
    db.commit()
    return {"id": row.id, "name": row.name}


@router.delete("/music/{track_id}")
def delete_music(track_id: int, db: DbSession) -> dict:
    row = db.get(MusicTrack, track_id)
    if row is None:
        raise HTTPException(404, "Música não encontrada.")
    if row.path:
        Path(row.path).unlink(missing_ok=True)
    db.delete(row)
    db.commit()
    return {"ok": True}


# ============================================================================ IA pelo painel (testar chave, gasto, refazer)
from . import ia as _ia  # noqa: E402

router.include_router(_ia.router)
