"""Projetos, videos e cortes."""

from __future__ import annotations

import copy
import hashlib
import math
import re
import shutil
import time
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from .. import exports
from .. import storage
from ..ai import games
from ..ai.transcribe import Transcript
from ..config import get_settings
from ..db import session_scope
from ..editing import EDIT_STYLES, build_plan, crop_keyframes, rebuild_for_range
from ..jobs.queue import cancel_for, close_orphans, enqueue
from ..media.analysis import Signals, excitement_curve, find_peaks
from ..media.captions import CAPTION_STYLES, FONT_FILES
from ..media import cover
from ..media.ffmpeg import probe
from ..media.reframe import LAYOUTS
from ..models import Clip, Job, LiveSession, Project, Publication, Video
from ..chat import MAX_BYTES as CHAT_MAX_BYTES
from ..chat import ChatError, align_to_video, blend_curve, chat_summary, parse_chat, save_chat
from ..pipeline import DEFAULT_PREFS, load_chat_signal, load_transcript, prefs_of, start_pipeline
from ..profiles import BASE_PROFILES, KIND_TO_PROFILE, MOMENT_KINDS, effective_values, find_profile
from ..publish.scheduler import ScheduleError, autopilot_schedule, remove_manual_packages
from ..security import DbSession, get_current_user
from . import checks
from .serializers import clip_out, iso, job_out, project_out, video_out

router = APIRouter(prefix="/api", tags=["biblioteca"], dependencies=[Depends(get_current_user)])


def get_or_404(db, model, ident: int, what: str):
    row = db.get(model, ident)
    if row is None:
        raise HTTPException(404, f"{what} não encontrado.")
    return row


# ============================================================================ projetos
class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    game: str = ""
    channel_name: str = ""
    niche: str = ""
    audience: str = ""
    language: str = "pt"
    tone: str = ""
    mode: str = Field(default="review", pattern="^(review|auto)$")
    prefs: dict[str, Any] = Field(default_factory=dict)
    brand: dict[str, Any] = Field(default_factory=dict)


PREF_LABELS = {
    "min_duration": "Duração mínima", "max_duration": "Duração máxima", "clips_per_video": "Cortes por vídeo",
    "intensity": "Intensidade", "priorities": "Prioridades", "avoid_words": "Palavras a evitar", "themes": "Temas",
    "layout": "Layout", "fps": "Quadros por segundo", "variant_min_days": "Intervalo entre variações (dias)",
    "reference_refresh_days": "Atualização das referências (dias)", "auto_render": "Renderizar automaticamente",
    "clips_per_hour": "Cortes por hora de live", "glossary": "Glossário", "cam_rect": "Posição da câmera",
    "source_rights": "Direitos do material", "bleep": "Bipe de palavrão", "edit_style": "Estilo de edição",
    "cam_height": "Altura da câmera", "chat_lag_s": "Atraso do chat", "publish_delay_hours": "Espera para publicar",
    "title_style": "Estilo do título",
}


def _clean_prefs(prefs: dict) -> dict:
    """Preferencias do projeto com o tipo certo. Valor vazio (null) volta ao padrao; tipo errado da 400."""
    out = {k: v for k, v in prefs.items() if k in DEFAULT_PREFS and (v is not None or k == "cam_rect")}
    label = PREF_LABELS.get
    num = checks.number
    for key, lo, hi in (("min_duration", 5, 170), ("max_duration", 8, 180), ("intensity", 0, 1)):
        if key in out:
            out[key] = float(num(out[key], label(key, key), lo, hi))
    if out.get("min_duration") and out.get("max_duration") and out["max_duration"] < out["min_duration"] + 3:
        out["max_duration"] = out["min_duration"] + 3
    for key, lo, hi in (("clips_per_video", 1, 30), ("reference_refresh_days", 1, 30), ("clips_per_hour", 0, 20),
                        ("variant_min_days", 0, 90), ("chat_lag_s", 3, 40), ("publish_delay_hours", 0, 168)):
        if key in out:
            out[key] = num(out[key], label(key, key), lo, hi, integer=True)
    if "fps" in out:
        out["fps"] = 60 if num(out["fps"], label("fps")) >= 50 else 30
    if "cam_height" in out:
        out["cam_height"] = round(float(num(out["cam_height"], label("cam_height"), 0.28, 0.50)), 3)
    if "auto_render" in out:
        out["auto_render"] = checks.boolean(out["auto_render"], label("auto_render"))
    if "priorities" in out:
        out["priorities"] = [k for k in checks.text_list(out["priorities"], label("priorities"), 20, 40)
                             if k in MOMENT_KINDS]
    if "avoid_words" in out:
        out["avoid_words"] = checks.text_list(out["avoid_words"], label("avoid_words"), 100, 60)
    if "themes" in out:
        out["themes"] = checks.text(out["themes"], label("themes"), 500)
    if "layout" in out:
        out["layout"] = checks.choice(out["layout"], label("layout"), ("auto", *LAYOUTS), "auto")
    if "glossary" in out:
        if not isinstance(out["glossary"], list):
            raise checks.bad("“Glossário” precisa ser uma lista de pares.")
        pairs = []
        for pair in out["glossary"]:
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                src, dst = str(pair[0]).strip()[:80], str(pair[1]).strip()[:80]
                if src and dst and src.lower() != dst.lower():
                    pairs.append([src, dst])
        out["glossary"] = pairs[:300]
    if "cam_rect" in out:
        out["cam_rect"] = _clean_rect(out["cam_rect"])
    for key, options, default in (("source_rights", ("own", "authorized", "third_party"), "own"),
                                  ("bleep", ("off", "start", "all", "mute_all"), "off"),
                                  ("edit_style", tuple(EDIT_STYLES), "cortes"),
                                  ("title_style", ("cortes", "normal"), "cortes")):
        if key in out:
            out[key] = checks.choice(out[key], label(key, key), options, default)
    return out


def _clean_rect(rect) -> dict | None:
    """Retangulo normalizado (0..1) da camera no quadro da live; None remove."""
    if rect is None:
        return None
    if not isinstance(rect, dict):
        raise checks.bad("A área da câmera está em formato inválido.")
    fc = {k: float(checks.number(rect.get(k, 0), f"Área da câmera ({k})", 0.0, 1.0)) for k in ("x", "y", "w", "h")}
    fc["w"], fc["h"] = min(fc["w"], 1.0 - fc["x"]), min(fc["h"], 1.0 - fc["y"])
    if fc["w"] < 0.03 or fc["h"] < 0.03:
        raise HTTPException(400, "A área da câmera é pequena demais.")
    return fc


STREAMER_PLATFORMS = ("twitch", "kick", "youtube", "tiktok", "instagram", "outra")
NAMETAG_POSITIONS = ("auto", "top_left", "top_right", "bottom_left", "bottom_right")


