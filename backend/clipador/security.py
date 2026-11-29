"""Autenticacao local, sessoes e cifragem de credenciais.

- Senhas: Argon2id.
- Sessoes: token aleatorio em cookie HttpOnly; no banco fica apenas o SHA-256 do token.
- Tokens OAuth: cifrados com Fernet (chave derivada da chave mestra). Nunca saem do backend.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import timedelta
from typing import Annotated, Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Cookie, Depends, HTTPException, status
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db, utcnow
from .models import AuthSession, User

COOKIE_NAME = "clipador_session"
_hasher = PasswordHasher()


# ------------------------------------------------------------------ senhas
def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, Exception):
        return False


# ------------------------------------------------------------------ sessoes
def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(40)
    db.add(
        AuthSession(
            token_hash=_hash_token(token),
            user_id=user.id,
            expires_at=utcnow() + timedelta(days=get_settings().session_days),
        )
    )
    db.commit()
    return token


def destroy_session(db: Session, token: str) -> None:
    row = db.get(AuthSession, _hash_token(token))
    if row:
        db.delete(row)
        db.commit()


def get_current_user(
    db: Annotated[Session, Depends(get_db)],
    session_token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
) -> User:
    if not session_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão ausente. Faça login.")
    row = db.get(AuthSession, _hash_token(session_token))
    if not row or row.expires_at < utcnow():
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessão expirada. Faça login novamente.")
    user = db.get(User, row.user_id)
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Usuário não encontrado.")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
DbSession = Annotated[Session, Depends(get_db)]


# ------------------------------------------------------------------ cifragem
def _fernet() -> Fernet:
    digest = hashlib.sha256(("fernet:" + get_settings().master_secret()).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_json(data: dict[str, Any]) -> str:
    return _fernet().encrypt(json.dumps(data).encode()).decode()


def decrypt_json(blob: str) -> dict[str, Any]:
    if not blob:
        return {}
    try:
        return json.loads(_fernet().decrypt(blob.encode()).decode())
    except (InvalidToken, ValueError) as exc:
        raise ValueError("Não foi possível decifrar as credenciais (a chave mestra mudou?).") from exc


# ------------------------------------------------------------------ estado OAuth assinado
def sign_state(payload: dict[str, Any], ttl_seconds: int = 900) -> str:
    body = dict(payload)
    body["exp"] = int(time.time()) + ttl_seconds
    raw = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(get_settings().master_secret().encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{raw}.{sig}"


def verify_state(state: str) -> dict[str, Any]:
    try:
        raw, sig = state.rsplit(".", 1)
    except ValueError as exc:
        raise ValueError("Estado OAuth inválido.") from exc
    expected = hmac.new(get_settings().master_secret().encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        raise ValueError("Assinatura do estado OAuth inválida.")
    body = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    if body.get("exp", 0) < time.time():
        raise ValueError("A autorização expirou. Tente conectar novamente.")
    return body
