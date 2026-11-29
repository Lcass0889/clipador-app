"""YouTube Shorts pela YouTube Data API v3 (OAuth 2.0 + upload retomavel).

Fatos confirmados na documentacao oficial em 12/11/2026:
- nao existe "flag" de Short: video vertical/quadrado de ate 3 min e classificado como Short;
- videos.insert usa o balde de cota "Video Uploads" (padrao: 100 envios/dia por projeto);
- desde 02/11/2026 uploads de projetos nao auditados nao ficam mais presos como privados;
- status.publishAt exige privacyStatus=private (aqui o agendamento e feito pelo proprio Clipador);
- com a tela de consentimento em "Testing", o refresh token expira em 7 dias.
O corte longo horizontal (PublishRequest.fmt == "horizontal") sobe pelo mesmo caminho como video comum: sem
texto de Short e com o link /watch.
"""

from __future__ import annotations

import re
import time
from datetime import date, timedelta
from urllib.parse import urlencode

import httpx

from ..config import get_settings
from .base import (HASHTAG_MAX, PublishError, PublishRequest, PublishResult, Progress, StateSaver,
                   compose_caption)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]
CHUNK = 8 * 1024 * 1024  # multiplo de 256 KB, como a API exige


TAGS_MAX_CHARS = 450  # o YouTube recusa o envio com mais de 500 caracteres de tags


def youtube_tags(search: object, hashtags: list[str]) -> list[str]:
    """Tags do envio: as de busca (frases, ex. "alanzoka gta 6") e depois as hashtags, sem repetir e sem passar do
    limite do YouTube. Tag com < ou > faz o YouTube recusar o video inteiro: sai."""
    out: list[str] = []
    seen: set[str] = set()
    items = [*(search if isinstance(search, list) else []), *hashtags]
    for raw in items:
        tag = re.sub(r"\s+", " ", str(raw or "").lstrip("#")).strip()[:100]
        key = tag.lower().replace(" ", "")
        if not tag or "<" in tag or ">" in tag or key in seen:
            continue
        if len(", ".join([*out, tag])) > TAGS_MAX_CHARS:
            break
        seen.add(key)
        out.append(tag)
    return out


def configured() -> bool:
    s = get_settings()
    return bool(s.google_client_id and s.google_client_secret)


