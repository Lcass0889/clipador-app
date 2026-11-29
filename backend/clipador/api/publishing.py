"""Contas conectadas (OAuth), calendario e publicacoes."""

from __future__ import annotations

import html
import io
import secrets
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..config import get_settings
from ..db import utcnow
from ..jobs.queue import ACTIVE, enqueue, request_cancel
from ..models import Account, Clip, Job, MetricSnapshot, Project, Publication, Setting
from ..publish import instagram, tiktok, youtube
from ..publish.base import PLATFORMS, PublishError
from ..publish.scheduler import (ScheduleError, build_manual_package, create_publication, manual_package_dir,
                                 next_slot, slot_allowed)
from ..security import CurrentUser, DbSession, decrypt_json, encrypt_json, get_current_user, sign_state, verify_state
from .serializers import account_out, publication_out

router = APIRouter(prefix="/api", tags=["publicacao"])
auth = [Depends(get_current_user)]

# Passo a passo para criar o app em cada plataforma (mostrado no assistente de conexão) e o que esperar dele.
SETUP = {
    "youtube": {
        "console_url": "https://console.cloud.google.com/apis/credentials",
        "console_label": "Abrir o Google Cloud Console",
        "steps": [
            "No Google Cloud Console, crie um projeto (ou escolha um que você já tenha).",
            "Em “APIs e serviços › Biblioteca”, ative a YouTube Data API v3 e a YouTube Analytics API.",
            "Em “Tela de consentimento OAuth”, escolha o público “Externo” e adicione o seu e-mail como usuário de "
            "teste.",
            "Em “Credenciais › Criar credenciais › ID do cliente OAuth”, escolha “Aplicativo da Web” e cole o "
            "endereço de retorno abaixo em “URIs de redirecionamento autorizados”.",
            "Copie o ID do cliente e a chave secreta do cliente para os campos abaixo.",
        ],
        "limits": [
            "Com a tela de consentimento em modo “Teste”, o acesso expira a cada 7 dias e será preciso reconectar. "
            "Publicar o app (“Em produção”) remove esse prazo; para uso pessoal não é exigida verificação, mas o "
            "Google mostra um aviso de app não verificado na hora de autorizar.",
            "Cota padrão: 100 envios de vídeo por dia por projeto. Vídeo vertical de até 3 minutos vira Short "
            "automaticamente (não existe marcação via API).",
        ],
    },
    "instagram": {
        "console_url": "https://developers.facebook.com/apps",
        "console_label": "Abrir a Meta for Developers",
        "steps": [
            "Confira a conta: ela precisa ser profissional (Comercial ou Criador de conteúdo) e estar vinculada a "
            "uma Página do Facebook que você administra.",
            "Na Meta for Developers, crie um app e adicione o produto “Login do Facebook”, com as permissões de "
            "publicação no Instagram.",
            "Em “Login do Facebook › Configurações”, cole o endereço de retorno abaixo em “URIs de redirecionamento "
            "do OAuth válidos”.",
            "Em “Configurações do app › Básico”, copie o ID do app e a chave secreta do app para os campos abaixo.",
        ],
        "limits": [
            "Para publicar na sua própria conta basta o acesso padrão, com o seu usuário tendo função no app (não "
            "exige App Review).",
            "O acesso vale 60 dias; depois disso é preciso reconectar.",
            "Se a Meta recusar o endereço http://localhost, use “Colar token”: gere um token de acesso de usuário no "
            "painel da Meta e cole no Clipador.",
        ],
    },
    "tiktok": {
        "console_url": "https://developers.tiktok.com/apps",
        "console_label": "Abrir o TikTok for Developers",
        "steps": [
            "No TikTok for Developers, crie um app do tipo “Desktop”.",
            "Adicione os produtos Login Kit e Content Posting API.",
            "Em Login Kit, registre o endereço de retorno abaixo.",
            "Copie a Client key e o Client secret para os campos abaixo.",
        ],
        "limits": [
            "Apps não auditados só publicam em contas PRIVADAS, e o vídeo sai como “somente eu”. A auditoria do "
            "TikTok não aceita ferramentas de uso pessoal para postar nas próprias contas.",
            "Por isso o padrão é o modo “caixa de entrada”: o Clipador envia o vídeo para o seu TikTok e você "
            "conclui a publicação no app (legenda e privacidade são definidas lá).",
            "Alternativas: Direct Post (fica privado enquanto o app não for auditado) ou exportação manual.",
        ],
    },
}
LIMITATIONS = {key: [*info["steps"], *info["limits"]] for key, info in SETUP.items()}  # formato antigo ("notes")
APP_GROUPS = {"youtube": "youtube_oauth", "instagram": "instagram_oauth", "tiktok": "tiktok_oauth"}
ATTEMPT_TTL = timedelta(hours=1)


