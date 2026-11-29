"""Notificacoes internas (aparecem no painel). Usadas quando algo precisa da intervencao do usuario."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import session_scope
from .models import Notification


def notify(db: Session | None, level: str, title: str, body: str = "", link: str = "", dedupe_key: str = "") -> None:
    """`level`: info | warning | action. Com `dedupe_key`, nao repete um aviso ainda nao lido."""

    def _add(session: Session) -> None:
        if dedupe_key:
            exists = session.scalars(select(Notification).where(
                Notification.dedupe_key == dedupe_key, Notification.read.is_(False)).limit(1)).first()
            if exists:
                exists.body = body[:2000]
                return
        session.add(Notification(level=level, title=title[:300], body=body[:2000], link=link, dedupe_key=dedupe_key))

    if db is not None:
        _add(db)
        db.commit()
    else:
        with session_scope() as s:
            _add(s)
