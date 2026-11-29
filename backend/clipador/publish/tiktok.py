"""TikTok pela Content Posting API oficial (OAuth v2 com PKCE + envio em blocos).

Fatos confirmados na documentacao oficial em 12/11/2026 (leia docs/integracoes.md):
- app NAO auditado: ate 5 usuarios/24 h, a conta precisa estar PRIVADA e o post sai como SELF_ONLY;
- a auditoria exige app para publico amplo; "ferramenta para postar nas proprias contas" nao e aceita.
  Ou seja: para uso pessoal, a publicacao publica 100% automatica normalmente NAO esta disponivel;
- alternativas implementadas: (a) "inbox": o video vai para a caixa de entrada do TikTok e voce conclui
  no app; (b) "direct": Direct Post (privado enquanto o app nao for auditado); (c) exportacao manual;
- nao ha agendamento nativo; cerca de 15 posts/dia por conta; 5 envios pendentes na caixa de entrada.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from urllib.parse import urlencode

import httpx

from ..config import get_settings
from .base import (HASHTAG_MAX, PublishError, PublishRequest, PublishResult, Progress, StateSaver,
                   compose_caption)

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
SCOPES = ["user.info.basic", "video.publish", "video.upload", "video.list"]
MIN_CHUNK, MAX_CHUNK = 5 * 1024 * 1024, 64 * 1024 * 1024

FAIL_REASONS = {
    "file_format_check_failed": "O TikTok não aceitou o formato do arquivo.",
    "duration_check_failed": "A duração do vídeo não é permitida para esta conta.",
    "frame_rate_check_failed": "A taxa de quadros não é aceita pelo TikTok.",
    "picture_size_check_failed": "A resolução do vídeo não é aceita pelo TikTok.",
    "internal": "Erro interno do TikTok.",
    "publish_cancelled": "A publicação foi cancelada no TikTok.",
    "auth_removed": "A autorização do app foi removida no TikTok. Reconecte a conta.",
    "spam_risk_too_many_posts": "O TikTok bloqueou por excesso de posts hoje.",
    "spam_risk_user_banned_from_posting": "A conta está impedida de postar no TikTok.",
    "spam_risk_text": "O TikTok bloqueou a legenda por risco de spam.",
    "spam_risk": "O TikTok bloqueou a publicação por risco de spam.",
}


def configured() -> bool:
    s = get_settings()
    return bool(s.tiktok_client_key and s.tiktok_client_secret)


def new_pkce() -> tuple[str, str]:
    """(verifier, challenge). O TikTok para desktop usa o SHA-256 em HEXADECIMAL (nao base64url)."""
    verifier = secrets.token_urlsafe(64)[:96]
    return verifier, hashlib.sha256(verifier.encode()).hexdigest()


def auth_url(state: str, challenge: str) -> str:
    s = get_settings()
    return AUTH_URL + "?" + urlencode({
        "client_key": s.tiktok_client_key, "scope": ",".join(SCOPES), "response_type": "code",
        "redirect_uri": s.redirect_uri("tiktok"), "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256"})


def _token(data: dict, http: httpx.Client) -> dict:
    s = get_settings()
    r = http.post(f"{API}/oauth/token/", data={**data, "client_key": s.tiktok_client_key,
                                                "client_secret": s.tiktok_client_secret},
                  headers={"Content-Type": "application/x-www-form-urlencoded"})
    if r.status_code >= 500 or r.status_code == 429:
        # falha passageira do servidor de tokens: a autorizacao continua valida, entao a conta nao e marcada
        # como expirada (so vale tentar de novo)
        raise PublishError(f"Erro temporário do TikTok ao obter o token de acesso ({r.status_code}).",
                           retryable=True)
    body = _json(r)
    if r.status_code >= 400 or body.get("error"):
        raise PublishError("O TikTok recusou a autorização "
                           f"({body.get('error_description') or body.get('error') or r.status_code}). "
                           "Reconecte a conta.", needs_action=True, auth=True)
    now = time.time()
    return {"access_token": body["access_token"], "refresh_token": body.get("refresh_token", ""),
            "open_id": body.get("open_id", ""), "scope": body.get("scope", ""),
            "expires_at": now + int(body.get("expires_in", 7200)) - 60,
            "refresh_expires_at": now + int(body.get("refresh_expires_in", 180 * 86400))}


def exchange_code(code: str, verifier: str, http: httpx.Client) -> dict:
    return _token({"code": code, "grant_type": "authorization_code",
                   "redirect_uri": get_settings().redirect_uri("tiktok"), "code_verifier": verifier}, http)


def ensure_token(token: dict, http: httpx.Client) -> dict:
    if token.get("access_token") and token.get("expires_at", 0) > time.time() + 30:
        return token
    if not token.get("refresh_token") or token.get("refresh_expires_at", 0) < time.time():
        raise PublishError("A autorização do TikTok expirou. Reconecte a conta.", needs_action=True, auth=True)
    fresh = _token({"grant_type": "refresh_token", "refresh_token": token["refresh_token"]}, http)
    # o refresh token e rotativo: guarda sempre o mais novo
    return {**token, **fresh, "refresh_token": fresh.get("refresh_token") or token["refresh_token"]}


def revoke(token: dict, http: httpx.Client) -> None:
    s = get_settings()
    if token.get("access_token"):
        try:
            http.post(f"{API}/oauth/revoke/", data={"client_key": s.tiktok_client_key,
                                                    "client_secret": s.tiktok_client_secret,
                                                    "token": token["access_token"]})
        except httpx.HTTPError:
            pass


def _json(r: httpx.Response) -> dict:
    try:
        return r.json()
    except ValueError:
        return {}


def _call(http: httpx.Client, token: dict, path: str, body: dict | None = None, params: dict | None = None,
          method: str = "POST") -> dict:
    headers = {"Authorization": f"Bearer {token['access_token']}", "Content-Type": "application/json; charset=UTF-8"}
    try:
        r = http.request(method, f"{API}/{path.lstrip('/')}", json=body if method == "POST" else None,
                         params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise PublishError(f"Falha de conexão com o TikTok: {exc}", retryable=True) from exc
    data = _json(r)
    err = data.get("error") or {}
    code = err.get("code", "ok") if isinstance(err, dict) else str(err)
    if r.status_code < 400 and code in ("ok", "", None):
        return data.get("data", {}) or {}
    msg = err.get("message", "") if isinstance(err, dict) else ""
    if r.status_code == 401 or code in ("access_token_invalid", "scope_not_authorized"):
        return _raise(PublishError("O acesso ao TikTok não é mais válido ou falta permissão. Reconecte a conta.",
                                   needs_action=True, auth=True))
    if code == "unaudited_client_can_only_post_to_private_accounts":
        return _raise(PublishError(
            "O app do TikTok não é auditado: só é possível postar em contas PRIVADAS (e o post sai privado). "
            "Use o modo “caixa de entrada” ou a exportação manual.", needs_action=True))
    if code in ("rate_limit_exceeded", "spam_risk_too_many_pending_share") or r.status_code == 429:
        return _raise(PublishError("Limite do TikTok atingido; nova tentativa mais tarde.", retryable=True,
                                   retry_after=3600))
    if code in ("spam_risk_too_many_posts", "spam_risk_user_banned_from_posting"):
        return _raise(PublishError(FAIL_REASONS.get(code, "Bloqueio do TikTok."), retryable=True,
                                   retry_after=12 * 3600))
    if code == "privacy_level_option_mismatch":
        return _raise(PublishError("A privacidade escolhida não está disponível para esta conta do TikTok. "
                                   "Abra as configurações da conta no Clipador e escolha outra.", needs_action=True))
    if r.status_code >= 500:
        return _raise(PublishError("Erro temporário do TikTok.", retryable=True))
    return _raise(PublishError(f"Erro do TikTok ({code}): {msg}"[:400]))


def _raise(exc: PublishError):
    raise exc


def fetch_user(token: dict, http: httpx.Client) -> dict:
    data = _call(http, token, "user/info/", params={"fields": "open_id,display_name,avatar_url"}, method="GET")
    user = data.get("user", {})
    return {"id": user.get("open_id") or token.get("open_id", ""), "name": user.get("display_name", "")}


def check(token: dict, http: httpx.Client) -> list[str]:
    """Confere se o token ainda vale (chamada leve, sem publicar). Levanta PublishError."""
    fetch_user(token, http)
    return []


def creator_info(token: dict, http: httpx.Client) -> dict:
    return _call(http, token, "post/publish/creator_info/query/", body={})


def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) seguindo as regras do guia de transferencia de midia."""
    if size <= MAX_CHUNK:
        return size, 1
    chunk = 10 * 1024 * 1024
    return chunk, size // chunk  # o ultimo bloco absorve o resto


