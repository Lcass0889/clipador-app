"""Instagram Reels pela API oficial da Meta (caminho "Facebook Login" + envio retomavel de arquivo local).

Fatos confirmados na documentacao oficial em 12/11/2026:
- so contas profissionais (Business ou Creator); neste caminho a conta precisa estar ligada a uma Pagina;
- para publicar na PROPRIA conta, basta Standard Access com o usuario tendo papel no app (sem App Review);
- o envio de arquivo local usa upload_type=resumable + rupload.facebook.com (documentado so neste caminho);
  o caminho "Instagram Login" exige uma URL publica do video;
- nao existe agendamento nativo na API: o Clipador agenda e publica na hora marcada;
- limite de publicacoes em 24 h e lido em /content_publishing_limit (a documentacao cita 50 e 100);
- container expira em 24 h; token de usuario de longa duracao vale 60 dias.
"""

from __future__ import annotations

import re
import time
from urllib.parse import urlencode

import httpx

from ..config import get_settings
from .base import (HASHTAG_MAX, PublishError, PublishRequest, PublishResult, Progress, StateSaver,
                   compose_caption)

SCOPES = ["instagram_basic", "instagram_content_publish", "pages_show_list", "pages_read_engagement",
          "instagram_manage_insights", "business_management"]
INSIGHT_METRICS = "views,reach,likes,comments,shares,saved,total_interactions,ig_reels_avg_watch_time"

ERROR_HINTS = {
    2207027: ("O vídeo ainda está sendo processado pelo Instagram.", True),
    2207042: ("Limite diário de publicações do Instagram atingido.", True),
    2207026: ("O Instagram não aceitou o formato do vídeo.", False),
    2207003: ("O Instagram demorou demais para receber o vídeo.", True),
    2207020: ("O envio expirou no Instagram.", True),
    2207001: ("Erro temporário do servidor do Instagram.", True),
    2207032: ("O Instagram não conseguiu criar a mídia.", True),
    2207053: ("Erro desconhecido no envio ao Instagram.", True),
    2207008: ("O envio não existe mais ou expirou.", True),
    2207050: ("A conta do Instagram está restrita. Entre no app e resolva a pendência.", False),
    2207051: ("O Instagram bloqueou a publicação por suspeita de spam.", False),
    2207010: ("A legenda passou do limite de caracteres.", False),
    2207040: ("Marcações (@) em excesso na legenda.", False),
}


def graph(path: str = "") -> str:
    return f"https://graph.facebook.com/{get_settings().meta_graph_version}/{path.lstrip('/')}"


def configured() -> bool:
    s = get_settings()
    return bool(s.instagram_app_id and s.instagram_app_secret)


def auth_url(state: str) -> str:
    s = get_settings()
    return f"https://www.facebook.com/{s.meta_graph_version}/dialog/oauth?" + urlencode({
        "client_id": s.instagram_app_id, "redirect_uri": s.redirect_uri("instagram"), "state": state,
        "response_type": "code", "scope": ",".join(SCOPES)})