def _clean_streamer(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    name = str(raw.get("name") or "").strip()[:60]
    handle = re.sub(r"[^A-Za-z0-9_.-]", "", str(raw.get("handle") or "").strip().lstrip("@"))[:40]
    platform = raw.get("platform") if raw.get("platform") in STREAMER_PLATFORMS else "twitch"
    if not name and not handle:
        return {}
    return {"name": name, "handle": handle, "platform": platform, "official": bool(raw.get("official"))}


def _clean_nametag(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    position = raw.get("position") if raw.get("position") in NAMETAG_POSITIONS else "auto"
    return {"enabled": bool(raw.get("enabled", False)), "position": position}


def _clean_brand(brand: dict, old: dict) -> dict:
    allowed = ("cta_text", "cta_duration", "accent", "logo_position", "logo_width", "logo_opacity",
               "hook_background", "captions", "streamer", "nametag")
    out = {k: v for k, v in brand.items() if k in allowed and v is not None}
    if "streamer" in out:
        out["streamer"] = _clean_streamer(out["streamer"])
    if "nametag" in out:
        out["nametag"] = _clean_nametag(out["nametag"])
    if "cta_text" in out:
        out["cta_text"] = checks.text(out["cta_text"], "Chamada no fim", 120)
    if "cta_duration" in out:
        out["cta_duration"] = float(checks.number(out["cta_duration"], "Duração da chamada", 1, 10))
    if "logo_width" in out:
        out["logo_width"] = checks.number(out["logo_width"], "Largura do logotipo", 40, 600, integer=True)
    if "logo_opacity" in out:
        out["logo_opacity"] = round(float(checks.number(out["logo_opacity"], "Opacidade do logotipo", 0.1, 1)), 2)
    if "logo_position" in out:
        out["logo_position"] = checks.choice(out["logo_position"], "Posição do logotipo",
                                             ("top_left", "top_right", "bottom_left", "bottom_right"), "top_left")
    for key, what in (("accent", "Cor de destaque"), ("hook_background", "Fundo do gancho")):
        if out.get(key) == "":
            out.pop(key)  # vazio: vale a cor padrao
        elif key in out:
            out[key] = checks.color(out[key], what)
    if "captions" in out:
        raw = checks.mapping(out["captions"], "Legendas")
        cap = {k: v for k, v in raw.items()
               if k in ("font", "primary", "highlight", "outline", "style", "uppercase", "size") and v not in (None, "")}
        if "font" in cap and checks.choice(cap["font"], "Fonte da legenda", FONT_FILES, "") == "":
            cap.pop("font")
        if "style" in cap and checks.choice(cap["style"], "Estilo da legenda", CAPTION_STYLES, "") == "":
            cap.pop("style")
        for key, what in (("primary", "Cor da legenda"), ("highlight", "Cor de destaque da legenda"),
                          ("outline", "Cor do contorno da legenda")):
            if key in cap:
                cap[key] = checks.color(cap[key], what)
        if "uppercase" in cap:
            cap["uppercase"] = checks.boolean(cap["uppercase"], "Legenda em maiúsculas")
        if "size" in cap:
            cap["size"] = checks.number(cap["size"], "Tamanho da legenda", 40, 200, integer=True)
        out["captions"] = cap
    if old.get("logo_path"):
        out["logo_path"] = old["logo_path"]
    return out


def _counts(db, project_id: int) -> dict:
    return {
        "video_count": db.scalar(select(func.count(Video.id)).where(Video.project_id == project_id)) or 0,
        "clip_count": db.scalar(select(func.count(Clip.id)).where(Clip.project_id == project_id)) or 0,
    }


@router.get("/projects")
def list_projects(db: DbSession) -> list[dict]:
    return [project_out(p, _counts(db, p.id)) for p in db.scalars(select(Project).order_by(Project.id)).all()]


def _project_name(body: ProjectIn) -> str:
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Dê um nome ao projeto.")
    return name


@router.post("/projects")
def create_project(body: ProjectIn, db: DbSession) -> dict:
    p = Project(name=_project_name(body), game=games.canonical(body.game), channel_name=body.channel_name,
                niche=body.niche, audience=body.audience, language=body.language[:5], tone=body.tone,
                mode=body.mode, prefs=_clean_prefs(body.prefs), brand=_clean_brand(body.brand, {}))
    db.add(p)
    db.commit()
    return project_out(p, _counts(db, p.id))


@router.get("/projects/{project_id}")
def get_project(project_id: int, db: DbSession) -> dict:
    return project_out(get_or_404(db, Project, project_id, "Projeto"), _counts(db, project_id))


@router.put("/projects/{project_id}")
def update_project(project_id: int, body: ProjectIn, db: DbSession) -> dict:
    p = get_or_404(db, Project, project_id, "Projeto")
    name = _project_name(body)
    prefs, brand = _clean_prefs(body.prefs), _clean_brand(body.brand, p.brand or {})  # confere antes de mexer
    p.name, p.game, p.channel_name = name, games.canonical(body.game), body.channel_name
    p.niche, p.audience, p.language, p.tone, p.mode = body.niche, body.audience, body.language[:5], body.tone, body.mode
    old_rect = (p.prefs or {}).get("cam_rect")
    p.prefs, p.brand = prefs, brand
    new_rect = p.prefs.get("cam_rect")
    if new_rect != old_rect:
        # a camera do overlay e a mesma em todas as lives: vale para os videos que nao tiveram a camera marcada a mao
        for v in db.scalars(select(Video).where(Video.project_id == project_id)).all():
            if (v.facecam or {}).get("manual"):
                continue
            if new_rect:
                v.facecam = {**new_rect, "project": True}
            elif (v.facecam or {}).get("project"):
                v.facecam = None
    db.commit()
    return project_out(p, _counts(db, p.id))


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, db: DbSession) -> dict:
    from .. import live
    from ..jobs.queue import ACTIVE, request_cancel

    p = get_or_404(db, Project, project_id, "Projeto")
    sessions = db.scalars(select(LiveSession).where(LiveSession.project_id == project_id)).all()
    if any(s.status in live.LIVE_ACTIVE for s in sessions):
        raise HTTPException(409, "Há uma gravação de live em andamento neste projeto. Pare a gravação antes de "
                                 "excluir o projeto.")
    # as gravações saem junto com o projeto (cascata do banco): as tarefas delas são canceladas e a gravação bruta
    # (data/lives/<id>) é apagada, senão ficaria no disco sem aparecer em lugar nenhum do painel
    session_ids = [s.id for s in sessions]
    live_jobs = []
    for s in sessions:
        live_jobs += live.forget_session(db, s)
    for v in db.scalars(select(Video).where(Video.project_id == project_id)).all():
        _delete_video(db, v)
    storage.remove_tree(get_settings().assets_dir / "brand" / str(project_id))
    db.delete(p)
    db.commit()
    for job in live_jobs:
        db.refresh(job)
        if job.status in ACTIVE:
            request_cancel(db, job)
    for sid in session_ids:
        live.remove_files(sid, everything=True)
        live.on_session_ended(sid)
    return {"ok": True}


@router.post("/projects/{project_id}/logo")
async def upload_logo(project_id: int, file: UploadFile, db: DbSession) -> dict:
    p = get_or_404(db, Project, project_id, "Projeto")
    ext = Path(file.filename or "").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp"):
        raise HTTPException(400, "Envie o logotipo em PNG, JPG ou WEBP.")
    data = await file.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "O logotipo deve ter no máximo 5 MB.")
    from io import BytesIO

    from PIL import Image

    try:
        img = Image.open(BytesIO(data))
        img.verify()
        img = Image.open(BytesIO(data)).convert("RGBA")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "O arquivo enviado não é uma imagem válida.") from exc
    folder = get_settings().assets_dir / "brand" / str(project_id)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "logo.png"
    img.thumbnail((800, 800))
    img.save(dest, "PNG")
    p.brand = {**(p.brand or {}), "logo_path": str(dest)}
    db.commit()
    return project_out(p)


@router.delete("/projects/{project_id}/logo")
def delete_logo(project_id: int, db: DbSession) -> dict:
    p = get_or_404(db, Project, project_id, "Projeto")
    brand = dict(p.brand or {})
    if brand.get("logo_path"):
        Path(brand["logo_path"]).unlink(missing_ok=True)
        brand.pop("logo_path")
    p.brand = brand
    db.commit()
    return project_out(p)


@router.get("/projects/{project_id}/logo")
def get_logo(project_id: int, db: DbSession) -> FileResponse:
    p = get_or_404(db, Project, project_id, "Projeto")
    path = (p.brand or {}).get("logo_path")
    if not path or not Path(path).exists():
        raise HTTPException(404, "Sem logotipo.")
    return FileResponse(path, media_type="image/png")


# ============================================================================ videos
@router.get("/videos")
def list_videos(db: DbSession, project_id: int | None = None) -> list[dict]:
    q = select(Video).order_by(Video.id.desc())
    if project_id:
        q = q.where(Video.project_id == project_id)
    counts = dict(db.execute(select(Clip.video_id, func.count(Clip.id)).group_by(Clip.video_id)).all())
    return [video_out(v, counts.get(v.id, 0)) for v in db.scalars(q).all()]