def _acc(db, account_id: int) -> Account:
    a = db.get(Account, account_id)
    if a is None:
        raise HTTPException(404, "Conta não encontrada.")
    return a


# ============================================================================ contas e OAuth
@router.get("/accounts", dependencies=auth)
def list_accounts(db: DbSession) -> dict:
    from .. import settings_store

    s = get_settings()
    form = settings_store.describe()
    groups = {g["key"]: g for g in form["groups"]}
    configured = {"youtube": youtube.configured(), "instagram": instagram.configured(), "tiktok": tiktok.configured()}
    platforms = []
    for key, name in PLATFORMS.items():
        fields = groups.get(APP_GROUPS[key], {}).get("fields", [])
        platforms.append({
            "key": key, "name": name, "configured": configured[key],
            "redirect_uri": s.redirect_uri(key), "notes": LIMITATIONS[key],
            "console_url": SETUP[key]["console_url"], "console_label": SETUP[key]["console_label"],
            "steps": SETUP[key]["steps"], "limits": SETUP[key]["limits"],
            # campos do app (os mesmos de Configurações › Chaves); segredos nunca voltam, só "configured"
            "app_fields": fields, "env": [f["key"] for f in fields],
        })
    return {
        "accounts": [account_out(a) for a in db.scalars(select(Account).order_by(Account.platform, Account.id)).all()],
        "platforms": platforms,
        "app_writable": form["writable"],
        "timezones": sorted(tz for tz in available_timezones() if tz.startswith(("America/", "Europe/", "UTC"))),
    }


def _attempt_key(nonce: str) -> str:
    return f"oauth_attempt:{nonce}"


def _finish_attempt(db, nonce: str | None, ok: bool, message: str, names: str = "") -> None:
    """Guarda o resultado da autorização para o painel mostrar na hora (quem recebe o retorno é o navegador)."""
    if not nonce:
        return
    row = db.get(Setting, _attempt_key(nonce))
    if row is None:
        return
    row.value = {**(row.value or {}), "status": "ok" if ok else "error", "message": message.strip()[:600],
                 "names": names, "done_at": utcnow().isoformat()}
    db.commit()


def _prune_attempts(db) -> None:
    limit = utcnow() - ATTEMPT_TTL
    for row in db.scalars(select(Setting).where(Setting.key.like("oauth_attempt:%"))).all():
        try:
            at = datetime.fromisoformat(str((row.value or {}).get("at", "")))
        except ValueError:
            at = None
        if at is not None and at.tzinfo is not None:
            at = at.astimezone(timezone.utc).replace(tzinfo=None)  # utcnow() e ingenuo, como o SQLite guarda
        if at is None or at < limit:
            db.delete(row)


@router.post("/oauth/{platform}/start")
def oauth_start(platform: str, user: CurrentUser, db: DbSession) -> dict:
    """Devolve a URL de autorizacao oficial da plataforma. O segredo do app nunca sai do backend."""
    if platform not in PLATFORMS:
        raise HTTPException(404, "Plataforma desconhecida.")
    module = {"youtube": youtube, "instagram": instagram, "tiktok": tiktok}[platform]
    if not module.configured():
        raise HTTPException(400, f"As credenciais do app de {PLATFORMS[platform]} ainda não foram configuradas.")
    nonce = secrets.token_urlsafe(16)
    state = sign_state({"p": platform, "u": user.id, "n": nonce})
    _prune_attempts(db)
    db.merge(Setting(key=_attempt_key(nonce), value={"platform": platform, "status": "pending",
                                                     "at": utcnow().isoformat()}))
    if platform == "tiktok":
        verifier, challenge = tiktok.new_pkce()
        db.merge(Setting(key=f"oauth_pkce:{nonce}", value={"verifier": verifier, "at": utcnow().isoformat()}))
        url = tiktok.auth_url(state, challenge)
    else:
        url = module.auth_url(state)
    db.commit()
    return {"url": url, "attempt": nonce}


