"""Referencias pesquisadas e perfis de edicao."""

from __future__ import annotations

import math
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from ..ai import games
from ..config import get_settings
from ..jobs.queue import enqueue
from ..models import EditingProfile, ReferenceVideo
from ..profiles import BASE_PROFILES, ensure_base_profiles
from ..security import DbSession, get_current_user
from .serializers import iso, job_out, profile_out, reference_out

router = APIRouter(prefix="/api", tags=["referencias"], dependencies=[Depends(get_current_user)])

DISCLOSURE = (
    "Fonte: YouTube (dados públicos via YouTube Data API). Visualizações, curtidas, comentários e inscritos são "
    "dados do YouTube. “Views/dia”, “relação com o canal” e “nota” são métricas calculadas pelo Clipador, não "
    "pelo YouTube. Retenção e outros dados privados de terceiros não estão disponíveis. Padrões visuais são "
    "estimados a partir da miniatura pública. Os dados são atualizados ou apagados em até 30 dias."
)


@router.get("/references")
def list_references(db: DbSession, game: str = "", language: str = "", category: str = "",
                    limit: int = 120) -> dict:
    q = select(ReferenceVideo).order_by(ReferenceVideo.score.desc())
    if game:
        q = q.where(ReferenceVideo.game == games.canonical(game))
    if language:
        q = q.where(ReferenceVideo.language == language)
    if category:
        q = q.where(ReferenceVideo.category == category)
    rows = db.scalars(q.limit(max(1, min(300, limit)))).all()
    groups = db.execute(select(ReferenceVideo.game, ReferenceVideo.language, func.count(ReferenceVideo.id),
                               func.max(ReferenceVideo.fetched_at))
                        .group_by(ReferenceVideo.game, ReferenceVideo.language)).all()
    return {"items": [reference_out(r) for r in rows], "disclosure": DISCLOSURE,
            "configured": bool(get_settings().youtube_api_key),
            "games": [{"game": g, "language": lang, "count": n, "analyzed_at": iso(t)} for g, lang, n, t in groups]}


class RefreshIn(BaseModel):
    game: str = Field(min_length=1, max_length=160)
    language: str = "pt"


@router.post("/references/refresh")
def refresh(body: RefreshIn, db: DbSession) -> dict:
    if not get_settings().youtube_api_key:
        raise HTTPException(400, "Configure a chave da API do YouTube em Configurações › Chaves para pesquisar "
                                 "referências.")
    game = games.canonical(body.game)
    job = enqueue(db, "references.refresh", {"game": game, "language": body.language[:2]},
                  dedupe_key=f"references:{game}:{body.language[:2]}", priority=90)
    return {"job": job_out(job)}


@router.get("/profiles")
def list_profiles(db: DbSession, game: str = "") -> list[dict]:
    ensure_base_profiles(db)
    q = select(EditingProfile).order_by(EditingProfile.game, EditingProfile.key)
    if game:
        q = q.where(EditingProfile.game.in_(("", games.canonical(game))))
    return [profile_out(p) for p in db.scalars(q).all()]


@router.get("/profiles/{profile_id}")
def get_profile(profile_id: int, db: DbSession) -> dict:
    p = db.get(EditingProfile, profile_id)
    if p is None:
        raise HTTPException(404, "Perfil não encontrado.")
    refs = db.scalars(select(ReferenceVideo).where(ReferenceVideo.id.in_(p.reference_ids or [0]))
                      .order_by(ReferenceVideo.score.desc())).all()
    return {**profile_out(p, refs), "disclosure": DISCLOSURE}


def _shape(values: list) -> Any:
    """Formato de um campo do perfil, juntando o que aparece em todos os perfis base."""
    dicts = [v for v in values if isinstance(v, dict)]
    if dicts:
        keys = {k for d in dicts for k in d}
        return {k: _shape([d[k] for d in dicts if k in d]) for k in keys}
    return type(values[0])


OVERRIDE_SHAPE: dict[str, Any] = _shape(list(BASE_PROFILES.values()))


def _clean_value(value: Any, shape: Any, path: str) -> Any:
    if isinstance(shape, dict):
        if not isinstance(value, dict):
            raise HTTPException(400, f"Ajuste do perfil inválido em “{path}”: esperado um grupo de valores.")
        return {k: _clean_value(v, shape[k], f"{path}.{k}") for k, v in value.items() if k in shape}
    if shape is bool:
        if not isinstance(value, bool):
            raise HTTPException(400, f"Ajuste do perfil inválido em “{path}”: esperado sim/não.")
        return value
    if shape in (int, float):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise HTTPException(400, f"Ajuste do perfil inválido em “{path}”: esperado um número.")
        return value
    if not isinstance(value, str):
        raise HTTPException(400, f"Ajuste do perfil inválido em “{path}”: esperado um texto.")
    return value[:300]


def clean_overrides(raw: dict) -> dict:
    """Ajustes manuais com o mesmo formato dos perfis base (um texto no lugar de "duration" quebrava o corte manual)."""
    return {k: _clean_value(v, OVERRIDE_SHAPE[k], k) for k, v in raw.items() if k in OVERRIDE_SHAPE}


class ProfilePatch(BaseModel):
    overrides: dict[str, Any] | None = None
    derived_apply: dict[str, bool] | None = None


@router.patch("/profiles/{profile_id}")
def patch_profile(profile_id: int, body: ProfilePatch, db: DbSession) -> dict:
    """Ajuste manual: sobrescrever valores ou ligar/desligar um padrao vindo das referencias."""
    p = db.get(EditingProfile, profile_id)
    if p is None:
        raise HTTPException(404, "Perfil não encontrado.")
    if body.overrides is not None:
        p.overrides = clean_overrides(body.overrides)
    if body.derived_apply:
        derived = dict(p.derived or {})
        for path, flag in body.derived_apply.items():
            if path in derived and isinstance(derived[path], dict):
                # "user_apply" marca a escolha como sua: a proxima atualizacao das referencias a preserva
                derived[path] = {**derived[path], "apply": bool(flag), "user_apply": bool(flag)}
        p.derived = derived
    db.commit()
    return profile_out(p)
