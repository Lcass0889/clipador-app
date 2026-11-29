"""Cliente minimo da YouTube Data API v3 para pesquisa de referencias (somente dados publicos).

Regras seguidas (Politicas para Desenvolvedores dos Servicos de API do YouTube):
- nenhum arquivo de video e baixado; so metadados e estatisticas publicas;
- os dados guardados sao atualizados ou apagados em ate 30 dias;
- cada referencia mantem o link para o YouTube, que e mostrado como a fonte.
O consumo de cota e registrado e limitado localmente.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

from ..ai.llm import record_usage, usage_since
from ..config import get_settings

API = "https://www.googleapis.com/youtube/v3"
SHORT_MAX_SECONDS = 180  # desde 15/10/2024, videos verticais de ate 3 min sao classificados como Shorts


class ResearchError(RuntimeError):
    pass


class QuotaExceeded(ResearchError):
    pass


def parse_duration(iso: str) -> float:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0.0
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return float(d * 86400 + h * 3600 + mi * 60 + s)


def parse_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, AttributeError):
        return None


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class YouTubeData:
    def __init__(self, api_key: str | None = None, client: httpx.Client | None = None):
        self.key = api_key if api_key is not None else get_settings().youtube_api_key
        if not self.key:
            raise ResearchError("Chave da YouTube Data API não configurada (CLIPADOR_YOUTUBE_API_KEY).")
        self.http = client or httpx.Client(timeout=30)

    # ------------------------------------------------------------------ cota
    def _check_quota(self, kind: str) -> None:
        s = get_settings()
        if kind == "search":
            used = usage_since("youtube_search_calls", 24)
            if used >= s.youtube_search_daily_calls:
                raise QuotaExceeded("Limite diário de pesquisas na API do YouTube atingido (controle local).")
        else:
            used = usage_since("youtube_units", 24)
            if used >= max(0, s.youtube_daily_quota - s.youtube_quota_reserve):
                raise QuotaExceeded("Limite diário de cota da API do YouTube atingido (controle local).")

    def _get(self, path: str, params: dict, kind: str) -> dict:
        self._check_quota(kind)
        try:
            r = self.http.get(f"{API}/{path}", params={**params, "key": self.key})
        except httpx.HTTPError as exc:
            raise ResearchError(f"Falha de conexão com a API do YouTube: {exc}") from exc
        record_usage("youtube_search_calls" if kind == "search" else "youtube_units", "youtube", 1, "chamadas",
                     detail={"endpoint": path})
        if r.status_code == 403:
            reason = ""
            try:
                reason = r.json()["error"]["errors"][0].get("reason", "")
            except (ValueError, KeyError, IndexError):
                pass
            if "quota" in reason.lower() or "rateLimit" in reason:
                raise QuotaExceeded("A cota da API do YouTube acabou por hoje (reinicia à meia-noite do Pacífico).")
            raise ResearchError(f"A API do YouTube recusou a chamada ({reason or 'acesso negado'}). "
                                "Verifique se a YouTube Data API v3 está ativada no projeto do Google Cloud.")
        if r.status_code == 400:
            raise ResearchError("Chave da API do YouTube inválida ou parâmetros recusados.")
        if r.status_code >= 400:
            raise ResearchError(f"Erro {r.status_code} da API do YouTube.")
        return r.json()

    # ------------------------------------------------------------------ chamadas
    def search(self, q: str, *, order: str = "viewCount", published_after: datetime | None = None,
               language: str = "", region: str = "", max_results: int = 50) -> list[str]:
        params = {"part": "id", "q": q, "type": "video", "videoDuration": "short", "order": order,
                  "maxResults": min(50, max_results), "videoCategoryId": "20", "safeSearch": "moderate"}
        if published_after:
            params["publishedAfter"] = published_after.strftime("%Y-%m-%dT%H:%M:%SZ")
        if language:
            params["relevanceLanguage"] = language
        if region:
            params["regionCode"] = region
        data = self._get("search", params, "search")
        return [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]

    def videos(self, ids: list[str]) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(ids), 50):
            data = self._get("videos", {"part": "snippet,statistics,contentDetails",
                                        "id": ",".join(ids[i:i + 50]), "maxResults": 50}, "units")
            for it in data.get("items", []):
                sn, st = it.get("snippet", {}), it.get("statistics", {})
                thumbs = sn.get("thumbnails", {})
                thumb = (thumbs.get("maxres") or thumbs.get("standard") or thumbs.get("high")
                         or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
                out.append({
                    "id": it["id"], "title": sn.get("title", ""), "description": sn.get("description", ""),
                    "tags": sn.get("tags", [])[:30], "channel_id": sn.get("channelId", ""),
                    "channel_title": sn.get("channelTitle", ""),
                    "published_at": parse_time(sn.get("publishedAt", "")),
                    "language": (sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "")[:2],
                    "duration": parse_duration(it.get("contentDetails", {}).get("duration", "")),
                    "views": _int(st.get("viewCount")), "likes": _int(st.get("likeCount")),
                    "comments": _int(st.get("commentCount")), "thumbnail": thumb,
                })
        return out

    def channels(self, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        uniq = list(dict.fromkeys(i for i in ids if i))
        for i in range(0, len(uniq), 50):
            data = self._get("channels", {"part": "statistics,contentDetails", "id": ",".join(uniq[i:i + 50]),
                                          "maxResults": 50}, "units")
            for it in data.get("items", []):
                st = it.get("statistics", {})
                out[it["id"]] = {
                    "subs": None if st.get("hiddenSubscriberCount") else _int(st.get("subscriberCount")),
                    "uploads": it.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads", ""),
                }
        return out

    def recent_upload_ids(self, uploads_playlist: str, limit: int = 30) -> list[str]:
        if not uploads_playlist:
            return []
        data = self._get("playlistItems", {"part": "contentDetails", "playlistId": uploads_playlist,
                                           "maxResults": min(50, limit)}, "units")
        return [it["contentDetails"]["videoId"] for it in data.get("items", [])
                if it.get("contentDetails", {}).get("videoId")]