@router.get("/oauth/attempts/{attempt}", dependencies=auth)
def oauth_attempt(attempt: str, db: DbSession) -> dict:
    """Situação de uma autorização aberta no navegador: pending, ok ou error (com a mensagem da plataforma)."""
    row = db.get(Setting, _attempt_key(attempt[:64]))
    if row is None:
        raise HTTPException(404, "Tentativa de conexão não encontrada. Comece de novo.")
    v = row.value or {}
    return {"platform": v.get("platform", ""), "status": v.get("status", "pending"),
            "message": v.get("message", ""), "names": v.get("names", "")}


def _upsert_account(db, platform: str, external_id: str, username: str, label: str, token: dict,
                    scopes: str) -> Account:
    acc = db.scalars(select(Account).where(Account.platform == platform,
                                           Account.external_id == external_id)).first()
    if acc is None:
        # conta nova ja posta sozinha: aprovar o corte agenda nela no proximo horario livre
        acc = Account(platform=platform, external_id=external_id, slots=["12:00", "18:00"],
                      weekdays=[0, 1, 2, 3, 4, 5, 6], auto_publish=True,
                      options={"tiktok_mode": "inbox"} if platform == "tiktok" else {"privacy": "public"})
        db.add(acc)
    acc.username, acc.label = username, acc.label or label
    acc.token_enc, acc.scopes = encrypt_json(token), scopes
    acc.status, acc.status_detail = "connected", ""
    # confere a conta ja reconectada e retoma as publicacoes que pararam por causa dela
    enqueue(db, "accounts.check", {}, dedupe_key="accounts.check", priority=40)
    return acc


_RESULT_PAGE = """<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="robots" content="noindex">
<title>{title} · Clipador</title>
<style>
html, body {{ height: 100%; margin: 0; }}
body {{ display: grid; place-items: center; background: #17181b; color: #eceef1;
  font: 16px/1.5 "Segoe UI", system-ui, sans-serif; }}
main {{ max-width: 30rem; padding: 2rem 1.5rem; text-align: center; }}
.mark {{ width: 3rem; height: 3rem; margin: 0 auto 1.25rem; border-radius: 50%; display: grid;
  place-items: center; font-size: 1.5rem; font-weight: 600; color: #17181b; background: {color}; }}
h1 {{ margin: 0 0 .5rem; font-size: 1.375rem; font-weight: 600; }}
p {{ margin: .5rem 0 0; color: #b6bac2; overflow-wrap: anywhere; }}
.next {{ margin-top: 1.5rem; color: #eceef1; }}
</style>
</head>
<body>
<main>
<div class="mark" aria-hidden="true">{mark}</div>
<h1>{title}</h1>
<p>{message}</p>
<p class="next">{next_step}</p>
</main>
</body>
</html>
"""


def _desktop_result_page(message: str, ok: bool) -> HTMLResponse:
    """Pagina final do OAuth no app desktop: a autorizacao acontece no navegador padrao, fora da janela do app."""
    page = _RESULT_PAGE.format(
        title="Conta conectada" if ok else "Não foi possível conectar a conta",
        mark="✓" if ok else "!",
        color="#5fd39a" if ok else "#f0b45a",
        message=html.escape(message.strip()[:600], quote=True),
        next_step=("Pode fechar esta aba e voltar ao Clipador." if ok
                   else "Feche esta aba, volte ao Clipador e tente conectar de novo."),
    )
    return HTMLResponse(page, status_code=200 if ok else 400, headers={"Cache-Control": "no-store"})


def _oauth_error_text(error: str, description: str) -> str:
    """Mensagem em português para os erros padrão do OAuth (a descrição da plataforma vai junto quando existe)."""
    known = {
        "access_denied": "Você cancelou ou recusou a autorização.",
        "redirect_uri_mismatch": "O endereço de retorno registrado no app da plataforma não confere com o do Clipador.",
        "invalid_client": "A plataforma não reconheceu o app. Confira o ID e a chave secreta.",
        "invalid_scope": "O app não tem as permissões pedidas pelo Clipador.",
        "unauthorized_client": "O app não está autorizado a usar este tipo de login.",
    }
    base = known.get(error.strip().lower(), "")
    detail = description.strip()
    if base and detail and detail.lower() not in base.lower():
        return f"{base} ({detail})"
    return base or detail or "Autorização cancelada."


