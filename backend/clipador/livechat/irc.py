"""Linhas do IRC da Twitch (com as tags do IRCv3) em objetos simples.

Formato: ``@tag=valor;tag2=valor :prefixo COMANDO param1 param2 :texto final``. Só o necessário para ler o chat:
PRIVMSG (mensagens), PING, RECONNECT, NOTICE, JOIN, ROOMSTATE e os números do servidor.
"""

from __future__ import annotations

from dataclasses import dataclass, field

_TAG_ESCAPES = {":": ";", "s": " ", "\\": "\\", "r": "\r", "n": "\n"}


def _unescape(value: str) -> str:
    if "\\" not in value:
        return value
    out, i = [], 0
    while i < len(value):
        c = value[i]
        if c == "\\" and i + 1 < len(value):
            out.append(_TAG_ESCAPES.get(value[i + 1], value[i + 1]))
            i += 2
            continue
        if c != "\\":  # barra solta no fim: some
            out.append(c)
        i += 1
    return "".join(out)


@dataclass
class IrcMessage:
    command: str
    params: list[str] = field(default_factory=list)
    tags: dict[str, str] = field(default_factory=dict)
    prefix: str = ""

    @property
    def text(self) -> str:
        """Texto da mensagem (o último parâmetro). Ação "/me" sai sem o envelope do CTCP."""
        body = self.params[-1] if self.params else ""
        if body.startswith("\x01ACTION ") and body.endswith("\x01"):
            body = body[8:-1]
        return body

    @property
    def channel(self) -> str:
        return self.params[0].lstrip("#").lower() if self.params and self.params[0].startswith("#") else ""

    @property
    def login(self) -> str:
        """Login de quem mandou (do prefixo ``login!login@login.tmi.twitch.tv``)."""
        nick = self.prefix.split("!", 1)[0]
        return nick.lower() if "!" in self.prefix or "@" in self.prefix else ""

    @property
    def user_key(self) -> str:
        """Identificador de quem mandou, para contar pessoas distintas (o id numérico quando vem nas tags)."""
        return self.tags.get("user-id") or self.login

    @property
    def sent_ts(self) -> float | None:
        """Hora em que a Twitch recebeu a mensagem (segundos UNIX), da tag ``tmi-sent-ts``."""
        raw = self.tags.get("tmi-sent-ts")
        try:
            return int(raw) / 1000.0 if raw else None
        except ValueError:
            return None


def parse_line(line: str) -> IrcMessage | None:
    """Uma linha do IRC; None para linha vazia ou sem comando."""
    line = line.rstrip("\r\n")
    if not line.strip():
        return None
    tags: dict[str, str] = {}
    rest = line
    if rest.startswith("@"):
        raw_tags, _, rest = rest[1:].partition(" ")
        for item in raw_tags.split(";"):
            if not item:
                continue
            key, _, value = item.partition("=")
            tags[key] = _unescape(value)
        rest = rest.lstrip(" ")
    prefix = ""
    if rest.startswith(":"):
        prefix, _, rest = rest[1:].partition(" ")
        rest = rest.lstrip(" ")
    trailing = None
    if " :" in rest:
        rest, trailing = rest.split(" :", 1)
    elif rest.startswith(":"):
        rest, trailing = "", rest[1:]
    parts = rest.split()
    if not parts:
        return None
    params = parts[1:]
    if trailing is not None:
        params.append(trailing)
    return IrcMessage(command=parts[0].upper(), params=params, tags=tags, prefix=prefix)


def parse_frame(frame: str) -> list[IrcMessage]:
    """Um quadro do WebSocket pode trazer várias linhas separadas por CRLF."""
    out = []
    for line in frame.split("\n"):
        msg = parse_line(line)
        if msg is not None:
            out.append(msg)
    return out