def publish(token: dict, req: PublishRequest, state: dict, save_state: StateSaver, progress: Progress,
            http: httpx.Client) -> PublishResult:
    mode = req.options.get("tiktok_mode", "inbox")
    caption = compose_caption(req.description or req.title, req.hashtags, 2200, max_tags=HASHTAG_MAX["tiktok"])
    publish_id = state.get("publish_id", "")
    size = req.video_path.stat().st_size

    if not publish_id:
        chunk, count = chunk_plan(size)
        source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}
        if mode == "direct":
            info = creator_info(token, http)
            options = info.get("privacy_level_options") or []
            privacy = req.options.get("privacy_level", "")
            if not privacy:
                raise PublishError("Escolha o nível de privacidade do TikTok nas configurações da conta "
                                   "(a plataforma não permite um valor padrão).", needs_action=True)
            if options and privacy not in options:
                raise PublishError(f"Privacidade “{privacy}” indisponível para esta conta. Opções: "
                                   f"{', '.join(options)}.", needs_action=True)
            max_dur = info.get("max_video_post_duration_sec")
            if max_dur and req.duration > float(max_dur):
                raise PublishError(f"O vídeo ({req.duration:.0f} s) passa do limite desta conta ({max_dur} s).",
                                   needs_action=True)
            post_info = {
                "title": caption,
                "privacy_level": privacy,
                "disable_comment": bool(req.options.get("disable_comment", False) or info.get("comment_disabled")),
                "disable_duet": bool(req.options.get("disable_duet", False) or info.get("duet_disabled")),
                "disable_stitch": bool(req.options.get("disable_stitch", False) or info.get("stitch_disabled")),
                "video_cover_timestamp_ms": int(max(0.0, req.cover_offset_s) * 1000),
                "brand_content_toggle": bool(req.options.get("brand_content", False)),
                "brand_organic_toggle": bool(req.options.get("brand_organic", False)),
                "is_aigc": bool(req.options.get("is_aigc", False)),
            }
            init = _call(http, token, "post/publish/video/init/", {"post_info": post_info, "source_info": source})
        else:
            init = _call(http, token, "post/publish/inbox/video/init/", {"source_info": source})
        publish_id, upload_url = init.get("publish_id", ""), init.get("upload_url", "")
        if not publish_id or not upload_url:
            raise PublishError("O TikTok não devolveu o endereço de envio.", retryable=True)
        save_state({**state, "publish_id": publish_id, "mode": mode})

        with req.video_path.open("rb") as f:
            for i in range(count):
                start = i * chunk
                end = size - 1 if i == count - 1 else start + chunk - 1
                f.seek(start)
                data = f.read(end - start + 1)
                try:
                    r = http.put(upload_url, content=data, timeout=httpx.Timeout(60, read=600, write=600),
                                 headers={"Content-Type": "video/mp4", "Content-Length": str(len(data)),
                                          "Content-Range": f"bytes {start}-{end}/{size}"})
                except httpx.HTTPError as exc:
                    save_state({k: v for k, v in state.items() if k != "publish_id"})
                    raise PublishError(f"Conexão interrompida durante o envio: {exc}", retryable=True) from exc
                if r.status_code not in (200, 201, 206):
                    save_state({k: v for k, v in state.items() if k != "publish_id"})
                    raise PublishError(f"O TikTok recusou o bloco {i + 1}/{count} ({r.status_code}).",
                                       retryable=r.status_code in (403, 416, 500, 502, 503))
                progress((i + 1) / count * 0.8, "Enviando para o TikTok")

    deadline = time.time() + 8 * 60
    while True:
        st = _call(http, token, "post/publish/status/fetch/", {"publish_id": publish_id})
        status = st.get("status", "")
        if status == "PUBLISH_COMPLETE":
            ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
            post_id = str(ids[0]) if ids else ""
            detail = "" if post_id else ("Publicado como privado (visível só para você): o TikTok não devolve "
                                         "link para posts privados.")
            return PublishResult(status="published", external_id=post_id or publish_id, detail=detail,
                                 state={"publish_id": publish_id, "post_id": post_id})
        if status == "SEND_TO_USER_INBOX":
            # a caixa de entrada nao recebe legenda pela API: ela vai no aviso, pronta para colar
            return PublishResult(status="sent_to_inbox", external_id=publish_id,
                                 detail="Vídeo enviado para a caixa de entrada do TikTok. Abra o app, toque na "
                                        "notificação, cole a legenda e conclua a publicação.",
                                 state={"publish_id": publish_id, "caption": caption})
        if status == "FAILED":
            reason = st.get("fail_reason", "")
            save_state({k: v for k, v in state.items() if k != "publish_id"})
            raise PublishError(FAIL_REASONS.get(reason, f"O TikTok recusou o vídeo ({reason or 'sem motivo'})."),
                               retryable=reason in ("internal",), needs_action=reason == "auth_removed",
                               auth=reason == "auth_removed")
        if time.time() > deadline:
            raise PublishError("O TikTok ainda está processando; a verificação será retomada.", retryable=True,
                               retry_after=240)
        progress(0.9, "Aguardando o processamento do TikTok")
        time.sleep(8)