@router.get("/oauth/{platform}/callback")
def oauth_callback(platform: str, db: DbSession, code: str = "", state: str = "", error: str = "",
                   error_description: str = "") -> Response:
    """Retorno do OAuth. Validado pelo estado assinado (o navegador chega aqui vindo da plataforma).

    No modo web volta para /contas; no app desktop (CLIPADOR_DESKTOP=1) mostra uma pagina simples, porque
    quem chega aqui e o navegador padrao e nao a janela do app.
    """
    nonce: str | None = None
    state_error = ""
    try:
        data: dict | None = verify_state(state)
        nonce = str(data.get("n") or "") or None
    except ValueError as exc:
        data, state_error = None, str(exc)

    def back(msg: str, ok: bool = False) -> Response:
        from urllib.parse import quote

        if not ok:
            db.rollback()
            _finish_attempt(db, nonce, False, msg)
        if get_settings().desktop:
            return _desktop_result_page(msg, ok)
        return RedirectResponse(f"/contas?{'conectado' if ok else 'erro'}={quote(msg)}", status_code=302)

    if error:
        return back(_oauth_error_text(error, error_description))
    if data is None:
        return back(state_error)
    if data.get("p") != platform or not code:
        return back("Resposta de autorização inválida.")
    try:
        with httpx.Client(timeout=40) as http:
            if platform == "youtube":
                token = youtube.exchange_code(code, http)
                ch = youtube.fetch_channel(token, http)
                _upsert_account(db, "youtube", ch["id"], ch["handle"] or ch["title"], ch["title"], token,
                                token.get("scope", ""))
                names = ch["title"]
            elif platform == "instagram":
                token = instagram.exchange_code(code.replace("#_", ""), http)
                names = _connect_instagram(db, token, http)
            else:
                row = db.get(Setting, f"oauth_pkce:{data.get('n')}")
                if row is None:
                    return back("A autorização expirou. Tente conectar de novo.")
                token = tiktok.exchange_code(code, row.value["verifier"], http)
                db.delete(row)
                user = tiktok.fetch_user(token, http)
                _upsert_account(db, "tiktok", user["id"], user["name"], user["name"], token, token.get("scope", ""))
                names = user["name"]
        db.commit()
    except PublishError as exc:
        db.rollback()
        return back(str(exc))
    except httpx.HTTPError as exc:
        db.rollback()
        return back(f"Falha de conexão com a plataforma: {exc}")
    _finish_attempt(db, nonce, True, f"Conta conectada: {names}", names)
    if get_settings().desktop:
        return _desktop_result_page(names, ok=True)  # o titulo da pagina ja diz "Conta conectada"
    return back(f"Conta conectada: {names}", ok=True)


def _connect_instagram(db, token: dict, http: httpx.Client) -> str:
    found = instagram.list_accounts(token["user_token"], http)
    if not found:
        raise PublishError(instagram.diagnose_no_account(token["user_token"], http))
    fb_user_id = instagram.fetch_user_id(token["user_token"], http)  # usado ao desconectar (veja _shares_meta_login)
    for item in found:
        tok = {**token, "page_token": item["page_token"], "page_id": item["page_id"], "fb_user_id": fb_user_id}
        _upsert_account(db, "instagram", item["ig_id"], item["username"], f"@{item['username']}", tok,
                        ",".join(instagram.SCOPES))
    return ", ".join("@" + i["username"] for i in found)


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=1000)


@router.post("/accounts/instagram/token", dependencies=auth)
def instagram_manual_token(body: TokenIn, db: DbSession) -> dict:
    """Alternativa ao OAuth: token de acesso de usuario gerado por voce no painel da Meta."""
    try:
        with httpx.Client(timeout=40) as http:
            token = instagram.extend_token(body.token.strip(), http)
            names = _connect_instagram(db, token, http)
        db.commit()
    except PublishError as exc:
        db.rollback()
        if exc.auth:
            # erro de autorizacao aqui e do token que acabou de ser colado, nao de uma conta ja conectada
            raise HTTPException(400, "A Meta recusou o token colado: ele é inválido, expirou ou não tem as "
                                     "permissões de publicação no Instagram. Gere um novo token no painel da Meta "
                                     "e cole de novo.") from exc
        raise HTTPException(400, str(exc)) from exc
    return {"connected": names}


