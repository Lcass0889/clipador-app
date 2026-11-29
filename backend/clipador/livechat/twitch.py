"""Leitura anônima do chat da Twitch pelo IRC sobre WebSocket (só leitura).

Entra como ``justinfan<5 dígitos>`` (o modo anônimo do próprio chat da Twitch, sem conta e sem chave), pede as
tags, entra no canal e só escuta: responde PING com PONG e, em RECONNECT ou queda, conecta de novo com espera
crescente. Nunca manda mensagem ao canal.

A URL do servidor vem de ``CLIPADOR_TWITCH_IRC_URL`` (os testes usam um servidor falso local).
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from collections.abc import Awaitable, Callable

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from .irc import IrcMessage, parse_frame

log = logging.getLogger(__name__)

DEFAULT_URL = "wss://irc-ws.chat.twitch.tv:443"
URL_ENV = "CLIPADOR_TWITCH_IRC_URL"
BACKOFF = (1.0, 2.0, 5.0, 10.0, 30.0, 60.0)  # espera antes de cada nova tentativa seguida
HEALTHY_S = 60.0  # conexão que durou isto zera a espera
IDLE_S = 360.0  # a Twitch manda PING a cada ~5 min: mais que isto calado, a conexão morreu
OPEN_TIMEOUT = 15.0

# avisos da Twitch que não adianta tentar de novo
FATAL_NOTICES = {
    "msg_channel_suspended": "O canal da Twitch não existe ou está suspenso.",
    "msg_banned": "Este computador está bloqueado no chat deste canal.",
    "tos_ban": "O canal da Twitch está suspenso.",
}


def irc_url() -> str:
    """URL do chat. "off" desliga o chat ao vivo (os testes usam isso para nunca abrir rede)."""
    return (os.environ.get(URL_ENV) or "").strip() or DEFAULT_URL


def anonymous_nick() -> str:
    return f"justinfan{random.randint(10000, 99999)}"


class FatalChatError(RuntimeError):
    """O canal recusou a leitura (suspenso, inexistente): não adianta reconectar."""


class TwitchChat:
    """Uma conexão, um canal. `run()` só termina se o canal recusar (FatalChatError) ou se for cancelada.

    - `on_message(msg)`: cada PRIVMSG do canal.
    - `on_status(status, error)`: "connecting", "live" ou "error" (com o motivo, enquanto espera reconectar).
    - `on_gap()`: a conexão caiu (o detector não conta o tempo sem chat)."""

    def __init__(self, channel: str, *, url: str | None = None,
                 on_message: Callable[[IrcMessage], Awaitable[None] | None],
                 on_status: Callable[[str, str], Awaitable[None] | None] | None = None,
                 on_gap: Callable[[], None] | None = None,
                 backoff: tuple[float, ...] = BACKOFF, healthy_s: float = HEALTHY_S, idle_s: float = IDLE_S):
        self.channel = channel.lower().lstrip("#")
        self.url = url or irc_url()
        self.on_message, self.on_status, self.on_gap = on_message, on_status, on_gap
        self.backoff, self.healthy_s, self.idle_s = tuple(backoff), float(healthy_s), float(idle_s)
        self.connections = 0  # quantas vezes conectou (os testes conferem a reconexão)
        self.nick = anonymous_nick()

    async def _emit(self, status: str, error: str = "") -> None:
        """Avisa a mudança de estado. Uma falha ao gravar o aviso (banco ocupado) nunca derruba a conexão (M7)."""
        if self.on_status is None:
            return
        try:
            got = self.on_status(status, error)
            if asyncio.iscoroutine(got):
                await got
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("falha ao gravar o estado do chat da Twitch (#%s)", self.channel)

    async def run(self) -> None:
        failures = 0
        while True:
            await self._emit("connecting")
            started = time.monotonic()
            reason = ""
            try:
                reason = await self._session()
            except FatalChatError:
                raise
            except asyncio.CancelledError:
                raise
            except (OSError, ConnectionClosed, InvalidHandshake, InvalidURI, asyncio.TimeoutError) as exc:
                reason = _describe(exc)
            except Exception as exc:  # noqa: BLE001  (o chat nunca derruba a gravação)
                log.exception("falha inesperada no chat da Twitch")
                reason = _describe(exc)
            if self.on_gap is not None:
                self.on_gap()
            if time.monotonic() - started >= self.healthy_s:
                failures = 0
            wait = self.backoff[min(failures, len(self.backoff) - 1)] if self.backoff else 1.0
            failures += 1
            log.info("chat da Twitch (#%s) desconectado: %s; nova tentativa em %.0f s", self.channel, reason, wait)
            await self._emit("error", f"{reason} Tentando de novo em {_secs(wait)}.")
            await asyncio.sleep(wait)

    async def _session(self) -> str:
        """Uma conexão: entra no canal e lê até cair. Devolve o motivo da saída."""
        async with connect(self.url, open_timeout=OPEN_TIMEOUT, ping_interval=30, ping_timeout=30,
                           max_size=2 ** 20, close_timeout=2) as ws:
            self.connections += 1
            self.nick = anonymous_nick()
            # só leitura: estes são os únicos comandos enviados (mais o PONG)
            await ws.send("CAP REQ :twitch.tv/tags twitch.tv/commands")
            await ws.send(f"NICK {self.nick}")
            await ws.send(f"JOIN #{self.channel}")
            while True:
                frame = await asyncio.wait_for(ws.recv(), timeout=self.idle_s)
                if isinstance(frame, bytes):
                    frame = frame.decode("utf-8", errors="replace")
                for msg in parse_frame(frame):
                    cmd = msg.command
                    if cmd == "PING":
                        await ws.send("PONG :" + (msg.params[-1] if msg.params else "tmi.twitch.tv"))
                    elif cmd == "RECONNECT":
                        return "A Twitch pediu para reconectar."
                    elif cmd == "PRIVMSG":
                        if msg.channel == self.channel:
                            got = self.on_message(msg)
                            if asyncio.iscoroutine(got):
                                await got
                    elif cmd in ("ROOMSTATE", "366") or (cmd == "JOIN" and msg.login == self.nick):
                        await self._emit("live")
                    elif cmd == "NOTICE":
                        msg_id = msg.tags.get("msg-id", "")
                        if msg_id in FATAL_NOTICES:
                            raise FatalChatError(FATAL_NOTICES[msg_id])
                        log.info("aviso do chat da Twitch (#%s): %s %s", self.channel, msg_id, msg.text[:200])


def _secs(wait: float) -> str:
    return f"{wait:.0f} s" if wait >= 1 else "instantes"


def _describe(exc: BaseException) -> str:
    if isinstance(exc, asyncio.TimeoutError):
        return "O chat da Twitch parou de responder."
    if isinstance(exc, ConnectionClosed):
        return "A conexão com o chat da Twitch caiu."
    if isinstance(exc, (InvalidHandshake, InvalidURI)):
        return "O servidor do chat da Twitch recusou a conexão."
    if isinstance(exc, OSError):
        return "Sem conexão com o chat da Twitch."
    return "Falha no chat da Twitch."