@router.post("/videos/upload")
async def upload_video(
    request: Request,
    db: DbSession,
    project_id: Annotated[int, Query()],
    filename: Annotated[str, Query(min_length=1, max_length=300)],
    rights_confirmed: Annotated[bool, Query()] = False,
    title: Annotated[str, Query(max_length=300)] = "",
    game: Annotated[str, Query(max_length=160)] = "",
    allow_duplicate: Annotated[bool, Query()] = False,
) -> dict:
    """Recebe o arquivo como corpo bruto da requisicao (streaming direto para o disco, sem limite de memoria)."""
    s = get_settings()
    get_or_404(db, Project, project_id, "Projeto")
    if not rights_confirmed:
        raise HTTPException(400, "Confirme que o vídeo é seu ou que você tem autorização para usá-lo.")
    name = storage.safe_name(filename)
    if Path(name).suffix.lower() not in storage.ALLOWED_EXT:
        raise HTTPException(400, "Formato não suportado. Use MP4, MOV, MKV, WEBM, AVI, M4V, FLV ou TS.")
    limit = int(s.max_upload_gb * 1024 ** 3)
    declared = int(request.headers.get("content-length") or 0)
    if declared > limit:
        raise HTTPException(413, f"O arquivo passa do limite de {s.max_upload_gb:.0f} GB.")
    try:
        storage.check_storage(declared)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(507, str(exc)) from exc

    tmp = s.temp_dir / f"upload_{hashlib.sha1(f'{name}{id(request)}'.encode()).hexdigest()[:16]}.part"
    sha = hashlib.sha256()
    size = 0
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"O arquivo passa do limite de {s.max_upload_gb:.0f} GB.")
                sha.update(chunk)
                f.write(chunk)
        if size < 1024:
            raise HTTPException(400, "O arquivo enviado está vazio.")
        digest = sha.hexdigest()
        dup = db.scalars(select(Video).where(Video.sha256 == digest, Video.project_id == project_id)).first()
        if dup and not allow_duplicate:
            raise HTTPException(409, f"Este arquivo já foi enviado neste projeto (vídeo “{dup.title}”).")
        try:
            storage.validate_video_file(tmp.rename(tmp.with_suffix(Path(name).suffix)))
        except Exception as exc:  # noqa: BLE001
            tmp.with_suffix(Path(name).suffix).unlink(missing_ok=True)
            raise HTTPException(400, str(exc)) from exc
        tmp = tmp.with_suffix(Path(name).suffix)
        v = Video(project_id=project_id, title=(title or Path(name).stem)[:300], source_type="upload",
                  original_filename=name, sha256=digest, size_bytes=size, rights_confirmed=True)
        if game.strip():
            v.game, v.game_source, v.game_confidence = games.canonical(game), "manual", 1.0
        db.add(v)
        db.flush()
        final = storage.video_dir(v.id) / name
        shutil.move(str(tmp), str(final))
        v.path = str(final)
        start_pipeline(db, v)
        return video_out(v, 0)
    finally:
        tmp.unlink(missing_ok=True)


class ImportIn(BaseModel):
    project_id: int
    url: str = ""
    local_path: str = ""
    title: str = ""
    game: str = ""
    rights_confirmed: bool = False


BLOCKED_HOSTS = ("youtube.com", "youtu.be", "twitch.tv", "tiktok.com", "instagram.com", "facebook.com", "kick.com",
                 "x.com", "twitter.com")


@router.post("/videos/import")
def import_video(body: ImportIn, db: DbSession) -> dict:
    """Importa por link direto para um arquivo, ou por caminho local nesta maquina."""
    get_or_404(db, Project, body.project_id, "Projeto")
    if not body.rights_confirmed:
        raise HTTPException(400, "Confirme que o vídeo é seu ou que você tem autorização para usá-lo.")
    if body.local_path.strip():
        path = Path(body.local_path.strip().strip('"'))
        if not path.is_file():
            raise HTTPException(400, "Arquivo não encontrado neste computador.")
        try:
            storage.validate_video_file(path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, str(exc)) from exc
        v = Video(project_id=body.project_id, title=(body.title or path.stem)[:300], source_type="local",
                  original_filename=path.name, path=str(path), size_bytes=path.stat().st_size,
                  rights_confirmed=True)
        if body.game.strip():
            v.game, v.game_source, v.game_confidence = games.canonical(body.game), "manual", 1.0
        db.add(v)
        db.flush()
        start_pipeline(db, v)
        return video_out(v, 0)

    url = body.url.strip()
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "Informe um link http(s) direto para o arquivo de vídeo ou um caminho local.")
    try:
        # o nome do servidor sem porta nem usuario ("https://user@youtube.com:443/..." e o YouTube)
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError as exc:
        raise HTTPException(400, "Link inválido.") from exc
    if not host:
        raise HTTPException(400, "Link inválido.")
    if any(host == h or host.endswith("." + h) for h in BLOCKED_HOSTS):
        raise HTTPException(
            400, "Links de páginas de plataformas (YouTube, Twitch, TikTok, Instagram…) não são importados: os "
                 "termos dessas plataformas não permitem baixar os vídeos por ferramentas externas. Baixe o "
                 "arquivo original pelo painel oficial da plataforma (ex.: YouTube Studio) e envie por upload "
                 "ou caminho local.")
    v = Video(project_id=body.project_id, title=(body.title or url.split("/")[-1].split("?")[0] or "Vídeo")[:300],
              source_type="url", source_url=url, rights_confirmed=True, status="processing", stage="ingest")
    if body.game.strip():
        v.game, v.game_source, v.game_confidence = games.canonical(body.game), "manual", 1.0
    db.add(v)
    db.commit()
    enqueue(db, "video.import_url", {"video_id": v.id}, dedupe_key=f"video.import:{v.id}", video_id=v.id)
    return video_out(v, 0)