def auth_url(state: str) -> str:
    s = get_settings()
    return AUTH_URL + "?" + urlencode({
        "client_id": s.google_client_id, "redirect_uri": s.redirect_uri("youtube"), "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "include_granted_scopes": "true", "state": state})


def _token_request(data: dict, http: httpx.Client) -> dict:
    s = get_settings()
    r = http.post(TOKEN_URL, data={**data, "client_id": s.google_client_id,
                                   "client_secret": s.google_client_secret})
    if r.status_code >= 500 or r.status_code == 429:
        # falha passageira do servidor de tokens: a autorizacao continua valida, entao a conta nao e marcada
        # como expirada (so vale tentar de novo)
        raise PublishError(f"Erro temporário do Google ao obter o token de acesso ({r.status_code}).",
                           retryable=True)
    if r.status_code >= 400:
        err = _json(r).get("error", "")
        if err == "invalid_grant":
            raise PublishError(
                "A autorização do Google expirou ou foi revogada. Reconecte a conta. (Com a tela de "
                "consentimento em modo “Testing”, isso acontece a cada 7 dias.)", needs_action=True, auth=True)
        raise PublishError(f"O Google recusou a troca de token ({err or r.status_code}).", needs_action=True,
                           auth=True)
    tok = r.json()
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
    if tok.get("refresh_token_expires_in"):
        # so vem quando o app do Google esta em modo "Testing": a autorizacao inteira vence (7 dias)
        tok["refresh_expires_at"] = time.time() + int(tok["refresh_token_expires_in"])
    return tok


def exchange_code(code: str, http: httpx.Client) -> dict:
    return _token_request({"code": code, "grant_type": "authorization_code",
                           "redirect_uri": get_settings().redirect_uri("youtube")}, http)


def ensure_token(token: dict, http: httpx.Client) -> dict:
    if token.get("access_token") and token.get("expires_at", 0) > time.time() + 30:
        return token
    if not token.get("refresh_token"):
        raise PublishError("Sem token de renovação do Google. Reconecte a conta.", needs_action=True, auth=True)
    fresh = _token_request({"refresh_token": token["refresh_token"], "grant_type": "refresh_token"}, http)
    return {**token, **fresh, "refresh_token": fresh.get("refresh_token") or token["refresh_token"]}


def check(token: dict, http: httpx.Client) -> list[str]:
    """Confere o acesso ao canal (chamada leve, sem publicar) e avisa antes da autorizacao vencer."""
    r = http.get(f"{API}/channels", params={"part": "id", "mine": "true"},
                 headers={"Authorization": f"Bearer {token['access_token']}"})
    if r.status_code >= 400:
        raise _api_error(r)
    warnings = []
    left = float(token.get("refresh_expires_at") or 0) - time.time()
    if 0 < left < 48 * 3600:
        hours = max(1, int(left // 3600))
        warnings.append(f"A autorização do YouTube vence em cerca de {hours} h (o app do Google está em modo "
                        "“Testing”, que dura 7 dias). Reconecte a conta antes disso para os envios não falharem.")
    return warnings


def safe_text(text: str, max_bytes: int) -> str:
    """O YouTube recusa o video inteiro com < ou > no titulo/descricao e mede o limite em bytes."""
    text = text.replace("<", "‹").replace(">", "›").strip()
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def revoke(token: dict, http: httpx.Client) -> None:
    tok = token.get("refresh_token") or token.get("access_token")
    if tok:
        try:
            http.post(REVOKE_URL, params={"token": tok})
        except httpx.HTTPError:
            pass


def _json(r: httpx.Response) -> dict:
    try:
        return r.json()
    except ValueError:
        return {}


def _api_error(r: httpx.Response) -> PublishError:
    body = _json(r).get("error", {})
    errors = body.get("errors") or [{}]
    reason = errors[0].get("reason", "") if isinstance(errors, list) and errors else ""
    message = body.get("message", "") if isinstance(body, dict) else ""
    if r.status_code == 401:
        return PublishError("Token do YouTube inválido. Reconecte a conta.", needs_action=True, auth=True)
    if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"):
        return PublishError("A cota diária da API do YouTube acabou; nova tentativa após o reinício da cota "
                            "(meia-noite do Pacífico).", retryable=True, retry_after=3 * 3600)
    if reason == "uploadLimitExceeded":
        return PublishError("O canal atingiu o limite de envios do YouTube por agora.", retryable=True,
                            retry_after=6 * 3600)
    if reason in ("youtubeSignupRequired", "channelNotFound"):
        return PublishError("Esta conta Google não tem um canal do YouTube.", needs_action=True)
    if reason in ("forbidden", "insufficientPermissions"):
        return PublishError("A conta não concedeu permissão de envio. Reconecte marcando todas as permissões.",
                            needs_action=True, auth=True)
    if reason in ("invalidTitle", "invalidDescription", "invalidTags", "invalidCategoryId", "invalidPublishAt",
                  "invalidVideoMetadata"):
        return PublishError(f"O YouTube recusou os metadados ({reason}): {message}", needs_action=True)
    if r.status_code >= 500:
        return PublishError(f"Erro temporário do YouTube ({r.status_code}).", retryable=True)
    return PublishError(f"Erro do YouTube ({r.status_code} {reason}): {message}"[:400])


def fetch_channel(token: dict, http: httpx.Client) -> dict:
    r = http.get(f"{API}/channels", params={"part": "snippet", "mine": "true"},
                 headers={"Authorization": f"Bearer {token['access_token']}"})
    if r.status_code >= 400:
        raise _api_error(r)
    items = r.json().get("items", [])
    if not items:
        raise PublishError("Esta conta Google não tem um canal do YouTube.", needs_action=True)
    sn = items[0].get("snippet", {})
    return {"id": items[0]["id"], "title": sn.get("title", ""), "handle": sn.get("customUrl", "")}


def publish(token: dict, req: PublishRequest, state: dict, save_state: StateSaver, progress: Progress,
            http: httpx.Client) -> PublishResult:
    """Envia o arquivo (retomavel). O `state` guarda a URL da sessao para retomar sem duplicar."""
    size = req.video_path.stat().st_size
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    long_form = req.fmt == "horizontal"
    if state.get("video_id"):
        return _result(state["video_id"], req.fmt)

    session_uri = state.get("session_uri", "")
    offset = 0
    if session_uri:
        r = http.put(session_uri, headers={**headers, "Content-Range": f"bytes */{size}", "Content-Length": "0"})
        if r.status_code in (200, 201):
            vid = r.json().get("id", "")
            save_state({**state, "video_id": vid})
            return _result(vid, req.fmt)
        if r.status_code == 308:
            rng = r.headers.get("Range", "")
            offset = int(rng.split("-")[1]) + 1 if "-" in rng else 0
        else:
            session_uri = ""  # sessao expirou: comeca outra

    if not session_uri:
        privacy = req.options.get("privacy", "public")
        if privacy not in ("public", "unlisted", "private"):
            privacy = "public"
        hashtags = [t for t in req.hashtags if t]
        text = req.description
        if long_form:
            # video comum: nada de #shorts (deixaria o corte longo com cara de Short reaproveitado)
            hashtags = [t for t in hashtags if t.lower().lstrip("#") not in ("shorts", "short")]
            text = re.sub(r"(?<![\w&])#shorts?\b", "", text, flags=re.I)
            text = re.sub(r"[ \t]{2,}", " ", text).strip()
        tags = youtube_tags(req.options.get("tags"), hashtags)
        # o YouTube mostra so 3 hashtags acima do titulo; mais que isso so ocupa a descricao
        description = safe_text(compose_caption(text, hashtags, 4900, max_tags=HASHTAG_MAX["youtube"]), 4900)
        body = {
            "snippet": {"title": safe_text(req.title, 400)[:100].strip() or ("Corte" if long_form else "Short"),
                        "description": description,
                        "tags": tags,
                        "categoryId": str(req.options.get("category_id", "20")),
                        "defaultLanguage": req.options.get("language", "pt")},
            "status": {"privacyStatus": privacy,
                       "selfDeclaredMadeForKids": bool(req.options.get("made_for_kids", False)),
                       "containsSyntheticMedia": bool(req.options.get("synthetic_media", False))},
        }
        r = http.post(UPLOAD_URL, params={"uploadType": "resumable", "part": "snippet,status"},
                      headers={**headers, "X-Upload-Content-Length": str(size),
                               "X-Upload-Content-Type": "video/mp4",
                               "Content-Type": "application/json; charset=UTF-8"},
                      json=body)
        if r.status_code >= 400:
            raise _api_error(r)
        session_uri = r.headers.get("Location", "")
        if not session_uri:
            raise PublishError("O YouTube não devolveu a sessão de envio.", retryable=True)
        save_state({**state, "session_uri": session_uri})
        offset = 0

    with req.video_path.open("rb") as f:
        while offset < size:
            f.seek(offset)
            chunk = f.read(CHUNK)
            end = offset + len(chunk) - 1
            try:
                r = http.put(session_uri, content=chunk,
                             headers={**headers, "Content-Length": str(len(chunk)),
                                      "Content-Range": f"bytes {offset}-{end}/{size}"})
            except httpx.HTTPError as exc:
                raise PublishError(f"Conexão interrompida durante o envio: {exc}", retryable=True) from exc
            if r.status_code in (200, 201):
                vid = r.json().get("id", "")
                if not vid:
                    raise PublishError("O YouTube concluiu o envio sem devolver o ID do vídeo.", retryable=True)
                save_state({**state, "session_uri": session_uri, "video_id": vid})
                progress(1.0, "Envio concluído")
                return _result(vid, req.fmt)
            if r.status_code == 308:
                rng = r.headers.get("Range", "")
                offset = int(rng.split("-")[1]) + 1 if "-" in rng else end + 1
                progress(offset / size, "Enviando para o YouTube")
                continue
            if r.status_code == 404:
                save_state({k: v for k, v in state.items() if k != "session_uri"})
                raise PublishError("A sessão de envio expirou; será reiniciada.", retryable=True)
            raise _api_error(r)
    raise PublishError("O envio terminou sem confirmação do YouTube.", retryable=True)


def _result(video_id: str, fmt: str = "vertical") -> PublishResult:
    url = (f"https://www.youtube.com/watch?v={video_id}" if fmt == "horizontal"
           else f"https://www.youtube.com/shorts/{video_id}")
    return PublishResult(status="published", external_id=video_id, url=url, state={"video_id": video_id})


def set_thumbnail(token: dict, video_id: str, cover, http: httpx.Client) -> str:
    """Opcional (exige canal verificado). Devolve '' em caso de sucesso ou o motivo da falha."""
    try:
        r = http.post("https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
                      params={"videoId": video_id, "uploadType": "media"},
                      headers={"Authorization": f"Bearer {token['access_token']}", "Content-Type": "image/jpeg"},
                      content=cover.read_bytes())
    except (httpx.HTTPError, OSError) as exc:
        return str(exc)
    return "" if r.status_code < 400 else f"capa não aplicada ({r.status_code})"


def fetch_metrics(token: dict, video_ids: list[str], http: httpx.Client) -> dict[str, dict]:
    """Estatisticas dos PROPRIOS videos: contadores publicos + YouTube Analytics (com atraso de 48–72 h)."""
    out: dict[str, dict] = {}
    headers = {"Authorization": f"Bearer {token['access_token']}"}
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i:i + 50]
        r = http.get(f"{API}/videos", params={"part": "statistics", "id": ",".join(batch)}, headers=headers)
        if r.status_code >= 400:
            raise _api_error(r)
        for it in r.json().get("items", []):
            st = it.get("statistics", {})
            out[it["id"]] = {"views": _i(st.get("viewCount")), "likes": _i(st.get("likeCount")),
                             "comments": _i(st.get("commentCount")), "shares": None, "extra": {}}
        try:
            ra = http.get(ANALYTICS_URL, headers=headers, params={
                "ids": "channel==MINE", "startDate": (date.today() - timedelta(days=90)).isoformat(),
                "endDate": date.today().isoformat(), "dimensions": "video",
                "metrics": "views,engagedViews,averageViewDuration,averageViewPercentage,likes,shares,"
                           "subscribersGained",
                "filters": "video==" + ",".join(batch)})
            if ra.status_code < 400:
                data = ra.json()
                cols = [c["name"] for c in data.get("columnHeaders", [])]
                for row in data.get("rows", []) or []:
                    rec = dict(zip(cols, row))
                    vid = rec.get("video")
                    if vid in out:
                        out[vid]["shares"] = _i(rec.get("shares"))
                        out[vid]["extra"] = {k: rec.get(k) for k in ("engagedViews", "averageViewDuration",
                                                                      "averageViewPercentage", "subscribersGained")}
        except httpx.HTTPError:
            pass
    return out


def _i(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
