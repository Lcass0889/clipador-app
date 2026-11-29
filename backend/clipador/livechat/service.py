"""Chat ao vivo por sessão de gravação: liga, grava, detecta picos e sugere momentos.

- Começa quando a gravação começa (criada ou retomada) com canal e chat ligado; para quando ela termina
  (encerrada, interrompida ou excluída). Os pontos de extensão ficam em live.py (SESSION_LISTENERS).
- Uma thread com um loop asyncio próprio cuida de todas as conexões (na prática, uma: uma gravação por vez).
- Cada mensagem vai para ``lives/<id>/chat.jsonl`` como ``{t, text, u}``: `t` no relógio da live (a hora em que
  chegou menos o instante 0 da gravação, ``clock_anchor``), `u` um código curto do usuário que só serve para contar
  pessoas distintas (muda a cada conexão do motor; o login nunca é gravado).
- Pico do chat vira SUGESTÃO (``add_mark(source="chat", status="suggested")``): só vira corte se aceita.
- Ao fechar uma parte, a fatia do chat dela vai para o ``chat.json`` do vídeo, e a seleção a usa como usa o chat
  exportado.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import object_session

from .. import live
from ..chat import MAX_TEXT, chat_summary, save_chat
from ..db import session_scope
from ..models import LiveSession, Project, Video
from .detector import BOTS, LIVE_LAG_S, ChatDetector, Suggestion
from .irc import IrcMessage
from .twitch import BACKOFF, FatalChatError, TwitchChat, irc_url
from . import youtube

log = logging.getLogger(__name__)

CHAT_FILE = "chat.jsonl"
STATS_EVERY = 10.0  # contadores e relógio da sessão conferidos a cada 10 s
FORMAT = "Twitch ao vivo"
REASONS = {"risada": "O chat explodiu de rir", "hype": "O chat ficou em choque", "pico": "O chat disparou",
           "clip": "O chat pediu clip"}
GROW_MAX_S = 45.0  # a sugestão anterior só é levada até um pico que veio no máximo 45 s depois dela


def _ts(dt: datetime | None) -> float | None:
    return dt.replace(tzinfo=timezone.utc).timestamp() if dt is not None else None


def chat_path(session_id: int) -> Path:
    return live.session_dir(session_id) / CHAT_FILE


def read_chat(session_id: int) -> list[dict]:
    """Linhas do chat gravado da sessão (as ilegíveis são puladas)."""
    path = chat_path(session_id)
    if not path.is_file():
        return []
    out = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                item = json.loads(line)
                out.append({"t": float(item["t"]), "text": str(item.get("text") or ""), "u": str(item.get("u") or "")})
            except (ValueError, KeyError, TypeError):
                continue
    return out


def _set_chat(session_id: int, **values) -> bool:
    """Atualiza o resumo do chat na sessão (status, contadores, erro). False se a sessão não existe mais."""
    def apply(row: LiveSession) -> None:
        if row.chat:
            row.chat = {**row.chat, **values}

    return live._update_session(session_id, apply)


# ----------------------------------------------------------------------------- uma sessão
class SessionChat:
    """O chat de uma gravação: conexão, arquivo, detector e sugestões. Roda no loop da thread do chat."""

    def __init__(self, session_id: int, channel: str, *, url: str,
                 stamp: Callable[[IrcMessage | None], float | None], backoff: tuple[float, ...],
                 platform: str = "twitch"):
        self.session_id, self.channel, self.url = int(session_id), channel, url
        self.platform = "youtube" if platform == "youtube" else "twitch"
        self.stamp, self.backoff = stamp, backoff
        if self.platform == "youtube":
            # o leitor do YouTube repassa cada mensagem PLAYOUT_S depois de enviada: o relógio desconta esse atraso
            self.stamp = _shifted(stamp, youtube.PLAYOUT_S)
        self.detector = ChatDetector()
        self.salt = secrets.token_bytes(16)
        self.anchor: float | None = None
        self.messages = 0
        self.suggestions = 0
        self.status = "off"
        self.client: TwitchChat | youtube.YouTubeChat | None = None
        self.done = threading.Event()
        self._stop: asyncio.Event | None = None
        self._buffer: list[dict] = []
        self._pending: set[asyncio.Task] = set()

    # ------------------------------------------------------------------------- relógio e dados
    def _load(self) -> bool:
        """Lê a sessão: relógio, contadores e a última sugestão do chat. False se não deve rodar."""
        with session_scope() as db:
            row = db.get(LiveSession, self.session_id)
            if row is None or row.status not in live.LIVE_ACTIVE or not (row.chat or {}).get("enabled"):
                return False
            self.anchor = _ts(row.clock_anchor) or _ts(row.started_at) or time.time()
            self.messages = int((row.chat or {}).get("messages") or 0)
            self.suggestions = int((row.chat or {}).get("suggestions") or 0)
            chat_marks = [float(m["t"]) for m in (row.marks or []) if m.get("source") == "chat"]
        self._warm_up(max(chat_marks) if chat_marks else None)
        return True

    def _warm_up(self, last_suggestion: float | None) -> None:
        """Gravação retomada: os últimos 5 min já gravados dão o "normal" do chat, sem sugerir nada de novo."""
        lines = read_chat(self.session_id)
        if lines:
            now = (time.time() - self.anchor) if self.anchor else lines[-1]["t"]
            for item in lines:
                if item["t"] >= now - 330:
                    self.detector.add(item["t"], item["text"], item["u"])
            self.detector.gap()
        self.detector.last_fire = last_suggestion

    def _refresh(self) -> bool:
        """Relógio mais preciso (o heartbeat melhora a estimativa) e se a sessão ainda grava."""
        with session_scope() as db:
            row = db.get(LiveSession, self.session_id)
            if row is None or row.status not in live.LIVE_ACTIVE or not (row.chat or {}).get("enabled"):
                return False
            anchor = _ts(row.clock_anchor)
        if anchor is not None:
            self.anchor = anchor
        return True

    def _still_recording(self) -> bool:
        try:
            return self._refresh()
        except Exception:  # noqa: BLE001  (banco ocupado: na dúvida, tenta religar)
            log.exception("não consegui conferir a gravação %s; religo o chat", self.session_id)
            return True

    def live_time(self, msg: IrcMessage | None) -> float | None:
        unix = self.stamp(msg)
        if unix is None or self.anchor is None:
            return None
        return unix - self.anchor

    def user_code(self, key: str) -> str:
        return hashlib.blake2s(key.encode("utf-8"), key=self.salt, digest_size=4).hexdigest()

    # ------------------------------------------------------------------------- eventos da conexão
    async def on_message(self, msg: IrcMessage) -> None:
        if msg.login in BOTS:
            return
        t = self.live_time(msg)
        if t is None or t < -1.0:
            return  # mensagem de antes do início da gravação
        t = max(0.0, t)
        text = " ".join(msg.text.split())[:MAX_TEXT]
        if not text:
            return
        user = self.user_code(msg.user_key or "?")
        self._buffer.append({"t": round(t, 2), "text": text, "u": user})
        self.messages += 1
        for s in self.detector.add(t, text, user):
            self._spawn(self._suggest(s))

    async def on_status(self, status: str, error: str = "") -> None:
        if status == self.status and status != "error":
            return
        self.status = status
        values = {"status": status, "messages": self.messages, "suggestions": self.suggestions}
        if status == "live":
            values["error"] = ""
        elif status == "error":
            values["error"] = error
        await asyncio.to_thread(_set_chat, self.session_id, **values)

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _suggest(self, s: Suggestion) -> None:
        ok = await asyncio.to_thread(self._add_suggestion, s)
        if ok == "new":
            self.suggestions += 1
            await asyncio.to_thread(_set_chat, self.session_id, suggestions=self.suggestions,
                                    messages=self.messages)

    def _add_suggestion(self, s: Suggestion) -> str:
        """Grava a sugestão na sessão. O motivo (em palavras) fica em `reason`, para o painel mostrar.

        Devolve "new" (sugestão nova), "grew" (a anterior, ainda pendente, foi levada até o pico maior) ou "" (nada).
        Pico maior dentro da carência (`upgrade_of`): a sugestão anterior ainda pendente passa a cobrir os dois; se
        ela já foi aceita ou recusada, o pico maior vira outra sugestão (o surto só parecido, `extend_only`, não)."""
        try:
            with session_scope() as db:
                row = db.get(LiveSession, self.session_id)
                if row is None:
                    return ""
                if s.upgrade_of is not None:
                    if self._grow(row, s):
                        log.info("chat ao vivo da gravação %s levou a sugestão até %s (%s, nota %.1f)",
                                 self.session_id, live.clock(s.t), s.reason, s.score)
                        return "grew"
                    if s.extend_only:
                        return ""
                got = live.add_mark(db, row, s.t, source="chat", status="suggested", score=s.score,
                                    client_id=f"chat-{self.session_id}-{int(round(s.t * 10))}")
                if got["duplicate"]:
                    return ""
                n = got["mark"]["n"]
                marks = [dict(m) for m in (row.marks or [])]
                for m in marks:
                    if int(m.get("n") or 0) == n:
                        m["reason"] = f"{REASONS.get(s.reason, REASONS['pico'])}: {s.msgs} mensagens de " \
                                      f"{s.users} pessoas em 10 s"
                row.marks = marks
            log.info("chat ao vivo da gravação %s sugeriu o momento %s (%s, nota %.1f)", self.session_id,
                     live.clock(s.t), s.reason, s.score)
            return "new"
        except live.LiveConflict:
            return ""  # a gravação acabou enquanto o chat fervia
        except Exception:  # noqa: BLE001
            log.exception("falha ao gravar a sugestão do chat da gravação %s", self.session_id)
            return ""

    def _grow(self, row: LiveSession, s: Suggestion) -> bool:
        """Leva a sugestão anterior (ainda pendente) até o pico novo: o instante passa a ser o do pico maior e o
        "antes" cresce para continuar cobrindo o primeiro. False se não há anterior pendente ou ficaria longa demais."""
        live._lock(object_session(row), row)  # a mesma reserva de escrita da marca comum (add_mark)
        marks = [dict(m) for m in (row.marks or [])]
        prev = next((m for m in reversed(marks) if m.get("source") == "chat"
                     and abs(float(m.get("t") or 0) - float(s.upgrade_of)) < 0.06), None)
        if prev is None or live.mark_status(prev) != "suggested" or row.status not in live.LIVE_ACTIVE:
            return False
        delta = float(s.t) - float(prev["t"])
        if delta < 0 or delta > GROW_MAX_S:
            return False
        before = live._clamp(prev.get("before"), live.MARK_BEFORE, live.BEFORE_LIMITS)
        prev.update(t=round(float(s.t), 2), before=round(min(live.BEFORE_LIMITS[1], before + delta), 2),
                    score=round(max(float(prev.get("score") or 0), float(s.score)), 3),
                    rev=int(prev.get("rev") or 0) + 1)
        if not s.extend_only:
            prev["reason"] = f"{REASONS.get(s.reason, REASONS['pico'])}: {s.msgs} mensagens de {s.users} pessoas " \
                             f"em 10 s"
        prev.pop("ts", None)
        for i, m in enumerate(marks):
            if m.get("n") == prev.get("n"):
                marks[i] = prev
        row.marks = marks
        return True

    # ------------------------------------------------------------------------- arquivo
    def _take(self) -> list[dict]:
        """Esvazia o buffer (sempre no loop do chat: as mensagens novas entram num buffer novo)."""
        lines, self._buffer = self._buffer, []
        return lines

    def _write(self, lines: list[dict]) -> bool:
        """Acrescenta as linhas ao chat.jsonl. False se não deu para gravar agora (tenta de novo depois)."""
        if not lines:
            return True
        path = chat_path(self.session_id)
        if not path.parent.is_dir():
            return True  # gravação excluída: nada a guardar
        try:
            with path.open("a", encoding="utf-8") as fh:  # abre e fecha a cada vez: nunca prende o arquivo
                fh.write("".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n" for x in lines))
        except OSError:
            log.info("não consegui gravar o chat da gravação %s agora; tento de novo", self.session_id)
            return False
        return True

    # ------------------------------------------------------------------------- ciclo
    def request_stop(self) -> None:
        if self._stop is not None:
            self._stop.set()

    async def _ticker(self) -> None:
        last_stats = time.monotonic()
        while True:
            await asyncio.sleep(1.0)
            t = self.live_time(None)
            if t is not None:
                for s in self.detector.flush(t):
                    self._spawn(self._suggest(s))
            lines = self._take()
            if not await asyncio.to_thread(self._write, lines):
                self._buffer = lines + self._buffer
            if time.monotonic() - last_stats >= STATS_EVERY:
                last_stats = time.monotonic()
                try:
                    if not await asyncio.to_thread(self._refresh):
                        self.request_stop()  # a gravação terminou por outro caminho (ex.: worker em outro processo)
                        return
                    await asyncio.to_thread(_set_chat, self.session_id, messages=self.messages,
                                            suggestions=self.suggestions)
                except Exception:  # noqa: BLE001  (banco ocupado: tenta de novo na próxima volta, M7)
                    log.exception("falha ao atualizar o chat da gravação %s; sigo em frente", self.session_id)

    def _reader(self) -> TwitchChat | youtube.YouTubeChat:
        """O leitor do chat pela plataforma da live (Twitch pelo IRC; YouTube pelo chat público do site)."""
        if self.platform == "youtube":
            backoff = youtube.BACKOFF if self.backoff == BACKOFF else self.backoff
            return youtube.YouTubeChat(self.channel, on_message=self.on_message, on_status=self.on_status,
                                       on_gap=self.detector.gap, backoff=backoff)
        return TwitchChat(self.channel, url=self.url, on_message=self.on_message,
                          on_status=self.on_status, on_gap=self.detector.gap, backoff=self.backoff)

    async def run(self) -> None:
        self._stop = asyncio.Event()
        final, error = "off", None
        try:
            if not await asyncio.to_thread(self._load):
                return
            restarts = 0
            while True:
                self.client = self._reader()
                tasks = {asyncio.create_task(self.client.run()), asyncio.create_task(self._ticker()),
                         asyncio.create_task(self._stop.wait())}
                crashed = None
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        exc = task.exception()
                        if isinstance(exc, FatalChatError):
                            final, error = "error", str(exc)
                        elif exc is not None:
                            crashed = exc
                            log.error("chat da gravação %s parou: %r", self.session_id, exc)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                if crashed is None or final == "error" or self._stop.is_set():
                    break
                # erro inesperado (ex.: banco ocupado): o chat volta sozinho enquanto a sessão grava (M7)
                if not await asyncio.to_thread(self._still_recording):
                    break
                wait = self.backoff[min(restarts, len(self.backoff) - 1)] if self.backoff else 1.0
                restarts += 1
                self.detector.gap()
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=wait)
                    break  # pediram para parar durante a espera
                except asyncio.TimeoutError:
                    pass
            if self._pending:
                await asyncio.wait(list(self._pending), timeout=5)
        finally:
            try:
                self._write(self._take())
                values = {"status": final, "messages": self.messages, "suggestions": self.suggestions}
                if error is not None:
                    values["error"] = error
                if self.client is not None:
                    _set_chat(self.session_id, **values)
            except Exception:  # noqa: BLE001
                log.exception("falha ao fechar o chat da gravação %s", self.session_id)
            self.done.set()


# ----------------------------------------------------------------------------- todas as sessões
def _shifted(stamp: Callable, delay: float) -> Callable:
    """Relógio de um chat que chega com atraso fixo (YouTube): a hora de chegada menos o atraso."""
    def shifted(msg):
        unix = stamp(msg)
        return None if unix is None else unix - delay
    return shifted


def _receive_time(msg: IrcMessage | None) -> float:
    """Hora em que a mensagem chegou a este computador (o mesmo relógio do ``clock_anchor``)."""
    return time.time()


class LiveChatManager:
    """Uma thread com um loop asyncio para as conexões de chat; liga e desliga por sessão."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._runs: dict[int, SessionChat] = {}
        # trocáveis nos testes: hora de cada mensagem e espera entre reconexões
        self.stamp: Callable[[IrcMessage | None], float | None] = _receive_time
        self.backoff: tuple[float, ...] = BACKOFF

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is not None and self._thread is not None and self._thread.is_alive():
            return self._loop
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def main() -> None:
            asyncio.set_event_loop(loop)
            loop.call_soon(ready.set)
            loop.run_forever()

        self._thread = threading.Thread(target=main, daemon=True, name="clipador-livechat")
        self._thread.start()
        ready.wait(5)
        self._loop = loop
        return loop

    def get(self, session_id: int) -> SessionChat | None:
        with self._lock:
            run = self._runs.get(int(session_id))
            return run if run is not None and not run.done.is_set() else None

    def start(self, session_id: int) -> bool:
        """Liga o chat da sessão se ela tem canal e chat ligado. Devolve se está rodando."""
        url = irc_url()
        if url.lower() == "off":
            return False
        with session_scope() as db:
            row = db.get(LiveSession, int(session_id))
            chat = dict((row.chat if row is not None else None) or {})
            if row is None or row.status not in live.LIVE_ACTIVE or not chat.get("enabled") \
                    or not chat.get("channel"):
                return False
        platform = str(chat.get("platform") or "twitch")
        if platform == "youtube" and youtube.chat_base_url().lower() == "off":
            return False
        with self._lock:
            current = self._runs.get(int(session_id))
            if current is not None and not current.done.is_set():
                return True
            loop = self._ensure_loop()
            run = SessionChat(int(session_id), str(chat["channel"]), url=url, stamp=self.stamp,
                              backoff=self.backoff, platform=platform)
            self._runs[int(session_id)] = run
            asyncio.run_coroutine_threadsafe(run.run(), loop)
        return True

    def stop(self, session_id: int, wait: float = 5.0) -> None:
        """Desliga o chat da sessão e espera ele gravar o que falta (até `wait` segundos)."""
        with self._lock:
            run = self._runs.pop(int(session_id), None)
            loop = self._loop
        if run is None or loop is None:
            return
        try:
            loop.call_soon_threadsafe(run.request_stop)
        except RuntimeError:
            return  # loop já fechado (programa saindo)
        run.done.wait(wait)

    def stop_all(self, wait: float = 5.0) -> None:
        with self._lock:
            ids = list(self._runs)
        for sid in ids:
            self.stop(sid, wait)