class AccountPatch(BaseModel):
    label: str | None = None
    project_id: int | None = None
    clear_project: bool = False
    timezone: str | None = None
    daily_limit: int | None = Field(default=None, ge=1, le=50)
    min_interval_minutes: int | None = Field(default=None, ge=0, le=1440)
    slots: list[str] | None = None
    weekdays: list[int] | None = None
    auto_publish: bool | None = None
    paused: bool | None = None
    options: dict[str, Any] | None = None


@router.patch("/accounts/{account_id}", dependencies=auth)
def patch_account(account_id: int, body: AccountPatch, db: DbSession) -> dict:
    a = _acc(db, account_id)
    if body.label is not None:
        a.label = body.label.strip()[:160]
    if body.clear_project:
        a.project_id = None
    elif body.project_id is not None:
        if db.get(Project, body.project_id) is None:
            raise HTTPException(400, "Projeto inexistente.")
        a.project_id = body.project_id
    if body.timezone is not None:
        try:
            ZoneInfo(body.timezone)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, "Fuso horário inválido.") from exc
        a.timezone = body.timezone
    if body.daily_limit is not None:
        a.daily_limit = body.daily_limit
    if body.min_interval_minutes is not None:
        a.min_interval_minutes = body.min_interval_minutes
    if body.slots is not None:
        clean = []
        for s in body.slots:
            try:
                hh, mm = (int(x) for x in s.split(":")[:2])
                if 0 <= hh < 24 and 0 <= mm < 60:
                    clean.append(f"{hh:02d}:{mm:02d}")
            except ValueError:
                continue
        a.slots = sorted(set(clean))
    if body.weekdays is not None:
        a.weekdays = sorted({d for d in body.weekdays if 0 <= d <= 6})
    if body.auto_publish is not None:
        a.auto_publish = body.auto_publish
    if body.paused is not None:
        a.paused = body.paused
    if body.options is not None:
        a.options = _clean_options(body.options)
    db.commit()
    return account_out(a)


def _shares_meta_login(db, account: Account, token: dict) -> bool:
    """Ha outra conta do Instagram conectada pelo mesmo login do Facebook?

    Todas as contas vindas de um login usam a autorizacao do mesmo usuario do Facebook, e a revogacao na Meta
    vale para o usuario inteiro. Sem o ID do usuario gravado (contas conectadas antes dele existir, ou falha ao
    le-lo) nao da para saber: na duvida a resposta e sim, para nunca derrubar uma conta que continua conectada.
    """
    mine = str(token.get("fb_user_id") or "")
    others = db.scalars(select(Account).where(Account.platform == "instagram", Account.id != account.id)).all()
    for other in others:
        try:
            theirs = str(decrypt_json(other.token_enc).get("fb_user_id") or "")
        except ValueError:
            return True
        if not mine or not theirs or mine == theirs:
            return True
    return False


@router.delete("/accounts/{account_id}", dependencies=auth)
def disconnect_account(account_id: int, db: DbSession) -> dict:
    """Desconecta: revoga o acesso na plataforma (quando possivel) e apaga os tokens guardados."""
    a = _acc(db, account_id)
    try:
        token = decrypt_json(a.token_enc)
        # Instagram: enquanto outra conta do mesmo login continuar conectada, so os dados locais sao apagados
        if not (a.platform == "instagram" and _shares_meta_login(db, a, token)):
            with httpx.Client(timeout=20) as http:
                {"youtube": youtube, "instagram": instagram, "tiktok": tiktok}[a.platform].revoke(token, http)
    except Exception:  # noqa: BLE001  (a desconexao local acontece mesmo se a revogacao remota falhar)
        pass
    for p in db.scalars(select(Publication).where(Publication.account_id == a.id,
                                                  Publication.status.in_(("scheduled", "queued",
                                                                          "pending_approval")))).all():
        p.status, p.last_error = "cancelled", "Conta desconectada."
        p.dedupe_key = f"{p.dedupe_key}:cancelled:{p.id}"
    db.delete(a)
    db.commit()
    return {"ok": True}