def _err(r: httpx.Response) -> PublishError:
    try:
        e = r.json().get("error", {})
    except ValueError:
        e = {}
    code, sub, msg = e.get("code"), e.get("error_subcode"), e.get("error_user_msg") or e.get("message", "")
    if "cannot call api for app" in str(e.get("message", "")).lower():
        # visto em 26/11/2026: a Meta bloqueou a conta de desenvolvedor ("atividade incomum") e o app perdeu o
        # direito de agir pela conta ate o dono confirmar a conta em developers.facebook.com
        return PublishError("A Meta bloqueou o acesso do Clipador a esta conta. Entre em developers.facebook.com "
                            "com a conta que administra o app “Clipador” e conclua a confirmação pedida (“Confirm "
                            "Account”). Depois disso o envio é refeito sozinho.", needs_action=True, account=True)
    if code == 190 or r.status_code == 401:
        return PublishError("O acesso ao Instagram expirou ou foi revogado. Reconecte a conta.",
                            needs_action=True, auth=True)
    if code in (10, 200) or (isinstance(code, int) and 200 <= code < 300):
        return PublishError("Permissão insuficiente no Instagram. Reconecte aceitando todas as permissões e "
                            "confira se a conta é profissional e ligada a uma Página.", needs_action=True, auth=True)
    if code in (4, 17, 32, 613, 80002):
        return PublishError("Limite de chamadas da API da Meta atingido; nova tentativa mais tarde.",
                            retryable=True, retry_after=1800)
    if sub in ERROR_HINTS:
        text, retry = ERROR_HINTS[sub]
        return PublishError(text, retryable=retry, needs_action=not retry,
                            retry_after=6 * 3600 if sub == 2207042 else None, account=sub == 2207050)
    if r.status_code >= 500:
        return PublishError("Erro temporário da API da Meta.", retryable=True)
    if not e:
        # o rupload responde {"debug_info": {"type": ..., "message": ...}}, sem "error"
        try:
            dbg = r.json().get("debug_info") or {}
        except ValueError:
            dbg = {}
        if dbg:
            # Visto em 26/11/2026: "ProcessingFailedError" (retriable=false) sai ao acaso para arquivos que sobem
            # bem na tentativa seguinte (o mesmo corte de 40 s passou e o de 35 s falhou). Vale um novo envio.
            return PublishError(f"O Instagram recusou o envio do arquivo ({dbg.get('type', '?')}: "
                                f"{dbg.get('message', '')}); será enviado de novo.", retryable=True, retry_after=120)
        return PublishError(f"Erro do Instagram (HTTP {r.status_code}): {r.text[:200]}")
    return PublishError(f"Erro do Instagram ({code}/{sub}): {msg}"[:400])


def _get(http: httpx.Client, url: str, params: dict) -> dict:
    try:
        r = http.get(url, params=params)
    except httpx.HTTPError as exc:
        raise PublishError(f"Falha de conexão com a Meta: {exc}", retryable=True) from exc
    if r.status_code >= 400:
        raise _err(r)
    return r.json()


def _post(http: httpx.Client, url: str, data: dict) -> dict:
    try:
        r = http.post(url, data=data)
    except httpx.HTTPError as exc:
        raise PublishError(f"Falha de conexão com a Meta: {exc}", retryable=True) from exc
    if r.status_code >= 400:
        raise _err(r)
    return r.json()


def exchange_code(code: str, http: httpx.Client) -> dict:
    s = get_settings()
    short = _get(http, graph("oauth/access_token"), {
        "client_id": s.instagram_app_id, "client_secret": s.instagram_app_secret,
        "redirect_uri": s.redirect_uri("instagram"), "code": code})
    return extend_token(short["access_token"], http)


def extend_token(user_token: str, http: httpx.Client) -> dict:
    """Troca por um token de usuario de longa duracao (60 dias). Sem credenciais do app, usa o token como veio."""
    s = get_settings()
    if not configured():
        return {"user_token": user_token, "expires_at": 0}
    data = _get(http, graph("oauth/access_token"), {
        "grant_type": "fb_exchange_token", "client_id": s.instagram_app_id,
        "client_secret": s.instagram_app_secret, "fb_exchange_token": user_token})
    expires = int(data.get("expires_in") or 60 * 86400)
    return {"user_token": data["access_token"], "expires_at": time.time() + expires}


def list_accounts(user_token: str, http: httpx.Client) -> list[dict]:
    """Contas profissionais do Instagram ligadas as Paginas que o usuario administra."""
    data = _get(http, graph("me/accounts"), {
        "fields": "id,name,access_token,instagram_business_account{id,username}", "limit": 100,
        "access_token": user_token})
    out = []
    for page in data.get("data", []):
        ig = page.get("instagram_business_account")
        if ig:
            out.append({"ig_id": ig["id"], "username": ig.get("username", ""), "page_id": page["id"],
                        "page_name": page.get("name", ""), "page_token": page.get("access_token", "")})
    return out


