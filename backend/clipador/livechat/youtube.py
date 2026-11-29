"""Leitura do chat ao vivo PÚBLICO do YouTube (só leitura, sem login e sem chave).

Faz o mesmo que a janela "Chat ao vivo" do próprio site: abre ``youtube.com/live_chat?v=<id>`` uma vez, pega o
código de continuação do modo "Chat ao vivo" (todas as mensagens, não só as "principais") e depois pergunta ao
endpoint interno ``youtubei/v1/live_chat/get_live_chat`` pelas mensagens novas, sempre esperando o intervalo que a
própria resposta pede (``timeoutMs``). Nunca manda mensagem, nunca usa conta, nunca guarda nome de ninguém.

O YouTube entrega o chat em lotes (a cada ~10 s). Para o detector de picos ver o chat como ele aconteceu (e não
"tudo de uma vez" a cada lote), cada mensagem é repassada no instante em que foi enviada + ``PLAYOUT_S``: o chat
anda com um atraso fixo, e quem calcula o relógio da live desconta esse atraso (livechat/service.py).

Qualquer falha (live sem chat, mudança do site, rede) vira o estado "error" com um aviso curto e uma nova tentativa
mais tarde; nada aqui derruba a gravação.

A URL base vem de ``CLIPADOR_YOUTUBE_CHAT_URL`` ("off" desliga; os testes usam um servidor falso).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

DEFAULT_URL = "https://www.youtube.com"
URL_ENV = "CLIPADOR_YOUTUBE_CHAT_URL"
# navegador comum: sem nada que identifique o usuário ou o programa
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/130.0.0.0 Safari/537.36")
FALLBACK_CLIENT_VERSION = "2.20261118.01.00"
PLAYOUT_S = 15.0  # atraso fixo do chat repassado (o YouTube manda lotes a cada ~10 s)
BACKOFF = (2.0, 5.0, 10.0, 30.0, 60.0, 120.0)
HEALTHY_S = 60.0
POLL_MIN_S, POLL_MAX_S = 1.0, 30.0
HTTP_TIMEOUT = 20.0
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def chat_base_url() -> str:
    return (os.environ.get(URL_ENV) or "").strip() or DEFAULT_URL


class YouTubeChatError(RuntimeError):
    """Falha com um motivo já em palavras para o painel."""


@dataclass
class ChatMessage:
    """Uma mensagem do chat do YouTube no formato que a sessão usa (o mesmo "jeitão" do IrcMessage da Twitch)."""

    text: str
    user_key: str  # id do canal de quem mandou: só serve para contar pessoas distintas (vira código curto)
    login: str  # nome exibido, minúsculo, sem "@": só para pular robôs (Nightbot etc.); nunca é gravado
    sent_ts: float | None  # hora UNIX em que o YouTube recebeu a mensagem
    id: str = ""


# ----------------------------------------------------------------------------- leitura das respostas
_INITIAL_RE = re.compile(r'(?:window\["ytInitialData"\]|var ytInitialData)\s*=\s*(\{.*?\})\s*;\s*</script>', re.S)
_VERSION_RE = re.compile(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([^"]+)"')
_CANONICAL_RE = re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})"')


def _runs_text(message: dict | None) -> str:
    """Texto de uma mensagem: os trechos de texto e os emojis (o caractere; emoji do canal vira o atalho)."""
    if not isinstance(message, dict):
        return ""
    if message.get("simpleText"):
        return str(message["simpleText"])
    out = []
    for run in message.get("runs") or []:
        if not isinstance(run, dict):
            continue
        if "text" in run:
            out.append(str(run["text"]))
        elif isinstance(run.get("emoji"), dict):
            emoji = run["emoji"]
            shortcuts = emoji.get("shortcuts") or []
            if emoji.get("isCustomEmoji") and shortcuts:
                out.append(" " + str(shortcuts[0]).strip(":").lstrip("_") + " ")
            else:
                out.append(str(emoji.get("emojiId") or (shortcuts[0] if shortcuts else "")))
    return "".join(out)


def _message_of(renderer: dict) -> ChatMessage | None:
    text = " ".join(_runs_text(renderer.get("message")).split())
    if not text:
        return None
    try:
        ts = int(renderer.get("timestampUsec") or 0) / 1_000_000 or None
    except (TypeError, ValueError):
        ts = None
    name = _runs_text(renderer.get("authorName")).strip().lstrip("@").lower()
    return ChatMessage(text=text, user_key=str(renderer.get("authorExternalChannelId") or name or "?"),
                       login=name, sent_ts=ts, id=str(renderer.get("id") or ""))


def parse_actions(actions: list | None) -> list[ChatMessage]:
    """Mensagens novas de uma lista de ações do chat (texto comum e Super Chat), na ordem em que foram enviadas."""
    out: list[ChatMessage] = []
    for action in actions or []:
        if not isinstance(action, dict):
            continue
        add = action.get("addChatItemAction")
        if not isinstance(add, dict):
            # resposta do "reload" às vezes embrulha as ações em replayChatItemAction
            replay = action.get("replayChatItemAction")
            if isinstance(replay, dict):
                out.extend(parse_actions(replay.get("actions")))
            continue
        item = add.get("item") or {}
        renderer = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if isinstance(renderer, dict):
            msg = _message_of(renderer)
            if msg is not None:
                out.append(msg)
    out.sort(key=lambda m: m.sent_ts or 0.0)
    return out


def _continuation_of(continuations: list | None) -> tuple[str, float] | None:
    """O próximo código e o intervalo pedido (s). None se o chat acabou (live encerrada ou chat desligado)."""
    for entry in continuations or []:
        if not isinstance(entry, dict):
            continue
        for kind in ("invalidationContinuationData", "timedContinuationData", "reloadContinuationData"):
            data = entry.get(kind)
            if isinstance(data, dict) and data.get("continuation"):
                try:
                    wait = float(data.get("timeoutMs") or 5000) / 1000.0
                except (TypeError, ValueError):
                    wait = 5.0
                return str(data["continuation"]), min(POLL_MAX_S, max(POLL_MIN_S, wait))
    return None


def parse_chat_response(payload: dict) -> tuple[list[ChatMessage], str | None, float]:
    """Resposta do get_live_chat: (mensagens, próximo código ou None se o chat acabou, espera pedida em s)."""
    live = ((payload or {}).get("continuationContents") or {}).get("liveChatContinuation")
    if not isinstance(live, dict):
        return [], None, POLL_MAX_S
    nxt = _continuation_of(live.get("continuations"))
    messages = parse_actions(live.get("actions"))
    if nxt is None:
        return messages, None, POLL_MAX_S
    return messages, nxt[0], nxt[1]


def parse_chat_page(html: str) -> tuple[str, str]:
    """Página ``live_chat``: (código inicial do modo "Chat ao vivo", versão do cliente web).

    Prefere o último item do seletor (todas as mensagens); sem seletor, usa a continuação da própria página."""
    m = _INITIAL_RE.search(html or "")
    if not m:
        raise YouTubeChatError("Não achei o chat desta live no YouTube.")
    try:
        data = json.loads(m.group(1))
    except ValueError as exc:
        raise YouTubeChatError("O YouTube mudou a página do chat; não consegui ler.") from exc
    renderer = (data.get("contents") or {}).get("liveChatRenderer")
    if not isinstance(renderer, dict):
        raise YouTubeChatError("Esta live não tem chat ao vivo aberto (ou já terminou).")
    version = _VERSION_RE.search(html)
    client_version = version.group(1) if version else FALLBACK_CLIENT_VERSION
    try:
        items = renderer["header"]["liveChatHeaderRenderer"]["viewSelector"]["sortFilterSubMenuRenderer"][
            "subMenuItems"]
        cont = items[-1]["continuation"]["reloadContinuationData"]["continuation"]
        if cont:
            return str(cont), client_version
    except (KeyError, IndexError, TypeError):
        pass
    nxt = _continuation_of(renderer.get("continuations"))
    if nxt is None:
        raise YouTubeChatError("Esta live não tem chat ao vivo aberto (ou já terminou).")
    return nxt[0], client_version


def parse_live_page(html: str) -> str:
    """Página ``@canal/live``: o id do vídeo ao vivo (pelo link canônico)."""
    m = _CANONICAL_RE.search(html or "")
    if not m:
        raise YouTubeChatError("O canal não está ao vivo agora no YouTube.")
    return m.group(1)


# ----------------------------------------------------------------------------- conexão
class YouTubeChat:
    """Um chat, uma live. Mesma forma do TwitchChat: `run()` só termina se for cancelada.

    `target`: id do vídeo (11 caracteres), ``@canal`` ou ``channel/UC...`` (a página "ao vivo" do canal).
    - `on_message(msg)`: cada mensagem (ChatMessage), já no ritmo em que foi enviada (+ PLAYOUT_S).
    - `on_status(status, error)`: "connecting", "live" ou "error" (com o motivo, enquanto espera tentar de novo).
    - `on_gap()`: o chat parou de chegar (o detector não conta o tempo sem chat)."""

    def __init__(self, target: str, *, base_url: str | None = None,
                 on_message: Callable[[ChatMessage], Awaitable[None] | None],
                 on_status: Callable[[str, str], Awaitable[None] | None] | None = None,
                 on_gap: Callable[[], None] | None = None,
                 backoff: tuple[float, ...] = BACKOFF, healthy_s: float = HEALTHY_S, playout_s: float = PLAYOUT_S,
                 transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.time):
        self.target = str(target or "").strip().strip("/")
        self.base_url = (base_url or chat_base_url()).rstrip("/")
        self.on_message, self.on_status, self.on_gap = on_message, on_status, on_gap
        self.backoff, self.healthy_s, self.playout_s = tuple(backoff), float(healthy_s), float(playout_s)
        self.transport, self.clock = transport, clock
        self.connections = 0
        self.polls = 0
        self.received = 0
        self._start_ts = clock() - 2.0  # mensagens anteriores ao início (o histórico que a página traz) ficam de fora
        self._last_ts = self._start_ts
        self._seen: deque[str] = deque(maxlen=2000)
        self._seen_set: set[str] = set()

    async def _call(self, cb, *args) -> None:
        try:
            got = cb(*args)
            if asyncio.iscoroutine(got):
                await got
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  (aviso que não gravou nunca derruba o chat)
            log.exception("falha no retorno do chat do YouTube (%s)", self.target)

    async def _emit(self, status: str, error: str = "") -> None:
        if self.on_status is not None:
            await self._call(self.on_status, status, error)

    async def run(self) -> None:
        failures = 0
        while True:
            await self._emit("connecting")
            started = time.monotonic()
            try:
                reason = await self._session()
            except asyncio.CancelledError:
                raise
            except YouTubeChatError as exc:
                reason = str(exc)
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                reason = ("O YouTube pediu para ir mais devagar." if code == 429
                          else f"O YouTube recusou a leitura do chat (código {code}).")
                if code == 429:
                    failures = max(failures, len(self.backoff) - 2)
            except (httpx.HTTPError, OSError, asyncio.TimeoutError):
                reason = "Sem conexão com o chat do YouTube."
            except Exception:  # noqa: BLE001  (o chat nunca derruba a gravação)
                log.exception("falha inesperada no chat do YouTube (%s)", self.target)
                reason = "O YouTube mudou o chat; não consegui ler."
            if self.on_gap is not None:
                self.on_gap()
            if time.monotonic() - started >= self.healthy_s:
                failures = 0
            wait = self.backoff[min(failures, len(self.backoff) - 1)] if self.backoff else 5.0
            failures += 1
            log.info("chat do YouTube (%s) parou: %s; nova tentativa em %.0f s", self.target, reason, wait)
            await self._emit("error", f"{reason} Tentando de novo em {wait:.0f} s.")
            await asyncio.sleep(wait)

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, transport=self.transport, timeout=HTTP_TIMEOUT,
                                 follow_redirects=True,
                                 headers={"User-Agent": USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9"})

    async def _video_id(self, client: httpx.AsyncClient) -> str:
        if VIDEO_ID_RE.match(self.target):
            return self.target
        if not self.target:
            raise YouTubeChatError("Falta o link da live do YouTube.")
        page = self.target if self.target.endswith("/live") else f"{self.target}/live"
        resp = await client.get("/" + page.lstrip("/"))
        resp.raise_for_status()
        return parse_live_page(resp.text)

    async def _session(self) -> str:
        """Abre o chat e lê até ele acabar. Devolve o motivo da saída (ou levanta a falha)."""
        async with self._client() as client:
            video_id = await self._video_id(client)
            resp = await client.get("/live_chat", params={"v": video_id, "is_popout": "1"})
            resp.raise_for_status()
            continuation, version = parse_chat_page(resp.text)
            self.connections += 1
            context = {"client": {"clientName": "WEB", "clientVersion": version, "hl": "pt", "gl": "BR"}}
            queue: asyncio.Queue[ChatMessage | None] = asyncio.Queue()
            player = asyncio.create_task(self._player(queue))
            try:
                first = True
                while True:
                    if player.done():
                        player.result()  # repassa a falha do repasse (não deveria acontecer)
                    resp = await client.post("/youtubei/v1/live_chat/get_live_chat", params={"prettyPrint": "false"},
                                             json={"context": context, "continuation": continuation})
                    resp.raise_for_status()
                    try:
                        payload = resp.json()
                    except ValueError as exc:
                        raise YouTubeChatError("O YouTube mudou o chat; não consegui ler.") from exc
                    messages, nxt, wait = parse_chat_response(payload)
                    self.polls += 1
                    if first:
                        first = False
                        await self._emit("live")
                    for msg in messages:
                        if self._fresh(msg):
                            queue.put_nowait(msg)
                    if nxt is None:
                        return "A live terminou ou o chat foi desligado."
                    continuation = nxt
                    await asyncio.sleep(wait)
            finally:
                player.cancel()
                await asyncio.gather(player, return_exceptions=True)

    def _fresh(self, msg: ChatMessage) -> bool:
        """Só mensagens novas: sem repetição e sem o histórico de antes de começar a ler."""
        if msg.id:
            if msg.id in self._seen_set:
                return False
            if len(self._seen) == self._seen.maxlen:
                self._seen_set.discard(self._seen[0])
            self._seen.append(msg.id)
            self._seen_set.add(msg.id)
        if msg.sent_ts is not None:
            if msg.sent_ts < self._start_ts or msg.sent_ts < self._last_ts - 30.0:
                return False  # histórico de antes de começar, ou bem mais velha que a última vista
            self._last_ts = max(self._last_ts, msg.sent_ts)
        return True

    async def _player(self, queue: asyncio.Queue) -> None:
        """Repassa cada mensagem no instante em que foi enviada + PLAYOUT_S (a que chegou atrasada vai na hora)."""
        while True:
            msg = await queue.get()
            if msg is None:
                return
            if msg.sent_ts is not None:
                delay = msg.sent_ts + self.playout_s - self.clock()
                if delay > 0:
                    await asyncio.sleep(min(delay, self.playout_s + 5.0))  # relógio do PC atrasado: no máximo +5 s
            self.received += 1
            await self._call(self.on_message, msg)