@router.get("/videos/{video_id}")
def get_video(video_id: int, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    out = video_out(v, db.scalar(select(func.count(Clip.id)).where(Clip.video_id == video_id)) or 0)
    jobs = db.scalars(select(Job).where(Job.video_id == video_id).order_by(Job.id.desc()).limit(12)).all()
    out["jobs"] = [job_out(j) for j in jobs]
    return out


class VideoPatch(BaseModel):
    title: str | None = None
    game: str | None = None
    language: str | None = None
    facecam: dict | None = None
    clear_facecam: bool = False


@router.patch("/videos/{video_id}")
def patch_video(video_id: int, body: VideoPatch, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    if body.title is not None:
        v.title = body.title.strip()[:300] or v.title
    if body.game is not None:
        v.game = games.canonical(body.game)
        v.game_source, v.game_confidence = ("manual", 1.0) if v.game else ("", 0.0)
    if body.language is not None:
        v.language = body.language[:5]
    if body.clear_facecam:
        v.facecam = None
    elif body.facecam is not None:
        v.facecam = {**_clean_rect(body.facecam), "manual": True}
    db.commit()
    return get_video(video_id, db)


class ReprocessIn(BaseModel):
    stage: str = Field(default="select", pattern="^(ingest|transcribe|analyze|select|render)$")
    language: str | None = None


def _resume_renders(db, v: Video) -> dict:
    """Retoma so os renders interrompidos: nao refaz a selecao nem toca em cortes ja editados.

    Entra o corte cuja tarefa de render mais recente foi cancelada ou falhou e que ainda espera render.
    Corte sem tarefa de render (ex.: manual criado com "renderizar depois") fica como esta.
    """
    newest: dict[int, Job] = {}
    for job in db.scalars(select(Job).where(Job.video_id == v.id, Job.type == "clip.render")
                          .order_by(Job.id.desc())).all():
        if job.clip_id is not None:
            newest.setdefault(job.clip_id, job)
    pending = []
    for cid, job in sorted(newest.items()):
        clip = db.get(Clip, cid)
        if job.status in ("cancelled", "failed") and clip is not None and clip.status in ("candidate", "failed"):
            pending.append((cid, dict(job.payload or {}) or {"clip_id": cid}))
    if pending:
        v.status, v.stage, v.error = "processing", "render", ""
    else:
        v.status, v.stage, v.progress, v.error = "ready", "done", 1.0, ""
    db.commit()
    for cid, payload in pending:
        enqueue(db, "clip.render", payload, dedupe_key=f"clip.render:{cid}", video_id=v.id, clip_id=cid)
    return video_out(v)


@router.post("/videos/{video_id}/reprocess")
def reprocess_video(video_id: int, body: ReprocessIn, db: DbSession) -> dict:
    """Refaz o processamento a partir de uma etapa (ex.: nova selecao depois de mudar as preferencias)."""
    v = get_or_404(db, Video, video_id, "Vídeo")
    if not v.path or not Path(v.path).exists():
        raise HTTPException(400, "O arquivo original não está mais disponível.")
    active = db.scalars(select(Job).where(Job.video_id == video_id, Job.type.like("video.%"),
                                          Job.status.in_(("queued", "running")))).first()
    if active:
        raise HTTPException(409, "Este vídeo já está sendo processado.")
    if body.stage == "render":
        return _resume_renders(db, v)
    v.status, v.stage, v.error = "processing", body.stage, ""
    db.commit()
    payload: dict = {"video_id": v.id, "force": body.stage != "select"}
    if body.language:
        payload["language"] = body.language[:5]
    enqueue(db, f"video.{body.stage}", payload, dedupe_key=f"video.{body.stage}:{v.id}", video_id=v.id)
    return video_out(v)


@router.post("/videos/{video_id}/cancel")
def cancel_video(video_id: int, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    processing = v.status == "processing"
    if processing:
        # gravado antes de cancelar as tarefas: o reflexo do cancelamento de renders ainda na fila
        # (pipeline._failure_hook) so mexe em video "processing" e nao troca a etapa em que este parou
        v.status = "cancelled"
        db.commit()
    n = cancel_for(db, video_id=video_id)
    if processing:
        db.refresh(v)  # o reflexo do cancelamento pode ter regravado o registro
        v.status, v.error = "cancelled", "Processamento cancelado."
        db.commit()
    return {"cancelled_jobs": n}


def _wait_running_jobs(video_id: int, timeout: float = 15.0) -> None:
    """Espera as tarefas em execucao do video pararem depois do pedido de cancelamento.

    No Windows o FFmpeg mantem o arquivo aberto ate ser encerrado, e uma pasta com arquivo aberto nao e
    apagada. O limite de tempo evita travar a exclusao se o worker nao estiver rodando.
    """
    deadline = time.monotonic() + timeout
    while True:
        with session_scope() as fresh:  # sessao propria: enxerga o que o worker acabou de gravar
            # tarefa orfa (o processo que a rodava acabou): ninguem vai atender o cancelamento, nao adianta esperar
            close_orphans(fresh, video_id=video_id)
            running = fresh.scalar(select(func.count(Job.id)).where(Job.video_id == video_id,
                                                                    Job.status == "running"))
        if not running or time.monotonic() >= deadline:
            return
        time.sleep(0.2)


def _remove_clip_files(db, clip_ids: list[int]) -> None:
    """Pastas do corte e pacotes de publicacao manual dele (as publicacoes saem pela cascata do banco)."""
    if not clip_ids:
        return
    remove_manual_packages(db.scalars(select(Publication).where(Publication.clip_id.in_(clip_ids))).all())
    for cid in clip_ids:
        storage.remove_tree(get_settings().clips_dir / str(cid))


def _delete_video(db, v: Video) -> None:
    cancel_for(db, video_id=v.id)
    _wait_running_jobs(v.id)
    _remove_clip_files(db, list(db.scalars(select(Clip.id).where(Clip.video_id == v.id)).all()))
    storage.remove_tree(get_settings().videos_dir / str(v.id))  # nunca apaga arquivos fora da pasta de dados
    db.delete(v)


@router.delete("/videos/{video_id}")
def delete_video(video_id: int, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    _delete_video(db, v)
    db.commit()
    return {"ok": True}


@router.get("/videos/{video_id}/file")
def video_file(video_id: int, db: DbSession) -> FileResponse:
    v = get_or_404(db, Video, video_id, "Vídeo")
    if not v.path or not Path(v.path).exists():
        raise HTTPException(404, "Arquivo indisponível.")
    return FileResponse(v.path)


@router.get("/videos/{video_id}/poster")
def video_poster(video_id: int, db: DbSession) -> FileResponse:
    get_or_404(db, Video, video_id, "Vídeo")
    path = get_settings().videos_dir / str(video_id) / "poster.jpg"
    if not path.exists():
        raise HTTPException(404, "Sem miniatura.")
    return FileResponse(path, media_type="image/jpeg")


def _project_prefs(db, video: Video) -> dict:
    p = db.get(Project, video.project_id)
    return prefs_of(p) if p else dict(DEFAULT_PREFS)


@router.get("/videos/{video_id}/transcript")
def video_transcript(video_id: int, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    path = get_settings().videos_dir / str(video_id) / "transcript.json"
    if not path.exists():
        return {"language": "", "segments": []}
    tr = load_transcript(path, _project_prefs(db, v))
    return {"language": tr.language, "language_probability": tr.language_probability, "model": tr.model,
            "device": tr.device,
            "segments": [{"start": s["start"], "end": s["end"], "text": s["text"]} for s in tr.segments]}


@router.get("/videos/{video_id}/signals")
def video_signals(video_id: int, db: DbSession, points: int = 600) -> dict:
    """Curva resumida de intensidade (para a linha do tempo) e picos detectados (com o chat, se anexado)."""
    get_or_404(db, Video, video_id, "Vídeo")
    vdir = get_settings().videos_dir / str(video_id)
    path = vdir / "signals.npz"
    if not path.exists():
        return {"duration": 0, "curve": [], "peaks": []}
    sig = Signals.load(path)
    v = db.get(Video, video_id)
    chat, _ = load_chat_signal(vdir, sig.duration, sig.rate, lag=float(_project_prefs(db, v).get("chat_lag_s") or 18))
    curve = blend_curve(excitement_curve(sig), chat)
    n = max(1, min(points, len(curve)))
    idx = np.linspace(0, len(curve) - 1, n).astype(int) if len(curve) else np.zeros(0, dtype=int)
    return {"duration": sig.duration, "curve": [round(float(curve[i]), 3) for i in idx],
            "peaks": find_peaks(curve, sig.rate, min_gap_s=8, limit=60), "cuts": [float(c) for c in sig.cuts[:300]],
            "chat": chat is not None}


@router.post("/videos/{video_id}/chat")
async def upload_chat(video_id: int, request: Request, db: DbSession,
                      filename: Annotated[str, Query(max_length=300)] = "chat") -> dict:
    """Anexa o chat exportado da live (corpo da requisicao = o arquivo). Nao baixa nada das plataformas."""
    v = get_or_404(db, Video, video_id, "Vídeo")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > CHAT_MAX_BYTES:
            raise HTTPException(400, "O arquivo do chat passa de 300 MB.")
    try:
        messages, fmt = parse_chat(bytes(raw))
    except ChatError as exc:
        raise HTTPException(400, str(exc)) from exc
    messages = align_to_video(messages, v.duration or 0.0)
    summary = chat_summary(messages, v.duration or 0.0)
    if v.duration and summary.get("inicio", 0) > v.duration:
        raise HTTPException(400, "Os horários do chat não batem com este vídeo (começam depois do fim dele).")
    folder = storage.video_dir(video_id)
    save_chat(folder / "chat.json", messages, fmt)
    v.summary = {**(v.summary or {}), "chat": {**summary, "formato": fmt, "arquivo": Path(filename).name[:120]}}
    db.commit()
    return {"chat": v.summary["chat"], "video": video_out(v)}


@router.delete("/videos/{video_id}/chat")
def delete_chat(video_id: int, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    (get_settings().videos_dir / str(video_id) / "chat.json").unlink(missing_ok=True)
    summary = dict(v.summary or {})
    summary.pop("chat", None)
    v.summary = summary
    db.commit()
    return {"video": video_out(v)}


class TwitchClipsIn(BaseModel):
    url: str = Field(min_length=1, max_length=300)
    # segundo da VOD em que este arquivo comeca (quando so um pedaco da live foi baixado)
    offset: float = Field(default=0.0, ge=0, le=48 * 3600)


@router.post("/videos/{video_id}/twitch-clips")
def fetch_twitch_clips(video_id: int, body: TwitchClipsIn, db: DbSession) -> dict:
    """Le os clipes que os espectadores fizeram da VOD (dados publicos da API Helix). Nao baixa video nenhum."""
    from .. import twitch

    v = get_or_404(db, Video, video_id, "Vídeo")
    vod_id = twitch.parse_vod_id(body.url)
    if not vod_id:
        raise HTTPException(400, "Cole o link da VOD (twitch.tv/videos/…). Link de clipe ou de canal não serve.")
    try:
        fetched = twitch.fetch_viewer_clips(vod_id)
    except twitch.TwitchError as exc:
        raise HTTPException(400, str(exc)) from exc
    duration = v.duration or fetched["vod"].get("duration") or 0.0
    if body.offset and fetched["vod"].get("duration") and body.offset >= fetched["vod"]["duration"]:
        raise HTTPException(400, "O início informado passa do fim da VOD.")
    inside = twitch.shift_clips(fetched["clips"], body.offset, duration or math.inf)
    summary = twitch.summary_of(fetched["vod"], inside, len(fetched["clips"]), body.offset)
    twitch.save(storage.video_dir(video_id), {"vod": fetched["vod"], "offset": body.offset, "clips": inside})
    v.summary = {**(v.summary or {}), "twitch": summary}
    db.commit()
    return {"twitch": summary, "video": video_out(v)}


@router.delete("/videos/{video_id}/twitch-clips")
def delete_twitch_clips(video_id: int, db: DbSession) -> dict:
    from .. import twitch

    v = get_or_404(db, Video, video_id, "Vídeo")
    (get_settings().videos_dir / str(video_id) / twitch.FILE_NAME).unlink(missing_ok=True)
    summary = dict(v.summary or {})
    summary.pop("twitch", None)
    v.summary = summary
    db.commit()
    return {"video": video_out(v)}


# ============================================================================ cortes
def _load_analysis(video: Video, prefs: dict | None = None) -> tuple[Signals | None, Transcript | None]:
    vdir = get_settings().videos_dir / str(video.id)
    sig = Signals.load(vdir / "signals.npz") if (vdir / "signals.npz").exists() else None
    tr = load_transcript(vdir / "transcript.json", prefs) if (vdir / "transcript.json").exists() else None
    return sig, tr


def _dirty(c: Clip) -> bool:
    return c.status == "rendered" and not c.render_hash


def _clip(c: Clip, full: bool = False, posting: list[dict] | None = None) -> dict:
    return {**clip_out(c, full), "dirty": _dirty(c), "posting": posting or []}


# o que mostrar no cartao do corte: onde e quando foi (ou vai ser) postado
_POSTING_STATUSES = ("pending_approval", "scheduled", "queued", "publishing", "published", "sent_to_inbox",
                     "needs_action", "failed")


def _posting(db, clip_ids: list[int]) -> dict[int, list[dict]]:
    from ..models import Account
    from ..publish.base import PLATFORMS

    if not clip_ids:
        return {}
    out: dict[int, list[dict]] = {}
    rows = db.execute(select(Publication, Account).outerjoin(Account, Account.id == Publication.account_id)
                      .where(Publication.clip_id.in_(clip_ids), Publication.mode == "api",
                             Publication.status.in_(_POSTING_STATUSES))
                      .order_by(Publication.id)).all()
    for pub, acc in rows:
        when = pub.published_at if pub.status in ("published", "sent_to_inbox") else pub.scheduled_at
        out.setdefault(pub.clip_id, []).append({
            "id": pub.id, "platform": pub.platform, "platform_name": PLATFORMS.get(pub.platform, pub.platform),
            "account": (acc.label or acc.username) if acc else "", "status": pub.status,
            "at": iso(when), "url": pub.external_url or "", "error": pub.last_error or "",
        })
    return out


@router.get("/clips")
def list_clips(db: DbSession, video_id: int | None = None, project_id: int | None = None,
               approval: str | None = None, status: str | None = None) -> list[dict]:
    q = select(Clip).order_by(Clip.video_id.desc(), Clip.start)
    if video_id:
        q = q.where(Clip.video_id == video_id)
    if project_id:
        q = q.where(Clip.project_id == project_id)
    if approval:
        q = q.where(Clip.approval == approval)
    if status:
        q = q.where(Clip.status == status)
    clips = db.scalars(q.limit(500)).all()
    posting = _posting(db, [c.id for c in clips])
    return [_clip(c, posting=posting.get(c.id)) for c in clips]


@router.get("/clips/{clip_id}")
def get_clip(clip_id: int, db: DbSession) -> dict:
    c = get_or_404(db, Clip, clip_id, "Corte")
    out = _clip(c, full=True, posting=_posting(db, [c.id]).get(c.id))
    v = db.get(Video, c.video_id)
    out["video"] = {"id": v.id, "title": v.title, "duration": v.duration, "width": v.width, "height": v.height,
                    "game": v.game, "facecam": v.facecam,
                    "has_file": bool(v.path and Path(v.path).exists())} if v else None
    job = db.scalars(select(Job).where(Job.clip_id == clip_id, Job.type == "clip.render")
                     .order_by(Job.id.desc()).limit(1)).first()
    out["job"] = job_out(job) if job else None
    out["variants"] = [_clip(x) for x in db.scalars(
        select(Clip).where((Clip.variant_of == (c.variant_of or c.id)) | (Clip.id == (c.variant_of or c.id)))).all()
        if x.id != c.id]
    return out


class ManualClipIn(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = ""
    kind: str = "jogada"
    hook_text: str = ""
    render: bool = True


def _build_for(db, video: Video, start: float, end: float, kind: str, hook_text: str,
               intensity: float | None = None, layout: str | None = None) -> tuple[dict, str]:
    project = db.get(Project, video.project_id)
    prefs = prefs_of(project)
    sig, tr = _load_analysis(video, prefs)
    if sig is None or tr is None:
        raise HTTPException(409, "A análise do vídeo ainda não terminou.")
    key = KIND_TO_PROFILE.get(kind, "story")
    lang = (video.language or project.language or "pt")[:2]
    values = effective_values(find_profile(db, key, video.game or project.game, lang), key)
    curve = excitement_curve(sig)
    peaks = [p["t"] for p in find_peaks(curve, sig.rate, min_gap_s=4.0, limit=200, min_z=0.3) if start <= p["t"] <= end]
    plan = build_plan(src=Path(video.path), info=probe(video.path), start=start, end=end, kind=kind,
                      profile_key=key, profile=values, sig=sig, tr=tr, peaks=peaks[:6], hook_text=hook_text,
                      facecam=video.facecam, layout_pref=layout or str(prefs.get("layout") or "auto"),
                      intensity=float(prefs["intensity"] if intensity is None else intensity),
                      brand=dict(project.brand or {}), fps=int(prefs.get("fps") or 30),
                      bleep=str(prefs.get("bleep") or "off"), edit_style=str(prefs.get("edit_style") or "cortes"),
                      cam_height=float(prefs.get("cam_height") or 0.40))
    return plan, key


@router.post("/videos/{video_id}/clips")
def create_manual_clip(video_id: int, body: ManualClipIn, db: DbSession) -> dict:
    v = get_or_404(db, Video, video_id, "Vídeo")
    if not v.path or not Path(v.path).exists():
        raise HTTPException(400, "O arquivo original não está mais disponível.")
    end = min(body.end, v.duration or body.end)
    if end - body.start < 3:
        raise HTTPException(400, "O corte precisa ter pelo menos 3 segundos.")
    if end - body.start > 180:
        raise HTTPException(400, "O corte pode ter no máximo 3 minutos.")
    kind = body.kind if body.kind in MOMENT_KINDS else "jogada"
    plan, key = _build_for(db, v, body.start, end, kind, body.hook_text.strip())
    c = Clip(video_id=v.id, project_id=v.project_id, start=round(body.start, 2), end=round(end, 2),
             title=body.title.strip() or "Corte manual", kind=kind, reason="Corte criado manualmente.",
             score=0.0, signals={"fonte": "manual"}, profile_key=key,
             profile_reason="Perfil escolhido a partir do tipo de momento informado.", plan=plan)
    db.add(c)
    db.commit()
    if body.render:
        enqueue(db, "clip.render", {"clip_id": c.id}, dedupe_key=f"clip.render:{c.id}", video_id=v.id, clip_id=c.id)
    return _clip(c, full=True)


class ClipPatch(BaseModel):
    start: float | None = None
    end: float | None = None
    title: str | None = None
    kind: str | None = None
    plan: dict | None = None
    meta: dict | None = None
    resync_captions: bool = False


PLAN_KEYS = ("layout", "crop", "facecam", "captions", "words", "hook", "texts", "zooms", "sfx", "transitions",
             "silence", "audio", "brand", "fps", "cover_t", "layout_manual", "crop_manual", "nametag", "teaser",
             "cam_focus", "split")


@router.patch("/clips/{clip_id}")
def patch_clip(clip_id: int, body: ClipPatch, db: DbSession) -> dict:
    """Edicao manual: inicio/fim, enquadramento, legendas, efeitos e audio. Exige novo render para valer."""
    c = get_or_404(db, Clip, clip_id, "Corte")
    v = get_or_404(db, Video, c.video_id, "Vídeo")
    plan = copy.deepcopy(c.plan or {})
    changed = False
    if body.plan is not None:
        # tipos conferidos antes de tudo: um texto no lugar do gancho era gravado e derrubava a lista de cortes
        incoming = checks.clean_plan_patch({k: v2 for k, v2 in body.plan.items() if k in PLAN_KEYS},
                                           layouts=LAYOUTS, fonts=FONT_FILES, caption_styles=CAPTION_STYLES)
        video_cam = v.facecam if v.facecam and "x" in v.facecam else None  # ignora o marcador de entrevista
        if incoming.get("layout") == "facecam_split" and not (incoming.get("facecam") or plan.get("facecam")
                                                                or video_cam):
            raise HTTPException(400, "Defina a área da facecam antes de usar o layout dividido.")
        old_crop = plan.get("crop")
        layout_changed = "layout" in incoming and incoming["layout"] != plan.get("layout")
        if layout_changed:
            incoming["layout_manual"] = True
            incoming["layout_reason"] = "Layout definido manualmente."
            if incoming["layout"] == "facecam_split" and not incoming.get("facecam"):
                incoming["facecam"] = plan.get("facecam") or video_cam
            # legenda e gancho acompanham o novo layout, a menos que a posicao tenha vindo junto
            from ..media.reframe import split_cam_h
            from ..media.render import caption_position_for, hook_position_for

            info_now = probe(v.path)
            cam_h = split_cam_h(incoming if "split" in incoming else plan)
            cap = dict(incoming.get("captions") or plan.get("captions") or {})
            if "captions" not in body.plan or "position" not in (body.plan.get("captions") or {}):
                cap["position"] = caption_position_for(incoming["layout"], info_now, 0.68, cam_h)
                incoming["captions"] = cap
            hook_now = incoming.get("hook", plan.get("hook"))
            if (hook_now and plan.get("edit_style") == "cortes"
                    and "position" not in ((body.plan.get("hook") or {}) if isinstance(body.plan.get("hook"), dict)
                                           else {})):
                incoming["hook"] = {**hook_now, "position": hook_position_for(incoming["layout"], info_now, cam_h)}
        if "words" in incoming:
            incoming["words"] = [{"t0": float(w["t0"]), "t1": float(w["t1"]), "text": str(w["text"])[:80]}
                                 for w in incoming["words"] if str(w.get("text", "")).strip()
                                 and float(w["t1"]) > float(w["t0"])]
        if "nametag" in incoming:
            tag = incoming["nametag"] if isinstance(incoming["nametag"], dict) else {}
            incoming["nametag"] = {"enabled": bool(tag.get("enabled")), "text": str(tag.get("text") or "").strip()[:40],
                                   "position": tag.get("position") if tag.get("position") in NAMETAG_POSITIONS
                                   else "auto"}
        if "cam_focus" in incoming:
            spans = []
            for item in incoming["cam_focus"] if isinstance(incoming["cam_focus"], list) else []:
                try:
                    a, b = float(item["start"]), float(item["end"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise HTTPException(400, "Foco na reação inválido.") from exc
                if not (0.6 <= b - a <= 4.0) or a < 0:
                    raise HTTPException(400, "Cada foco na reação precisa ter de 0,6 a 4 s.")
                spans.append({"start": round(a, 2), "end": round(b, 2)})
            incoming["cam_focus"] = sorted(spans, key=lambda s: s["start"])[:6]
        if "split" in incoming:
            from ..media.reframe import split_cam_h

            incoming["split"] = {"cam_h": split_cam_h({"split": incoming["split"]})}
        if "teaser" in incoming:
            raw = incoming["teaser"]
            if raw is None or (isinstance(raw, dict) and raw.get("enabled") is False):
                incoming["teaser"] = None if raw is None else {**raw, "enabled": False}
            else:
                try:
                    a, b = float(raw["start"]), float(raw["end"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise HTTPException(400, "Abertura inválida.") from exc
                dur = (body.end if body.end is not None else c.end) - (body.start if body.start is not None else c.start)
                if a < 1.0 or b > dur or not (0.8 <= b - a <= 4.0):
                    raise HTTPException(400, "A abertura precisa ter de 0,8 a 4 s, a partir de 1 s do corte.")
                incoming["teaser"] = {"enabled": True, "start": round(a, 2), "end": round(b, 2),
                                      "sfx": raw.get("sfx", "whoosh") if raw.get("sfx") in ("whoosh", "glitch", "")
                                      else "whoosh"}
        plan.update(incoming)
        # "Voltar ao automatico": desligar o ajuste manual recalcula enquadramento/layout na hora
        back_to_auto_crop = incoming.get("crop_manual") is False and "crop" not in incoming
        back_to_auto_layout = incoming.get("layout_manual") is False and "layout" not in incoming
        # layout trocado a mao: o caminho do recorte e refeito para a janela do novo layout (no camera + jogo ele
        # fica fora da webcam), a menos que o enquadramento tambem tenha sido mexido a mao
        recrop = layout_changed and not plan.get("crop_manual") and incoming.get("crop", old_crop) == old_crop
        if (back_to_auto_crop or back_to_auto_layout or recrop) and v.path and Path(v.path).exists():
            from ..media.reframe import analyze_framing
            from ..media.render import caption_position_for

            info_ = probe(v.path)
            cam = plan.get("facecam") or (v.facecam if v.facecam and "x" in v.facecam else None)
            if v.facecam and v.facecam.get("talking_head"):
                cam = v.facecam
            preferred = "auto" if back_to_auto_layout or not plan.get("layout_manual") else plan.get("layout", "auto")
            from ..media.reframe import split_cam_h as _cam_h

            framing = analyze_framing(Path(v.path), info_, c.start, c.end, facecam=cam, preferred=preferred,
                                      profile_key=plan.get("profile", ""), split_cam_h=_cam_h(plan))
            layout_now = framing.layout if back_to_auto_layout else (plan.get("layout") or framing.layout)
            plan["crop"] = {"keyframes": crop_keyframes(Path(v.path), framing, layout_now, c.start, c.end)}
            plan["crop_manual"] = False
            if back_to_auto_layout:
                plan["layout"], plan["layout_reason"], plan["layout_manual"] = framing.layout, framing.reason, False
                plan["full_frame"] = framing.full_frame_plan()
                plan["facecam"] = cam if framing.layout == "facecam_split" and cam and "x" in cam else None
                cap = dict(plan.get("captions") or {})
                cap["position"] = caption_position_for(framing.layout, info_, 0.68)
                plan["captions"] = cap
        if "silence" in incoming:
            # a lista de trechos mantidos e sempre recalculada no servidor
            sil = dict(plan.get("silence") or {})
            sil["keep"] = []
            if sil.get("enabled"):
                sig_, tr_ = _load_analysis(v, _project_prefs(db, v))
                if sig_ is not None and tr_ is not None:
                    from ..editing import removable_pauses
                    from ..media.timeline import build_keep_segments

                    segs = build_keep_segments(c.end - c.start, removable_pauses(sig_, tr_, c.start, c.end),
                                               max_pause=float(sil.get("max_pause", 0.7)))
                    sil["keep"] = [[a, b] for a, b in segs]
            plan["silence"] = sil
        if "layout_reason" in incoming:
            plan["layout_reason"] = incoming["layout_reason"]
        changed = True

    new_start = c.start if body.start is None else max(0.0, round(body.start, 2))
    new_end = c.end if body.end is None else min(v.duration or body.end, round(body.end, 2))
    if (new_start, new_end) != (c.start, c.end):
        if new_end - new_start < 3:
            raise HTTPException(400, "O corte precisa ter pelo menos 3 segundos.")
        if new_end - new_start > 180:
            raise HTTPException(400, "O corte pode ter no máximo 3 minutos.")
        if not v.path or not Path(v.path).exists():
            raise HTTPException(400, "O arquivo original não está mais disponível.")
        sig, tr = _load_analysis(v, _project_prefs(db, v))
        key = plan.get("profile") or c.profile_key
        values = effective_values(find_profile(db, key, v.game, (v.language or "pt")[:2]), key)
        plan = rebuild_for_range(plan, src=Path(v.path), info=probe(v.path), old_start=c.start,
                                 new_start=new_start, new_end=new_end, sig=sig, tr=tr, profile=values,
                                 facecam=plan.get("facecam") or v.facecam,
                                 keep_words=not body.resync_captions and body.plan is not None
                                 and "words" in body.plan)
        c.start, c.end = new_start, new_end
        changed = True
    elif body.resync_captions:
        _, tr = _load_analysis(v, _project_prefs(db, v))
        if tr is not None:
            dur = c.end - c.start
            plan["words"] = [{"t0": round(max(0.0, w["t0"] - c.start), 3),
                              "t1": round(min(dur, w["t1"] - c.start), 3), "text": w["text"]}
                             for w in tr.words(c.start, c.end)]
            changed = True
    if body.title is not None:
        c.title = body.title.strip()[:300]
    if body.kind is not None and body.kind in MOMENT_KINDS:
        c.kind = body.kind
    if body.meta is not None:
        from ..ai.metadata import sanitize

        old_cover_text = cover.desired_text(c.meta, c.plan)
        c.meta = {**sanitize(checks.clean_meta_patch(body.meta)), "source": "editado manualmente"}
        # a capa e montada de novo com o texto novo quando o corte e gravado (media/cover.py); corte renderizado
        # antes da capa com texto nao tem o quadro limpo: um novo render (sem trocar os textos) escreve o texto
        if (cover.desired_text(c.meta, plan) != old_cover_text and not changed and c.render_hash
                and cover.needs_rerender_for_text(c)):
            enqueue(db, "clip.render", {"clip_id": c.id}, dedupe_key=f"clip.render:{c.id}", video_id=c.video_id,
                    clip_id=c.id)
    if changed:
        c.plan = plan
        c.render_hash = ""  # marca como "precisa renderizar de novo"
        if c.approval == "approved":
            scheduled = db.scalars(select(Publication).where(
                Publication.clip_id == c.id, Publication.status.in_(("scheduled", "queued", "publishing")))).first()
            if scheduled:
                raise HTTPException(409, "Este corte tem publicação agendada. Cancele a publicação antes de editar.")
            c.approval = "pending"
    db.commit()
    exports.refresh_text(c)
    return _clip(c, full=True)


class RenderIn(BaseModel):
    refresh_meta: bool = False


@router.post("/clips/{clip_id}/render")
def render_clip_route(clip_id: int, db: DbSession, body: RenderIn | None = None) -> dict:
    c = get_or_404(db, Clip, clip_id, "Corte")
    job = enqueue(db, "clip.render", {"clip_id": c.id, "refresh_meta": bool(body and body.refresh_meta)},
                  dedupe_key=f"clip.render:{c.id}", video_id=c.video_id, clip_id=c.id, priority=80)
    return {"job": job_out(job)}


@router.post("/clips/{clip_id}/cancel")
def cancel_clip(clip_id: int, db: DbSession) -> dict:
    get_or_404(db, Clip, clip_id, "Corte")
    # so o render: uma publicacao deste corte que esteja na fila nao e cancelada por este botao
    return {"cancelled_jobs": cancel_for(db, clip_id=clip_id, job_type="clip.render")}


@router.post("/clips/{clip_id}/approve")
def approve_clip(clip_id: int, db: DbSession) -> dict:
    c = get_or_404(db, Clip, clip_id, "Corte")
    if c.status != "rendered" or _dirty(c):
        raise HTTPException(409, "Renderize o corte (com as últimas alterações) antes de aprovar.")
    c.approval = "approved"
    db.flush()
    created = []
    try:
        created = autopilot_schedule(db, c)
    except ScheduleError:
        pass
    db.commit()
    exports.export_clip(c.id)  # rejeitado e depois aprovado: volta para a pasta de cortes prontos
    # sem conta conectada com postagem automatica, aprovar nao agenda nada: a tela avisa para conectar uma
    from ..models import Account

    has_auto = db.scalars(select(Account.id).where(Account.auto_publish.is_(True), Account.paused.is_(False),
                                                   Account.status == "connected")).first() is not None
    return {**_clip(c, posting=_posting(db, [c.id]).get(c.id)), "scheduled": len(created),
            "auto_accounts": has_auto}


@router.post("/clips/{clip_id}/reject")
def reject_clip(clip_id: int, db: DbSession) -> dict:
    c = get_or_404(db, Clip, clip_id, "Corte")
    c.approval = "rejected"
    for p in db.scalars(select(Publication).where(Publication.clip_id == c.id,
                                                  Publication.status.in_(("scheduled", "pending_approval")))).all():
        p.status = "cancelled"
        p.dedupe_key = f"{p.dedupe_key}:cancelled:{p.id}"
    exports.unexport(c)
    db.commit()
    return _clip(c)


class VariantIn(BaseModel):
    label: str = Field(default="", max_length=80)
    caption_style: str | None = None
    caption_font: str | None = None
    hook_text: str | None = None
    intensity: float | None = Field(default=None, ge=0, le=1)
    start_offset: float = 0.0


@router.post("/clips/{clip_id}/variant")
def create_variant(clip_id: int, body: VariantIn, db: DbSession) -> dict:
    """Cria outra versao do mesmo corte (abertura, legenda ou ritmo diferentes) para teste."""
    c = get_or_404(db, Clip, clip_id, "Corte")
    v = get_or_404(db, Video, c.video_id, "Vídeo")
    root = c.variant_of or c.id
    count = db.scalar(select(func.count(Clip.id)).where(Clip.variant_of == root)) or 0
    if count >= 5:
        raise HTTPException(409, "Limite de 5 variações por corte (evita publicações repetitivas).")
    start = max(0.0, c.start + body.start_offset)
    if c.end - start < 3:
        raise HTTPException(400, "A variação ficaria curta demais.")
    hook = body.hook_text if body.hook_text is not None else ((c.plan or {}).get("hook") or {}).get("text", "")
    changes = []
    if body.intensity is not None or abs(body.start_offset) > 0.05:
        plan, _ = _build_for(db, v, start, c.end, c.kind, hook or "", intensity=body.intensity,
                             layout=(c.plan or {}).get("layout") if (c.plan or {}).get("layout_manual") else None)
        if body.intensity is not None:
            changes.append(f"ritmo/intensidade {body.intensity:.0%}")
        if abs(body.start_offset) > 0.05:
            changes.append(f"abertura deslocada em {body.start_offset:+.1f} s")
    else:
        plan = copy.deepcopy(c.plan or {})
        if body.hook_text is not None:
            plan["hook"] = {**(plan.get("hook") or {"start": 0.0, "end": 2.6, "position": 0.15}),
                            "text": body.hook_text[:60]} if body.hook_text.strip() else None
            changes.append("gancho diferente")
    if body.caption_style and body.caption_style in CAPTION_STYLES:
        plan["captions"] = {**(plan.get("captions") or {}), "style": body.caption_style}
        changes.append(f"legenda “{CAPTION_STYLES[body.caption_style]}”")
    if body.caption_font and body.caption_font in FONT_FILES:
        plan["captions"] = {**(plan.get("captions") or {}), "font": body.caption_font}
        changes.append(f"fonte {body.caption_font}")
    if not changes:
        raise HTTPException(400, "Informe pelo menos uma diferença para a variação.")
    plan["references"] = (c.plan or {}).get("references")
    nv = Clip(video_id=c.video_id, project_id=c.project_id, start=round(start, 2), end=c.end, title=c.title,
              kind=c.kind, reason=c.reason, score=c.score, signals=c.signals, profile_key=c.profile_key,
              profile_reason=c.profile_reason, plan=plan, variant_of=root,
              variant_label=body.label.strip() or "; ".join(changes))
    db.add(nv)
    db.commit()
    enqueue(db, "clip.render", {"clip_id": nv.id,
                                "variant_hint": "Esta é uma variação de teste: escreva título e legendas "
                                                "diferentes da versão original, mantendo a fidelidade ao conteúdo."},
            dedupe_key=f"clip.render:{nv.id}", video_id=nv.video_id, clip_id=nv.id)
    return _clip(nv, full=True)


@router.delete("/clips/{clip_id}")
def delete_clip(clip_id: int, db: DbSession) -> dict:
    c = get_or_404(db, Clip, clip_id, "Corte")
    cancel_for(db, clip_id=clip_id)
    _remove_clip_files(db, [c.id])
    exports.unexport(c)
    db.delete(c)
    db.commit()
    return {"ok": True}


def _clip_file(db, clip_id: int, attr: str, media: str, download: bool = False) -> FileResponse:
    c = get_or_404(db, Clip, clip_id, "Corte")
    path = getattr(c, attr)
    if not path or not Path(path).exists():
        raise HTTPException(404, "Arquivo ainda não gerado.")
    name = f"clipador_{clip_id}{Path(path).suffix}"
    return FileResponse(path, media_type=media, filename=name if download else None)


@router.get("/clips/{clip_id}/file")
def clip_file(clip_id: int, db: DbSession, download: bool = False) -> FileResponse:
    return _clip_file(db, clip_id, "output_path", "video/mp4", download)


@router.get("/clips/{clip_id}/cover")
def clip_cover(clip_id: int, db: DbSession, download: bool = False) -> FileResponse:
    resp = _clip_file(db, clip_id, "cover_path", "image/jpeg", download)
    # a capa muda sem novo render quando o texto da capa e editado: o navegador confere antes de usar a copia
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@router.get("/clips/{clip_id}/srt")
def clip_srt(clip_id: int, db: DbSession) -> FileResponse:
    return _clip_file(db, clip_id, "srt_path", "application/x-subrip", True)


# ============================================================================ cortes longos horizontais (16:9)
from .. import longform  # noqa: E402  (bloco dos cortes longos)


class LongCutIn(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    title: str = Field(default="", max_length=300)
    remove_dead: bool = True
    min_dead_s: float = 6.0
    render: bool = True
    thumb_text: str = Field(default="", max_length=120)


def _long_cut_duration(v: Video) -> float:
    if v.duration:
        return float(v.duration)
    try:
        return float(probe(v.path).duration)
    except Exception:  # noqa: BLE001
        return 0.0


@router.get("/videos/{video_id}/long-cuts/suggest")
def suggest_long_cuts(video_id: int, db: DbSession) -> dict:
    """Sessoes sugeridas para cortes longos: a live dividida nas paradas longas (heuristica, para conferir)."""
    v = get_or_404(db, Video, video_id, "Vídeo")
    sig, tr = _load_analysis(v, _project_prefs(db, v))
    if sig is None or tr is None:
        raise HTTPException(409, "A análise do vídeo ainda não terminou.")
    duration = _long_cut_duration(v) or sig.duration
    return {"sessions": longform.suggest_sessions(sig, tr, duration),
            "aviso": "Sugestão automática a partir de pausas longas, silêncio e tela parada; confira antes de criar."}


@router.post("/videos/{video_id}/long-cuts")
def create_long_cut(video_id: int, body: LongCutIn, db: DbSession) -> dict:
    """Cria um corte longo horizontal (sessao, react ou assunto inteiro) e, se pedido, ja manda renderizar."""
    v = get_or_404(db, Video, video_id, "Vídeo")
    if not v.path or not Path(v.path).exists():
        raise HTTPException(400, "O arquivo original não está mais disponível.")
    duration = _long_cut_duration(v)
    start, end = round(body.start, 2), round(body.end, 2)
    if duration and (start >= duration or end > duration + 0.5):
        raise HTTPException(400, "O trecho escolhido passa do fim do vídeo.")
    end = min(end, duration) if duration else end
    if end - start < longform.MIN_LONG_S:
        raise HTTPException(400, "O corte longo precisa ter pelo menos 1 minuto.")
    if end - start > longform.MAX_LONG_S:
        raise HTTPException(400, "O corte longo pode ter no máximo 4 horas.")
    project = db.get(Project, v.project_id)
    prefs = prefs_of(project) if project else dict(DEFAULT_PREFS)
    sig, tr = _load_analysis(v, prefs)
    if body.remove_dead and (sig is None or tr is None):
        raise HTTPException(409, "A análise do vídeo ainda não terminou (ela encontra os trechos parados).")
    min_dead = float(max(3.0, min(60.0, body.min_dead_s)))
    plan = longform.build_long_plan(start=start, end=end, sig=sig, tr=tr, remove_dead=body.remove_dead,
                                    min_dead_s=min_dead, thumb_text=body.thumb_text,
                                    facecam=longform.cam_rect_of(v.facecam, prefs.get("cam_rect")))
    removed = float((plan.get("silence") or {}).get("removed_s") or 0.0)
    c = Clip(video_id=v.id, project_id=v.project_id, start=start, end=end,
             title=body.title.strip()[:300] or longform.long_title(start, end), kind="historia",
             reason="Corte longo horizontal criado manualmente.", score=0.0,
             signals={"fonte": "corte_longo", "tempo_removido_s": round(removed, 1),
                      "trechos_removidos": int((plan.get("silence") or {}).get("cuts") or 0)},
             profile_key="story", status="candidate", approval="pending",
             profile_reason="Corte longo (16:9): a live como foi transmitida, sem legenda nem gancho na tela; "
                            "só os trechos parados saem.", plan=plan)
    db.add(c)
    db.commit()
    if body.render:
        enqueue(db, "clip.render", {"clip_id": c.id}, dedupe_key=f"clip.render:{c.id}", video_id=v.id, clip_id=c.id)
    return _clip(c, full=True)


@router.get("/meta")
def meta() -> dict:
    """Enumeracoes usadas pela interface."""
    from ..media.sfx import SFX_NAMES
    from ..profiles import PROFILE_NAMES
    from ..publish.base import PLATFORMS, SPECS

    from ..media.captions import HOOK_STYLES

    return {"layouts": LAYOUTS, "caption_styles": CAPTION_STYLES, "fonts": list(FONT_FILES), "sfx": SFX_NAMES,
            "hook_styles": HOOK_STYLES, "edit_styles": EDIT_STYLES,
            "kinds": MOMENT_KINDS, "profiles": PROFILE_NAMES, "platforms": PLATFORMS, "specs": SPECS,
            "kind_to_profile": KIND_TO_PROFILE, "default_prefs": DEFAULT_PREFS,
            "profile_bases": {k: {"duration": v["duration"], "notes": v["notes"]} for k, v in BASE_PROFILES.items()}}