def diagnose_no_account(user_token: str, http: httpx.Client) -> str:
    """Por que nenhuma conta do Instagram apareceu: nenhuma Pagina liberada, Pagina sem Instagram ou permissao negada."""
    try:
        perms = _get(http, graph("me/permissions"), {"access_token": user_token}).get("data", [])
        declined = [p["permission"] for p in perms if p.get("status") != "granted"]
    except PublishError:
        declined = []
    needed = [p for p in declined if p in ("pages_show_list", "instagram_basic", "instagram_content_publish")]
    if needed:
        return ("Na autorização, as permissões " + ", ".join(needed) + " ficaram desmarcadas. Conecte de novo e "
                "deixe todas marcadas.")
    try:
        pages = _get(http, graph("me/accounts"), {"fields": "name,instagram_business_account",
                                                   "limit": 100, "access_token": user_token}).get("data", [])
    except PublishError:
        pages = []
    if not pages:
        return ("O Facebook não liberou nenhuma Página para o Clipador. Conecte de novo e, na tela do Facebook, "
                "marque a Página ligada ao seu Instagram (se ela não aparecer, clique em “Editar acesso”). "
                "Se você não tem uma Página do Facebook, crie uma e vincule o Instagram a ela.")
    names = ", ".join(f"“{p.get('name', '')}”" for p in pages[:5])
    return (f"O Clipador encontrou a(s) Página(s) {names}, mas nenhuma tem uma conta profissional do Instagram "
            "vinculada. Vincular pela Central de Contas não basta: no Facebook, mude para o perfil da Página → "
            "Configurações → Contas vinculadas → Instagram → Conectar. Confira também se o Instagram é conta "
            "profissional (Criador de conteúdo ou Empresa).")


def fetch_user_id(user_token: str, http: httpx.Client) -> str:
    """ID do usuario do Facebook dono do token: diz quais contas vieram do mesmo login. '' se nao der para ler."""
    try:
        return str(_get(http, graph("me"), {"fields": "id", "access_token": user_token}).get("id") or "")
    except PublishError:
        return ""


def ensure_token(token: dict, http: httpx.Client) -> dict:
    exp = float(token.get("expires_at") or 0)
    if exp and exp < time.time():
        raise PublishError("O acesso ao Instagram expirou (validade de 60 dias). Reconecte a conta.",
                           needs_action=True, auth=True)
    if exp and exp - time.time() < 10 * 86400 and configured() and token.get("user_token"):
        try:
            fresh = extend_token(token["user_token"], http)
            return {**token, **fresh}
        except PublishError:
            return token
    return token


def revoke(token: dict, http: httpx.Client) -> None:
    """Remove a autorizacao do app para o usuario do Facebook INTEIRO: todas as contas do Instagram conectadas
    por esse mesmo login perdem o acesso. Quem chama so deve usar ao desconectar a ultima delas."""
    if token.get("user_token"):
        try:
            http.delete(graph("me/permissions"), params={"access_token": token["user_token"]})
        except httpx.HTTPError:
            pass


def publishing_quota(token: dict, ig_id: str, http: httpx.Client) -> tuple[int, int]:
    data = _get(http, graph(f"{ig_id}/content_publishing_limit"),
                {"fields": "quota_usage,config", "access_token": _tok(token)})
    row = (data.get("data") or [{}])[0]
    return int(row.get("quota_usage", 0)), int((row.get("config") or {}).get("quota_total", 50))


def check(token: dict, ig_id: str, http: httpx.Client) -> list[str]:
    """Confere se o app ainda pode agir pela conta (chamada leve, sem publicar). Levanta PublishError."""
    _get(http, graph(ig_id), {"fields": "username", "access_token": _tok(token)})
    return []


_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U0001FC00-\U0001FFFF☀-➿⬀-⯿️‍⃣]")


# Hashtags que fazem a Meta descartar a legenda (config_issue CAPTION_NOT_ATTACHED). Medido em 26/11/2026 na
# @jogatividade_clips: com "#cortesdelive #gamerbr" a legenda caiu nos Reels das 16h, 18h e 20h (com e sem
# emojis, com e sem o nome do streamer; as que "apareceram depois" foram coladas a mao no instagram.com).
# Trocando so essas duas por "#memesbr #reels", o Reel das 22h saiu sem config_issue e com a legenda.
DROPPED_TAGS = {"cortesdelive", "gamerbr"}
_INLINE_TAG = re.compile(r"(?<!\w)#(\w+)")


def safe_hashtags(tags: list[str]) -> list[str]:
    return [t for t in tags if t and t.lstrip("#").lower() not in DROPPED_TAGS]


def drop_flagged_tags(text: str) -> str:
    """Tira do texto as hashtags de DROPPED_TAGS escritas no meio da legenda."""
    out = _INLINE_TAG.sub(lambda m: "" if m.group(1).lower() in DROPPED_TAGS else m.group(0), text)
    return re.sub(r"[ \t]{2,}", " ", out)


