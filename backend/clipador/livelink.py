"""Link da live (modo "link" da gravação): o programa abre a live num player escondido, como um espectador, e grava o
que toca. O Clipador não baixa vídeo nenhum da plataforma.

Aqui só se valida e normaliza o link que a pessoa colou: https, só Twitch, YouTube e Kick, e só páginas que tocam
uma live (canal da Twitch ou do Kick, vídeo ou canal ao vivo do YouTube). VOD, clipe, Shorts e páginas do site
(busca, categorias, configurações) são recusados com uma mensagem simples.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

PLATFORMS = ("twitch", "youtube", "kick")
LABELS = {"twitch": "Twitch", "youtube": "YouTube", "kick": "Kick"}

TWITCH_HOSTS = {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}
TWITCH_PLAYER_HOSTS = {"player.twitch.tv"}
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com"}
YOUTU_BE_HOSTS = {"youtu.be", "www.youtu.be"}
KICK_HOSTS = {"kick.com", "www.kick.com"}

TWITCH_CHANNEL_RE = re.compile(r"^[a-z0-9_]{2,25}$")  # o mesmo login do chat (live.CHANNEL_RE)
KICK_CHANNEL_RE = re.compile(r"^[a-z0-9_-]{2,30}$")
YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")
YT_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")

# primeiras partes do caminho que são páginas do site, não canais
TWITCH_RESERVED = {
    "directory", "videos", "search", "settings", "subscriptions", "inventory", "wallet", "drops", "turbo",
    "friends", "messages", "following", "login", "signup", "store", "prime", "downloads", "jobs", "p", "u",
    "moderator", "popout", "embed", "broadcast", "dashboard", "payments", "bits", "privacy", "team", "user",
}
KICK_RESERVED = {
    "categories", "category", "browse", "following", "search", "video", "videos", "clips", "settings",
    "dashboard", "login", "signup", "privacy-policy", "terms-of-service", "community-guidelines", "dmca-policy",
    "help", "subscriptions", "wallet", "messages", "notifications",
}

MAX_URL = 2000


class LinkError(ValueError):
    """Link que não dá para gravar; a mensagem vai para a pessoa como está."""


ERR_EMPTY = "Cole o link da live."
ERR_HTTPS = "Use o link completo da live, começando com https://."
ERR_PLATFORM = "Só dá para gravar lives da Twitch, do YouTube ou do Kick pelo link."
ERR_TWITCH = "Use o link do canal da Twitch, como twitch.tv/canal."
ERR_TWITCH_VOD = ("Esse link é de um vídeo já gravado ou de um clipe da Twitch. Use o link do canal ao vivo, "
                  "como twitch.tv/canal.")
ERR_YOUTUBE = "Use o link da live do YouTube, como youtube.com/watch?v=... ou youtube.com/@canal/live."
ERR_YOUTUBE_SHORTS = "Shorts não são lives. Use o link da live do YouTube."
ERR_KICK = "Use o link do canal do Kick, como kick.com/canal."
ERR_KICK_VOD = "Esse link é de um vídeo já gravado ou de um clipe do Kick. Use o link do canal ao vivo, como kick.com/canal."


def _split(raw: str):
    text = (raw or "").strip()
    if not text:
        raise LinkError(ERR_EMPTY)
    if len(text) > MAX_URL or any(ch.isspace() for ch in text):
        raise LinkError(ERR_HTTPS)
    low = text.lower()
    if low.startswith("http://"):
        text = "https://" + text[len("http://"):]  # o player sempre abre em https
    elif not low.startswith("https://"):
        if "://" in text or low.startswith(("javascript:", "data:", "file:", "about:")):
            raise LinkError(ERR_HTTPS)
        text = "https://" + text  # "twitch.tv/canal" colado sem o começo
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise LinkError(ERR_HTTPS) from exc
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise LinkError(ERR_HTTPS)
    if parts.username is not None or parts.password is not None or port not in (None, 443):
        raise LinkError(ERR_PLATFORM)
    host = parts.hostname.lower().rstrip(".")
    segs = [s for s in parts.path.split("/") if s]
    return host, segs, parse_qs(parts.query)


def _twitch(segs: list[str], query: dict, player: bool) -> dict:
    if player:
        if query.get("video") or query.get("collection"):
            raise LinkError(ERR_TWITCH_VOD)
        name = (query.get("channel") or [""])[0].strip().lower()
    else:
        if not segs:
            raise LinkError(ERR_TWITCH)
        first = segs[0].lower()
        if first in ("videos", "v") or (len(segs) >= 2 and segs[1].lower() in ("clip", "clips", "videos", "v")):
            raise LinkError(ERR_TWITCH_VOD)
        if first == "popout" and len(segs) >= 2:  # twitch.tv/popout/<canal>/... (janela do player/chat)
            first = segs[1].lower()
        elif first in TWITCH_RESERVED:
            raise LinkError(ERR_TWITCH)  # twitch.tv/<canal>/about e afins: o canal
        name = first
    if not TWITCH_CHANNEL_RE.match(name) or name in TWITCH_RESERVED:
        raise LinkError(ERR_TWITCH)
    return {"platform": "twitch", "url": f"https://www.twitch.tv/{name}", "channel": name,
            "label": f"Twitch · {name}"}


def _youtube_video(video_id: str) -> dict:
    if not YT_ID_RE.match(video_id):
        raise LinkError(ERR_YOUTUBE)
    return {"platform": "youtube", "url": f"https://www.youtube.com/watch?v={video_id}", "video_id": video_id,
            "label": f"YouTube · {video_id}"}


def _youtube(segs: list[str], query: dict) -> dict:
    if not segs:
        raise LinkError(ERR_YOUTUBE)
    first = segs[0]
    if first.lower() == "shorts":
        raise LinkError(ERR_YOUTUBE_SHORTS)
    if first.lower() == "watch" and len(segs) == 1:
        return _youtube_video((query.get("v") or [""])[0].strip())
    if first.lower() in ("live", "embed") and len(segs) == 2:
        return _youtube_video(segs[1])
    # página "ao vivo" de um canal: youtube.com/@canal/live ou youtube.com/channel/UC.../live
    if first.startswith("@") and len(segs) <= 2 and (len(segs) == 1 or segs[1].lower() in ("live", "streams")):
        if not YT_HANDLE_RE.match(first):
            raise LinkError(ERR_YOUTUBE)
        return {"platform": "youtube", "url": f"https://www.youtube.com/{first}/live", "handle": first,
                "label": f"YouTube · {first}"}
    if first.lower() == "channel" and len(segs) in (2, 3) and (len(segs) == 2 or segs[2].lower() in ("live", "streams")):
        if not YT_CHANNEL_ID_RE.match(segs[1]):
            raise LinkError(ERR_YOUTUBE)
        return {"platform": "youtube", "url": f"https://www.youtube.com/channel/{segs[1]}/live",
                "channel_id": segs[1], "label": f"YouTube · {segs[1]}"}
    raise LinkError(ERR_YOUTUBE)


def _kick(segs: list[str]) -> dict:
    if not segs:
        raise LinkError(ERR_KICK)
    first = segs[0].lower()
    if first in ("video", "videos") or (len(segs) >= 2 and segs[1].lower() in ("videos", "clips", "clip")):
        raise LinkError(ERR_KICK_VOD)
    if first in KICK_RESERVED or not KICK_CHANNEL_RE.match(first):  # kick.com/<canal>/about e afins: o canal
        raise LinkError(ERR_KICK)
    return {"platform": "kick", "url": f"https://kick.com/{first}", "channel": first, "label": f"Kick · {first}"}


def parse(raw: str) -> dict:
    """Valida e normaliza o link da live.

    Devolve {"platform", "url", "label"} e, conforme a plataforma, "channel" (Twitch e Kick), "video_id", "handle"
    ou "channel_id" (YouTube). A url sai sempre no formato canônico em https. Levanta LinkError com a mensagem
    para a pessoa."""
    host, segs, query = _split(raw)
    if host in TWITCH_HOSTS or host in TWITCH_PLAYER_HOSTS:
        return _twitch(segs, query, player=host in TWITCH_PLAYER_HOSTS)
    if host in YOUTUBE_HOSTS:
        return _youtube(segs, query)
    if host in YOUTU_BE_HOSTS:
        if len(segs) != 1:
            raise LinkError(ERR_YOUTUBE)
        return _youtube_video(segs[0])
    if host in KICK_HOSTS:
        return _kick(segs)
    raise LinkError(ERR_PLATFORM)