manager = LiveChatManager()


# ----------------------------------------------------------------------------- fatia por parte
def part_messages(session_id: int, start: float, duration: float, lag: float) -> list[tuple[float, str]]:
    """Mensagens da parte [start, start + duração] em segundos do vídeo, prontas para o ``chat.json``.

    A seleção desconta o atraso do chat exportado (`chat_lag_s` do projeto, ~18 s); o chat ao vivo reage em ~6 s.
    Os tempos já saem compensados: (t na parte) − 6 + `lag`, para a seleção acertar o lance."""
    shift = float(lag) - LIVE_LAG_S
    out = []
    for item in read_chat(session_id):
        rel = item["t"] - float(start)
        if rel > float(duration) + LIVE_LAG_S:
            continue
        t = round(rel + shift, 2)
        if t >= 0:
            out.append((t, item["text"]))
    out.sort(key=lambda m: m[0])
    return out


HISTORY_S = 300.0  # chat de antes do vídeo guardado junto, só para medir o ritmo normal (ver chat.save_chat)


def history_messages(session_id: int, start: float, lag: float, seconds: float = HISTORY_S) -> list[tuple[float, str]]:
    """Mensagens dos `seconds` antes do vídeo, com tempo negativo e o mesmo deslocamento de part_messages."""
    shift = float(lag) - LIVE_LAG_S
    out = []
    for item in read_chat(session_id):
        rel = item["t"] - float(start)
        t = round(rel + shift, 2)
        if t < 0 and rel >= -float(seconds):
            out.append((t, item["text"]))
    out.sort(key=lambda m: m[0])
    return out