def strip_emoji(text: str) -> str:
    """Tira os emojis da legenda do Instagram.

    Adotado em 25 e 26/11/2026, quando os Reels saiam com CAPTION_NOT_ATTACHED. Depois se viu que a legenda sem
    emojis tambem vinha com esse aviso e aparecia no post minutos depois (ver CAPTION_RECHECKS); nao ha prova de
    que os emojis fossem a causa, mas sem eles a legenda chegou inteira no Reel conferido.
    """
    out = _EMOJI.sub("", text)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n[ \t]+", "\n", out)
    return out.strip()


def _tok(token: dict) -> str:
    return token.get("page_token") or token.get("user_token") or ""


def publish(token: dict, ig_id: str, req: PublishRequest, state: dict, save_state: StateSaver,
            progress: Progress, http: httpx.Client) -> PublishResult:
    access = _tok(token)
    caption = strip_emoji(compose_caption(drop_flagged_tags(req.description or req.title),
                                          safe_hashtags(req.hashtags), 2200, max_tags=HASHTAG_MAX["instagram"]))
    if state.get("media_id"):
        return _finish(http, access, state["media_id"], caption, state.get("config_issue", ""))

    container = state.get("container_id", "")
    # "uploaded" so e gravado depois que o rupload confirma o arquivo inteiro. O container e criado (e salvo)
    # antes do envio; se o envio foi interrompido, ele fica IN_PROGRESS vazio ate expirar (24 h).
    uploaded = bool(state.get("uploaded"))
    base = {k: v for k, v in state.items() if k not in ("container_id", "uploaded")}
    status = ""
    if container:
        try:
            status = _get(http, graph(container), {"fields": "status_code", "access_token": access}) \
                .get("status_code", "")
        except PublishError:
            status = ""
        # Um container sem o arquivo nunca foi passado ao media_publish: descartar e refazer nao duplica o post.
        if status in ("EXPIRED", "ERROR", "") or (status == "IN_PROGRESS" and not uploaded):
            container, status = "", ""

    upload_tries = 0
    while not container:
        upload_tries += 1
        used, total = publishing_quota(token, ig_id, http)
        if used >= total:
            raise PublishError(f"Limite de {total} publicações em 24 h do Instagram atingido.", retryable=True,
                               retry_after=4 * 3600)
        data = {"media_type": "REELS", "upload_type": "resumable", "caption": caption, "access_token": access,
                "thumb_offset": str(int(max(0.0, req.cover_offset_s) * 1000))}
        created = _post(http, graph(f"{ig_id}/media"), data)
        container, upload_uri = created.get("id", ""), created.get("uri", "")
        if not container or not upload_uri:
            raise PublishError("A Meta não devolveu o endereço de envio.", retryable=True)
        save_state({**base, "container_id": container})
        progress(0.1, "Enviando para o Instagram")
        size = req.video_path.stat().st_size
        try:
            with req.video_path.open("rb") as f:
                r = http.post(upload_uri, content=f.read(), timeout=httpx.Timeout(60, read=900, write=900),
                              headers={"Authorization": f"OAuth {access}", "offset": "0", "file_size": str(size)})
        except httpx.HTTPError as exc:
            raise PublishError(f"Conexão interrompida durante o envio: {exc}", retryable=True) from exc
        if r.status_code >= 400 or not _ok(r):
            err = _err(r) if r.status_code >= 400 else PublishError("O envio ao Instagram falhou.", retryable=True)
            if not err.retryable or upload_tries >= 3:
                raise err
            # recusa ao acaso do rupload: o container ficou sem arquivo (nunca vai ao ar); refaz com outro
            save_state(dict(base))
            container = ""
            time.sleep(5)
            continue
        save_state({**base, "container_id": container, "uploaded": True})
        status = "IN_PROGRESS"

    # aguarda o processamento (a documentacao recomenda consultar por ate ~5 minutos)
    deadline = time.time() + 6 * 60
    while status not in ("FINISHED", "PUBLISHED"):
        if time.time() > deadline:
            raise PublishError("O Instagram ainda está processando o vídeo; a publicação será retomada.",
                               retryable=True, retry_after=180)
        time.sleep(6)
        info = _get(http, graph(container), {"fields": "status_code,status", "access_token": access})
        status = info.get("status_code", "")
        progress(0.6, "Aguardando o processamento do Instagram")
        if status == "ERROR":
            save_state(dict(base))
            raise PublishError(f"O Instagram rejeitou o vídeo: {info.get('status', 'erro de processamento')}")
        if status == "EXPIRED":
            save_state(dict(base))
            raise PublishError("O envio expirou no Instagram; será refeito.", retryable=True)

    if status == "PUBLISHED":
        # ja publicado numa tentativa anterior: so falta descobrir o ID (nao publica de novo)
        raise PublishError("O Instagram indica que este envio já foi publicado, mas o ID não foi recebido. "
                           "Confira o perfil e marque a publicação manualmente.", needs_action=True)
    published = _post(http, graph(f"{ig_id}/media_publish"), {"creation_id": container, "access_token": access})
    media_id = published.get("id", "")
    if not media_id:
        raise PublishError("O Instagram não confirmou a publicação.", retryable=True)
    # Desde 28/09/2026 a Meta pode publicar e descartar parte do pedido (ex.: a legenda reprovada na checagem de
    # integridade); o aviso vem em "config_issue" (CAPTION_NOT_ATTACHED, USER_TAGGING_FAILURE).
    issue = str(published.get("config_issue") or "")
    save_state({**base, "container_id": container, "uploaded": True, "media_id": media_id,
                **({"config_issue": issue} if issue else {})})
    return _finish(http, access, media_id, caption, issue)


