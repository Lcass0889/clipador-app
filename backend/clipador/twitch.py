"""Clipes que os espectadores fizeram da VOD na Twitch, como sinal de seleção.

Uma VOD da Twitch traz uma prova que nenhuma transcrição tem: os clipes que o próprio público fez enquanto assistia
(ou depois, a partir da VOD). Cada clipe da API Helix diz de qual VOD veio (``video_id``), em que segundo dela
começa (``vod_offset``), quanto dura e quantas visualizações teve. Em live de jogo isso pesa: a IA lê o que foi
falado, e uma perseguição, um clutch ou um susto costumam ser um grito e doze segundos sem fala.

Ideia e funções puras adaptadas do OpenShorts (github.com/mutonby/openshorts, ``twitch_signals.py``,
licença MIT, (c) 2024 OpenShorts).

O Clipador não baixa vídeo nenhum da Twitch: só lê dados públicos dos clipes (início, duração, visualizações) com um
token de aplicativo (client credentials), sem conta de usuário. Sem o ID e a chave do app nas Configurações, nada
é chamado.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .config import get_settings

HELIX = "https://api.twitch.tv/helix"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
MAX_CLIP_PAGES = 5  # 100 clipes por pagina; a Helix devolve os mais vistos primeiro
CLIP_LOOKBACK = timedelta(days=60)  # clipes feitos da VOD depois da live
TIMEOUT = 15.0

# clipes de espectadores que se sobrepoem (ou quase) sao o mesmo momento
MERGE_GAP = 3.0

_VOD_PATH = re.compile(r"^/(?:[^/]+/)?(?:videos?|v)/(\d+)/?$")
_TWITCH_HOSTS = ("twitch.tv", "www.twitch.tv", "m.twitch.tv")


class TwitchError(RuntimeError):
    """Falha que o usuário precisa ver (credencial, VOD inexistente, rede)."""


# ----------------------------------------------------------------------------- funcoes puras
def parse_vod_id(url: object) -> str | None:
    """O número da VOD em ``twitch.tv/videos/<id>`` (ou o número sozinho); None para o resto.

    Links de clipe (``clips.twitch.tv/...``, ``twitch.tv/<canal>/clip/...``) e páginas de canal não são VODs.
    """
    text = str(url or "").strip()
    if re.fullmatch(r"v?\d{6,12}", text):
        return text.lstrip("v")
    try:
        parsed = urlparse(text if "://" in text else f"https://{text}")
    except ValueError:
        return None
    if (parsed.hostname or "").lower() not in _TWITCH_HOSTS:
        return None
    m = _VOD_PATH.match(parsed.path or "")
    return m.group(1) if m else None


def parse_helix_duration(value: object) -> float:
    """Durações da Helix vêm como ``3h2m1s``; segundos."""
    total = 0.0
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)([hms])", str(value or "")):
        total += float(amount) * {"h": 3600, "m": 60, "s": 1}[unit]
    return total


def shift_clips(clips: list[dict], offset: float, duration: float) -> list[dict]:
    """Leva clipes do tempo da VOD para o tempo do arquivo importado.

    ``offset`` é o segundo da VOD em que o arquivo começa (quando você baixou só um pedaço da live). Fica o clipe
    cujo meio cai dentro do arquivo, com as bordas presas a ele.
    """
    out = []
    start = float(offset or 0)
    for c in clips or []:
        try:
            s = float(c["start"]) - start
            e = s + max(1.0, float(c.get("duration") or 0))
        except (KeyError, TypeError, ValueError):
            continue
        mid = (s + e) / 2
        if mid < 0 or mid > duration:
            continue
        out.append({"start": round(max(0.0, s), 2), "end": round(min(duration, e), 2),
                    "views": int(c.get("views") or 0)})
    out.sort(key=lambda c: (c["start"], c["end"]))
    return out


def hot_spans(clips: list[dict], gap: float = MERGE_GAP) -> list[dict]:
    """Junta clipes que se sobrepõem num momento só: ``{start, end, clips, views, top}``, do mais visto ao menos.

    Vários espectadores clipam o mesmo lance com bordas um pouco diferentes; contar cada um como um momento
    repetiria o corte. ``top`` é o trecho do clipe mais visto do grupo (o enquadramento que o público preferiu).
    """
    groups: list[dict] = []
    for c in sorted(clips or [], key=lambda c: c["start"]):
        if groups and c["start"] <= groups[-1]["end"] + gap:
            g = groups[-1]
            g["end"] = max(g["end"], c["end"])
            g["clips"] += 1
            g["views"] += int(c.get("views") or 0)
            if int(c.get("views") or 0) > g["_top_views"]:
                g["top"], g["_top_views"] = (c["start"], c["end"]), int(c.get("views") or 0)
        else:
            groups.append({"start": c["start"], "end": c["end"], "clips": 1, "views": int(c.get("views") or 0),
                           "top": (c["start"], c["end"]), "_top_views": int(c.get("views") or 0)})
    for g in groups:
        g.pop("_top_views", None)
    groups.sort(key=lambda g: (-g["views"], -g["clips"], g["start"]))
    return groups


def heat_score(views: int, clips: int) -> float:
    """Nota de 0 a 100 do interesse do público: cresce devagar (log), para um clipe viral não engolir os outros."""
    return round(min(100.0, 45.0 + 9.0 * math.log10(1 + max(0, views)) + 4.0 * min(5, max(0, clips - 1))), 1)


# ----------------------------------------------------------------------------- Helix
def configured() -> bool:
    s = get_settings()
    return bool(s.twitch_client_id.strip() and s.twitch_client_secret.strip())


def _app_token(client: httpx.Client, cid: str, secret: str) -> str:
    r = client.post(TOKEN_URL, data={"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"})
    if r.status_code != 200:
        raise TwitchError("A Twitch recusou o ID ou a chave secreta do app. Confira em Configurações → "
                          "Clipes dos espectadores (Twitch).")
    token = (r.json() or {}).get("access_token")
    if not token:
        raise TwitchError("A Twitch não devolveu um token de acesso para o app.")
    return str(token)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_viewer_clips(vod_id: str, *, client: httpx.Client | None = None) -> dict:
    """Clipes da VOD no tempo dela: ``{"vod": {...}, "clips": [{"start", "duration", "views"}]}``.

    Levanta TwitchError com uma mensagem para o usuário quando não dá para buscar.
    """
    s = get_settings()
    cid, secret = s.twitch_client_id.strip(), s.twitch_client_secret.strip()
    if not cid or not secret:
        raise TwitchError("Configure o ID e a chave secreta do app da Twitch em Configurações → "
                          "Clipes dos espectadores (Twitch).")
    own = client is None
    client = client or httpx.Client(timeout=TIMEOUT)
    try:
        token = _app_token(client, cid, secret)
        headers = {"Client-Id": cid, "Authorization": f"Bearer {token}"}
        r = client.get(f"{HELIX}/videos", params={"id": vod_id}, headers=headers)
        data = (r.json() or {}).get("data") or [] if r.status_code == 200 else []
        if not data:
            raise TwitchError("A Twitch não encontrou essa VOD. Ela pode ter sido apagada (a Twitch guarda VODs "
                              "por 7 a 60 dias) ou ser privada.")
        video = data[0]
        created = datetime.fromisoformat(str(video.get("created_at", "")).replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        params: dict = {"broadcaster_id": video.get("user_id"), "first": 100, "started_at": _iso(created),
                        "ended_at": _iso(min(now, created + CLIP_LOOKBACK))}
        clips: list[dict] = []
        for _ in range(MAX_CLIP_PAGES):
            r = client.get(f"{HELIX}/clips", params=params, headers=headers)
            if r.status_code != 200:
                break
            body = r.json() or {}
            for c in body.get("data") or []:
                if str(c.get("video_id") or "") != str(vod_id) or c.get("vod_offset") is None:
                    continue  # clipe de outra live, ou feito quando a VOD ainda nao existia
                clips.append({"start": float(c["vod_offset"]), "duration": float(c.get("duration") or 0),
                              "views": int(c.get("view_count") or 0)})
            cursor = (body.get("pagination") or {}).get("cursor")
            if not cursor:
                break
            params["after"] = cursor
    except (httpx.HTTPError, ValueError) as exc:  # rede, ou resposta que nao e o JSON esperado
        raise TwitchError(f"Não foi possível falar com a Twitch agora ({type(exc).__name__}).") from exc
    finally:
        if own:
            client.close()
    clips.sort(key=lambda c: -c["views"])
    return {"vod": {"id": str(vod_id), "title": str(video.get("title") or "")[:200],
                    "channel": str(video.get("user_name") or video.get("user_login") or "")[:80],
                    "duration": parse_helix_duration(video.get("duration")),
                    "created_at": str(video.get("created_at") or "")},
            "clips": clips}


# ----------------------------------------------------------------------------- arquivo do video
FILE_NAME = "viewer_clips.json"


def save(vdir: Path, payload: dict) -> None:
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / FILE_NAME).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def load(vdir: Path) -> list[dict]:
    """Clipes já no tempo do vídeo (``[{start, end, views}]``); vazio quando não há."""
    path = vdir / FILE_NAME
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for c in data.get("clips") or []:
        try:
            out.append({"start": float(c["start"]), "end": float(c["end"]), "views": int(c.get("views") or 0)})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def summary_of(vod: dict, clips_in_video: list[dict], total_on_vod: int, offset: float) -> dict:
    spans = hot_spans(clips_in_video)
    return {"vod_id": vod.get("id", ""), "titulo": vod.get("title", ""), "canal": vod.get("channel", ""),
            "duracao_vod": vod.get("duration", 0.0), "inicio_no_vod": round(float(offset or 0), 2),
            "clipes": len(clips_in_video), "clipes_na_vod": int(total_on_vod), "momentos": len(spans),
            "visualizacoes": sum(c["views"] for c in clips_in_video),
            "buscado_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