def _write_video_chat(video: Video, sid: int, start: float, duration: float, lag: float) -> bool:
    messages = part_messages(sid, start, duration, lag)
    if not messages:
        return False
    from .. import storage

    save_chat(storage.video_dir(video.id) / "chat.json", messages, FORMAT,
              history=history_messages(sid, start, lag))
    summary = dict(video.summary or {})
    summary["chat"] = {**chat_summary(messages, duration), "formato": FORMAT, "arquivo": "chat ao vivo"}
    video.summary = summary
    return True


def attach_part_chat(video: Video, start: float, duration: float) -> None:
    """A parte virou vídeo: o chat dela vai junto (``chat.json`` do vídeo + resumo em ``summary.chat``)."""
    lv = (video.summary or {}).get("live") or {}
    sid = int(lv.get("session_id") or 0)
    if not sid or not chat_path(sid).is_file():
        return
    db = object_session(video)
    lag = 18.0
    if db is not None:
        project = db.get(Project, video.project_id)
        if project is not None:
            from ..pipeline import prefs_of

            lag = float(prefs_of(project).get("chat_lag_s") or 18)
    _write_video_chat(video, sid, start, duration, lag)


def attach_live_chat(db, video: Video, duration: float, lag: float) -> bool:
    """Vídeo da gravação sem ``chat.json`` (momento marcado, sugestão do chat aceita): grava a fatia do chat da
    sessão na janela dele, para a seleção e os títulos usarem o assunto do chat como nas partes (TS-05).

    O início do vídeo na live é ``summary.live.offset``. Devolve se gravou."""
    lv = (video.summary or {}).get("live") or {}
    sid = int(lv.get("session_id") or 0)
    if not sid or lv.get("kind") not in ("mark", "segment") or not chat_path(sid).is_file():
        return False
    from .. import storage

    if (storage.video_dir(video.id) / "chat.json").is_file():
        return False
    return _write_video_chat(video, sid, float(lv.get("offset") or 0), float(duration), float(lag))


# ----------------------------------------------------------------------------- ligação com a gravação
def _on_started(session_id: int) -> None:
    manager.start(session_id)


def _on_ended(session_id: int) -> None:
    manager.stop(session_id)


def register() -> None:
    if _on_started not in live.SESSION_LISTENERS["started"]:
        live.SESSION_LISTENERS["started"].append(_on_started)
    if _on_ended not in live.SESSION_LISTENERS["ended"]:
        live.SESSION_LISTENERS["ended"].append(_on_ended)
    if attach_part_chat not in live.PART_LISTENERS:
        live.PART_LISTENERS.append(attach_part_chat)


__all__ = ["LiveChatManager", "SessionChat", "attach_live_chat", "attach_part_chat", "chat_path", "history_messages",
           "manager", "part_messages", "read_chat", "register"]