def _ok(r: httpx.Response) -> bool:
    try:
        return bool(r.json().get("success", True))
    except ValueError:
        return True


CAPTION_MISSING_DETAIL = ("O Instagram publicou o Reel sem a legenda (a Meta a descartou na checagem automática). "
                          "Abra o Reel no app, toque em ⋯ > Editar e cole a legenda.")

# Visto em 26/11/2026: o media_publish devolveu CAPTION_NOT_ATTACHED e o post veio sem o campo caption, mas
# minutos depois a legenda inteira estava no Reel (no app e na API). Por isso o aviso so sai se a legenda
# continuar faltando depois destas novas consultas. (Obs.: nos Reels de 26/11 das 16h, 18h e 20h a legenda que
# "apareceu depois" tinha sido colada a mao no instagram.com; a causa medida foram as hashtags de DROPPED_TAGS.)
CAPTION_RECHECKS = 8
CAPTION_RECHECK_S = 30


def _finish(http: httpx.Client, access: str, media_id: str, caption: str = "", issue: str = "") -> PublishResult:
    url, caption_missing = "", issue == "CAPTION_NOT_ATTACHED"
    try:
        for attempt in range(CAPTION_RECHECKS + 1):
            info = _get(http, graph(media_id), {"fields": "permalink,caption", "access_token": access})
            url = info.get("permalink", "") or url
            # quem decide e o post: a Meta omite o campo enquanto a legenda nao esta nele
            caption_missing = bool(caption.strip()) and not str(info.get("caption") or "").strip()
            if not caption_missing or attempt == CAPTION_RECHECKS:
                break
            time.sleep(CAPTION_RECHECK_S)
    except PublishError:
        pass
    state: dict = {"media_id": media_id}
    detail = ""
    if caption_missing:
        state.update(caption_missing=True, caption=caption)
        detail = CAPTION_MISSING_DETAIL
    elif issue == "USER_TAGGING_FAILURE":
        detail = "O Instagram publicou o Reel sem as marcações de pessoas."
    return PublishResult(status="published", external_id=media_id, url=url, detail=detail, state=state)


def fetch_metrics(token: dict, media_ids: list[str], http: httpx.Client) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for mid in media_ids:
        try:
            data = _get(http, graph(f"{mid}/insights"), {"metric": INSIGHT_METRICS, "access_token": _tok(token)})
        except PublishError as exc:
            if exc.auth:
                raise
            continue
        vals = {row["name"]: (row.get("values") or [{}])[0].get("value") for row in data.get("data", [])}
        out[mid] = {"views": vals.get("views"), "likes": vals.get("likes"), "comments": vals.get("comments"),
                    "shares": vals.get("shares"),
                    "extra": {k: vals.get(k) for k in ("reach", "saved", "total_interactions",
                                                        "ig_reels_avg_watch_time") if vals.get(k) is not None}}
    return out