def _norm(text: str) -> str:
    """Texto comparavel: minusculas, so letras/numeros, espacos simples (emojis e pontuacao saem)."""
    return " ".join("".join(ch if ch.isalnum() else " " for ch in (text or "").casefold()).split())


def list_videos(token: dict, http: httpx.Client, since_ts: int, max_pages: int = 5) -> list[dict]:
    """Videos da propria conta (mais novos primeiro), ate chegar em `since_ts` (epoch)."""
    out: list[dict] = []
    cursor = None
    for _ in range(max_pages):
        body: dict = {"max_count": 20}
        if cursor:
            body["cursor"] = cursor
        data = _call(http, token, "video/list/", body, params={
            "fields": "id,title,create_time,share_url,view_count,like_count,comment_count,share_count"})
        videos = data.get("videos", []) or []
        out.extend(videos)
        if not data.get("has_more") or not videos or min(int(v.get("create_time") or 0) for v in videos) < since_ts:
            break
        cursor = data.get("cursor")
    return out


def match_inbox_posts(pending: list[dict], videos: list[dict]) -> dict[int, dict]:
    """Liga cada envio pela caixa de entrada ao post que a pessoa concluiu no app.

    O TikTok nao informa qual post saiu de um envio para a caixa de entrada; o elo e a legenda (que comeca
    com o titulo do corte) e o horario (o post e posterior ao envio). `pending`: [{id, title, sent_ts}].
    Cada video e usado uma vez so; em empate de titulo, o envio mais antigo fica com o post mais antigo.
    """
    used: set[str] = set()
    out: dict[int, dict] = {}
    by_age = sorted(videos, key=lambda v: int(v.get("create_time") or 0))
    for p in sorted(pending, key=lambda x: x["sent_ts"]):
        key = _norm(p["title"])[:60]
        if len(key) < 8:
            continue  # titulo curto demais para casar com seguranca
        for v in by_age:
            vid = str(v.get("id") or "")
            if not vid.isdigit() or vid in used or int(v.get("create_time") or 0) < p["sent_ts"] - 600:
                continue
            if _norm(v.get("title", "")).startswith(key):
                used.add(vid)
                out[p["id"]] = v
                break
    return out


def clean_share_url(url: str) -> str:
    return (url or "").split("?", 1)[0]


def fetch_metrics(token: dict, post_ids: list[str], http: httpx.Client) -> dict[str, dict]:
    out: dict[str, dict] = {}
    ids = [p for p in post_ids if p.isdigit()]
    for i in range(0, len(ids), 20):
        data = _call(http, token, "video/query/", {"filters": {"video_ids": ids[i:i + 20]}},
                     params={"fields": "id,view_count,like_count,comment_count,share_count,share_url"})
        for v in data.get("videos", []) or []:
            out[str(v.get("id"))] = {"views": v.get("view_count"), "likes": v.get("like_count"),
                                     "comments": v.get("comment_count"), "shares": v.get("share_count"),
                                     "extra": {"share_url": v.get("share_url", "")}}
    return out
