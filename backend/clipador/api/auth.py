"""Login local. O primeiro acesso cria o usuario administrador."""

from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select

from ..config import get_settings
from ..models import User
from ..security import (COOKIE_NAME, CurrentUser, DbSession, create_session, destroy_session, hash_password,
                        verify_password)

router = APIRouter(prefix="/api/auth", tags=["auth"])

_FAILS: dict[str, list[float]] = {}
MAX_FAILS, WINDOW = 6, 300.0


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=8, max_length=200)


class PasswordChange(BaseModel):
    current: str
    new: str = Field(min_length=8, max_length=200)


def _set_cookie(response: Response, token: str) -> None:
    s = get_settings()
    response.set_cookie(COOKIE_NAME, token, max_age=s.session_days * 86400, httponly=True, samesite="lax",
                        secure=s.cookie_secure, path="/")


def _throttle(request: Request) -> str:
    # endereco da conexao: o servidor sobe sem proxy_headers (main.run), entao um cabecalho nao muda este valor
    ip = request.client.host if request.client else "local"
    now = time.time()
    for key, times in list(_FAILS.items()):
        if not times or now - times[-1] >= WINDOW:
            _FAILS.pop(key, None)  # sem falha recente: a chave sai, para o dicionario nao crescer sem limite
    recent = [t for t in _FAILS.get(ip, []) if now - t < WINDOW]
    if recent:
        _FAILS[ip] = recent
    if len(recent) >= MAX_FAILS:
        raise HTTPException(429, "Muitas tentativas. Aguarde alguns minutos e tente de novo.")
    return ip


@router.get("/status")
def status(db: DbSession, session_token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None) -> dict:
    from ..db import utcnow
    from ..models import AuthSession
    from ..security import _hash_token

    has_user = (db.scalar(select(func.count(User.id))) or 0) > 0
    user = None
    if session_token:
        row = db.get(AuthSession, _hash_token(session_token))
        if row and row.expires_at > utcnow():
            u = db.get(User, row.user_id)
            user = {"id": u.id, "username": u.username} if u else None
    return {"needs_setup": not has_user, "user": user}


@router.post("/setup")
def setup(body: Credentials, db: DbSession, response: Response) -> dict:
    if (db.scalar(select(func.count(User.id))) or 0) > 0:
        raise HTTPException(409, "O usuário administrador já foi criado. Faça login.")
    user = User(username=body.username.strip(), password_hash=hash_password(body.password))
    db.add(user)
    db.commit()
    _set_cookie(response, create_session(db, user))
    return {"user": {"id": user.id, "username": user.username}}


@router.post("/login")
def login(body: Credentials, db: DbSession, response: Response, request: Request) -> dict:
    ip = _throttle(request)
    user = db.scalars(select(User).where(User.username == body.username.strip())).first()
    if not user or not verify_password(body.password, user.password_hash):
        _FAILS.setdefault(ip, []).append(time.time())
        raise HTTPException(401, "Usuário ou senha incorretos.")
    _FAILS.pop(ip, None)
    _set_cookie(response, create_session(db, user))
    return {"user": {"id": user.id, "username": user.username}}


@router.post("/logout")
def logout(db: DbSession, response: Response,
           session_token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None) -> dict:
    if session_token:
        destroy_session(db, session_token)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.post("/password")
def change_password(body: PasswordChange, user: CurrentUser, db: DbSession, request: Request,
                    session_token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None) -> dict:
    from ..models import AuthSession
    from ..security import _hash_token

    # a senha atual errada conta no mesmo limite do login: sem isso, quem pega uma sessao aberta testava senhas
    ip = _throttle(request)
    if not verify_password(body.current, user.password_hash):
        _FAILS.setdefault(ip, []).append(time.time())
        raise HTTPException(400, "A senha atual não confere.")
    _FAILS.pop(ip, None)
    user.password_hash = hash_password(body.new)
    # as outras sessoes abertas (outro navegador/computador) caem; esta continua
    keep = _hash_token(session_token) if session_token else ""
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.token_hash != keep))
    db.commit()
    return {"ok": True}