@router.get("/accounts/{account_id}/tiktok-info", dependencies=auth)
def tiktok_info(account_id: int, db: DbSession) -> dict:
    """Opcoes de privacidade que o TikTok permite para esta conta (exigido antes do Direct Post)."""
    a = _acc(db, account_id)
    if a.platform != "tiktok":
        raise HTTPException(400, "Esta conta não é do TikTok.")
    try:
        with httpx.Client(timeout=30) as http:
            token = tiktok.ensure_token(decrypt_json(a.token_enc), http)
            a.token_enc = encrypt_json(token)
            db.commit()
            return tiktok.creator_info(token, http)
    except PublishError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/accounts/{account_id}/next-slot", dependencies=auth)
def account_next_slot(account_id: int, db: DbSession) -> dict:
    a = _acc(db, account_id)
    try:
        when = next_slot(db, a)
    except ScheduleError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"scheduled_at": when.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z"),
            "timezone": a.timezone}


# ============================================================================ publicacoes
def _parse_when(value: str | None, tz: str) -> datetime | None:
    """Aceita ISO com fuso (…Z ou ±hh:mm) ou horario local sem fuso (interpretado no fuso informado)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(400, "Data e hora inválidas.") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


# opcoes de envio que as plataformas leem (publish/youtube.py, tiktok.py, scheduler.py); o resto e descartado
PUB_OPTIONS = {"privacy", "made_for_kids", "set_thumbnail", "synthetic_media", "tiktok_mode", "privacy_level",
               "disable_comment", "disable_duet", "disable_stitch", "brand_content", "brand_organic", "is_aigc",
               "language", "category_id"}
MAX_AHEAD = timedelta(days=366)


def _clean_options(options: dict) -> dict:
    out = {}
    for key, value in options.items():
        if key not in PUB_OPTIONS or value is None:
            continue
        if isinstance(value, str):
            out[key] = value.strip()[:60]
        elif isinstance(value, (bool, int)) or (isinstance(value, float) and value == value):
            out[key] = value
        else:
            raise HTTPException(400, f"Opção de publicação inválida: {key}.")
    return out


def _check_when(when: datetime) -> None:
    if when < utcnow() - timedelta(minutes=2):
        raise HTTPException(400, "O horário escolhido já passou.")
    if when > utcnow() + MAX_AHEAD:
        raise HTTPException(400, "Escolha uma data dentro dos próximos 12 meses.")


def _get_pub(db, pub_id: int) -> Publication:
    p = db.get(Publication, pub_id)
    if p is None:
        raise HTTPException(404, "Publicação não encontrada.")
    return p


def _latest_metrics(db, pub_id: int) -> dict | None:
    snap = db.scalars(select(MetricSnapshot).where(MetricSnapshot.publication_id == pub_id)
                      .order_by(MetricSnapshot.collected_at.desc()).limit(1)).first()
    if snap is None:
        return None
    return {"views": snap.views, "likes": snap.likes, "comments": snap.comments, "shares": snap.shares,
            "extra": snap.extra or {},
            "collected_at": snap.collected_at.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")}


def _pub(db, p: Publication) -> dict:
    return publication_out(p, db.get(Clip, p.clip_id), db.get(Account, p.account_id) if p.account_id else None,
                           _latest_metrics(db, p.id))


@router.get("/publications", dependencies=auth)
def list_publications(db: DbSession, status: str = "", clip_id: int | None = None, start: str = "",
                      end: str = "", limit: int = 300) -> list[dict]:
    q = select(Publication).order_by(Publication.scheduled_at.desc().nullslast(), Publication.id.desc())
    if status:
        q = q.where(Publication.status.in_(status.split(",")))
    if clip_id:
        q = q.where(Publication.clip_id == clip_id)
    if start:
        q = q.where(Publication.scheduled_at >= _parse_when(start, "UTC"))
    if end:
        q = q.where(Publication.scheduled_at <= _parse_when(end, "UTC"))
    return [_pub(db, p) for p in db.scalars(q.limit(max(1, min(1000, limit)))).all()]


class PublicationIn(BaseModel):
    clip_id: int
    platform: str
    account_id: int | None = None
    mode: str = Field(default="api", pattern="^(api|manual)$")
    scheduled_at: str | None = None  # None = proximo horario livre da conta
    publish_now: bool = False
    title: str | None = None
    description: str | None = None
    hashtags: list[str] | None = None
    options: dict[str, Any] | None = None


@router.post("/publications", dependencies=auth)
def create_pub(body: PublicationIn, db: DbSession) -> dict:
    clip = db.get(Clip, body.clip_id)
    if clip is None:
        raise HTTPException(404, "Corte não encontrado.")
    account = _acc(db, body.account_id) if body.account_id else None
    tz = account.timezone if account else "America/Sao_Paulo"
    when = utcnow() + timedelta(seconds=5) if body.publish_now else _parse_when(body.scheduled_at, tz)
    if when and not body.publish_now:
        _check_when(when)
    options = _clean_options(body.options) if body.options is not None else None
    project = db.get(Project, clip.project_id)
    approved = clip.approval == "approved" or (project is not None and project.mode == "auto")
    if body.mode == "api" and body.publish_now and not approved:
        raise HTTPException(409, "Aprove o corte antes de publicar.")
    try:
        if body.publish_now and account is not None and body.mode == "api":
            # publicar agora ignora os slots, mas respeita limite diario e duplicidade
            reason = slot_allowed(db, account, when)
            if reason and "Limite" in reason:
                raise ScheduleError(reason)
            account_backup = account.min_interval_minutes
            account.min_interval_minutes = 0
            try:
                pub = create_publication(db, clip, platform=body.platform, account=account, when=when,
                                         mode=body.mode, title=body.title, description=body.description,
                                         hashtags=body.hashtags, options=options, approved=approved)
            finally:
                account.min_interval_minutes = account_backup
        else:
            pub = create_publication(db, clip, platform=body.platform, account=account, when=when, mode=body.mode,
                                     title=body.title, description=body.description, hashtags=body.hashtags,
                                     options=options, approved=approved)
    except ScheduleError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return _pub(db, pub)


class PublicationPatch(BaseModel):
    scheduled_at: str | None = None
    title: str | None = None
    description: str | None = None
    hashtags: list[str] | None = None
    options: dict[str, Any] | None = None


@router.patch("/publications/{pub_id}", dependencies=auth)
def patch_pub(pub_id: int, body: PublicationPatch, db: DbSession) -> dict:
    p = db.get(Publication, pub_id)
    if p is None:
        raise HTTPException(404, "Publicação não encontrada.")
    if p.status not in ("scheduled", "pending_approval", "failed", "needs_action", "ready_manual"):
        raise HTTPException(409, "Esta publicação não pode mais ser alterada.")
    account = db.get(Account, p.account_id) if p.account_id else None
    if body.scheduled_at is not None:
        when = _parse_when(body.scheduled_at, account.timezone if account else "America/Sao_Paulo")
        if when is None:  # texto vazio: nao existe "tirar a data" de uma publicacao
            raise HTTPException(400, "Escolha a data e a hora.")
        _check_when(when)
        if account is not None:
            reason = slot_allowed(db, account, when, ignore_id=p.id)
            if reason:
                raise HTTPException(409, reason)
        p.scheduled_at = when
    if body.title is not None:
        p.title = body.title[:300]
    if body.description is not None:
        p.description = body.description[:5000]
    if body.hashtags is not None:
        from ..ai.metadata import clean_hashtags

        p.hashtags = clean_hashtags(body.hashtags, p.platform, 30)  # o teto da plataforma vale dentro da funcao
    if body.options is not None:
        p.options = _clean_options(body.options)
    if p.mode == "manual":
        clip = db.get(Clip, p.clip_id)
        if clip is not None and clip.output_path and Path(clip.output_path).exists():
            try:
                build_manual_package(p, clip)
            except ScheduleError as exc:
                db.rollback()
                raise HTTPException(409, str(exc)) from exc
    db.commit()
    return _pub(db, p)


@router.post("/publications/{pub_id}/approve", dependencies=auth)
def approve_pub(pub_id: int, db: DbSession) -> dict:
    p = _get_pub(db, pub_id)
    if p.status != "pending_approval":
        raise HTTPException(409, "Esta publicação não está aguardando aprovação.")
    clip = db.get(Clip, p.clip_id)
    # mesma regra de "Aprovar" no corte: alteracoes salvas e ainda nao renderizadas nao vao ao ar
    if clip is not None and (clip.status != "rendered" or not clip.render_hash):
        raise HTTPException(409, "Renderize o corte (com as últimas alterações) antes de aprovar.")
    if clip is not None and clip.approval != "approved":
        clip.approval = "approved"
    p.status = "scheduled"
    db.commit()
    return _pub(db, p)


@router.post("/publications/{pub_id}/cancel", dependencies=auth)
def cancel_pub(pub_id: int, db: DbSession) -> dict:
    p = _get_pub(db, pub_id)
    if p.status == "cancelled":
        raise HTTPException(409, "Esta publicação já está cancelada.")
    if p.status in ("published", "sent_to_inbox"):
        raise HTTPException(409, "Já publicado: para remover, apague o post na própria plataforma.")
    if p.status == "publishing":
        raise HTTPException(409, "O envio está em andamento; aguarde terminar.")
    p.status = "cancelled"
    p.dedupe_key = f"{p.dedupe_key}:cancelled:{p.id}"  # libera um novo agendamento do mesmo corte
    db.commit()
    # a tarefa de envio ja na fila (publicacao "queued") sai da fila junto, para nao aparecer como ativa
    for job in db.scalars(select(Job).where(Job.type == "publication.publish", Job.dedupe_key == f"publish:{p.id}",
                                            Job.status.in_(ACTIVE))).all():
        request_cancel(db, job)
    return _pub(db, p)


@router.post("/publications/{pub_id}/retry", dependencies=auth)
def retry_pub(pub_id: int, db: DbSession) -> dict:
    p = _get_pub(db, pub_id)
    if p.status not in ("failed", "needs_action"):
        raise HTTPException(409, "Só publicações com falha podem ser repetidas.")
    account = db.get(Account, p.account_id) if p.account_id else None
    if account is None or account.status != "connected":
        raise HTTPException(409, "Reconecte a conta antes de tentar de novo.")
    p.status, p.last_error, p.scheduled_at = "queued", "", utcnow()
    db.commit()
    enqueue(db, "publication.publish", {"publication_id": p.id}, dedupe_key=f"publish:{p.id}", priority=50,
            clip_id=p.clip_id)
    return _pub(db, p)


class MarkPostedIn(BaseModel):
    url: str = ""


@router.post("/publications/{pub_id}/mark-posted", dependencies=auth)
def mark_posted(pub_id: int, body: MarkPostedIn, db: DbSession) -> dict:
    """Publicacao manual: VOCE informa que postou (o sistema nao simula publicacao)."""
    p = _get_pub(db, pub_id)
    if p.status not in ("ready_manual", "sent_to_inbox", "needs_action", "failed"):
        raise HTTPException(409, "Esta publicação não pode ser marcada manualmente.")
    url = body.url.strip()[:500]
    if url and not url.lower().startswith(("https://", "http://")):
        raise HTTPException(400, "Informe o link do post (começando com https://) ou deixe em branco.")
    p.status = "published"
    p.published_at = utcnow()
    p.external_url = url
    p.remote_state = {**(p.remote_state or {}), "detail": "Marcado como publicado manualmente por você."}
    p.last_error = ""
    db.commit()
    return _pub(db, p)


@router.post("/publications/{pub_id}/to-manual", dependencies=auth)
def to_manual(pub_id: int, db: DbSession) -> dict:
    """Converte uma publicacao com falha em pacote para publicacao manual."""
    p = _get_pub(db, pub_id)
    if p.status not in ("failed", "needs_action", "scheduled", "pending_approval"):
        raise HTTPException(409, "Esta publicação não pode ser convertida.")
    clip = db.get(Clip, p.clip_id)
    if clip is None or not clip.output_path or not Path(clip.output_path).exists():
        raise HTTPException(409, "O arquivo do corte não existe mais.")
    p.mode, p.status = "manual", "ready_manual"
    try:
        build_manual_package(p, clip)
    except ScheduleError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return _pub(db, p)


@router.get("/publications/{pub_id}/export", dependencies=auth)
def export_pub(pub_id: int, db: DbSession) -> StreamingResponse:
    p = _get_pub(db, pub_id)
    # so a pasta do pacote, dentro de data/exports: export_dir vazio virava Path("") = a pasta de trabalho do motor
    folder = manual_package_dir(p)
    if folder is None:
        raise HTTPException(404, "Pacote de exportação não encontrado.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        for f in sorted(folder.iterdir()):
            if f.is_file():
                z.write(f, f.name)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="clipador_{p.platform}_{p.id}.zip"'})
