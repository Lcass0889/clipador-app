"""Chat ao vivo da Twitch na gravação (docs/gravacao-contrato-v2.md, seção 3), sem rede: parser de linhas IRC reais,
detector incremental, servidor WebSocket falso em 127.0.0.1 com rajada conhecida, queda e RECONNECT, e a fatia
do chat que vai junto com cada parte."""

from __future__ import annotations

import asyncio
import json
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "twitch_irc.txt"


# ----------------------------------------------------------------------------- parser
def test_parser_le_linhas_reais_da_twitch():
    from clipador.livechat.irc import parse_frame

    msgs = parse_frame(FIXTURE.read_text(encoding="utf-8"))
    by_cmd: dict[str, list] = {}
    for m in msgs:
        by_cmd.setdefault(m.command, []).append(m)

    privs = by_cmd["PRIVMSG"]
    first = privs[0]
    assert first.channel == "gaules" and first.login == "fulano_br" and first.text == "KKKKKKKKKKK que isso"
    assert first.tags["display-name"] == "Fulano_BR" and first.user_key == "123456789"
    assert first.sent_ts == pytest.approx(1731877200.123)
    assert first.tags["badges"] == "subscriber/24,premium/1"
    emote = privs[1]
    assert emote.tags["emotes"].endswith(":0-3,5-8") and emote.text == "KEKW KEKW"
    assert privs[2].text == "dança no chat"  # /me sem o envelope do CTCP
    assert privs[3].login == "nightbot"

    assert by_cmd["PING"][0].params == ["tmi.twitch.tv"]
    assert "RECONNECT" in by_cmd
    assert by_cmd["NOTICE"][0].tags["msg-id"] == "msg_channel_suspended"
    assert by_cmd["USERNOTICE"][0].tags["system-msg"] == "Beltrano subscribed with Prime."  # \s vira espaço
    assert by_cmd["JOIN"][0].login == "justinfan12345" and by_cmd["JOIN"][0].channel == "gaules"
    assert by_cmd["ROOMSTATE"][0].tags["room-id"] == "181077473"
    assert by_cmd["366"][0].params[1] == "#gaules"
    assert by_cmd["CAP"][0].params[-1] == "twitch.tv/tags twitch.tv/commands"


def test_parser_aguenta_linha_estranha():
    from clipador.livechat.irc import parse_line

    assert parse_line("") is None and parse_line("\r\n") is None
    m = parse_line("@a=x\\:y\\\\z\\sw;b= :n!n@n.tmi.twitch.tv PRIVMSG #c :texto : com dois-pontos")
    assert m.tags == {"a": "x;y\\z w", "b": ""} and m.text == "texto : com dois-pontos"


# ----------------------------------------------------------------------------- detector
def synthetic_chat(seconds: int = 600, burst_at: float | None = 300.0, seed: int = 7,
                   rate: float = 1.0, burst_rate: float = 7.0, burst_len: float = 20.0) -> list[tuple[float, str, str]]:
    """Chat de uma live calma (~1 mensagem/s de 40 pessoas) com uma rajada de risadas de 50 pessoas."""
    rng = random.Random(seed)
    calm = ["boa", "salve", "que jogo", "vamo time", "kkk", "eae chat", "rush B", "gg", "vai dar bom", "olha isso",
            "LUL", "nossa", "!sorteio"]
    out = []
    t = 0.0
    while t < seconds:
        t += rng.expovariate(rate)
        out.append((t, rng.choice(calm), f"u{rng.randrange(40)}"))
    if burst_at is not None:
        t = burst_at
        while t < burst_at + burst_len:
            t += rng.expovariate(burst_rate)
            out.append((t, rng.choice(["KEKW", "KKKKKKKKK", "KKKKKK KEKW", "OMEGALUL", "?????", "CLIPA"]),
                        f"b{rng.randrange(50)}"))
    out.sort()
    return [x for x in out if x[0] < seconds]


def run_detector(lines):
    from clipador.livechat.detector import ChatDetector

    det = ChatDetector()
    got = []
    for t, text, user in lines:
        got += det.add(t, text, user)
    got += det.flush(lines[-1][0] + 30)
    return got


def test_rajada_conhecida_vira_exatamente_uma_sugestao_no_lance():
    for seed in range(5):
        got = run_detector(synthetic_chat(seed=seed))
        assert len(got) == 1, (seed, got)
        s = got[0]
        assert abs(s.t - 300) <= 10 and s.t <= 300, (seed, s)  # puxada para trás: o chat reage depois do lance
        assert s.reason in ("risada", "clip") and s.users >= (3 if s.reason == "clip" else 5) and s.score > 0


def test_chat_calmo_nao_sugere_nada():
    for seed in range(5):
        assert run_detector(synthetic_chat(burst_at=None, seed=seed)) == [], seed


def test_um_spammer_sozinho_e_comandos_nao_disparam():
    lines = synthetic_chat(burst_at=None, seed=3)
    lines += [(300 + i * 0.1, "KEKW KEKW KEKW", "spammer") for i in range(150)]  # 1 pessoa, 15 msg/s
    lines += [(400 + i * 0.1, "!sorteio", f"s{i}") for i in range(150)]  # sorteio do canal: 150 pessoas
    lines += [(500 + i * 0.1, "Siga nas redes!", "nightbot") for i in range(150)]
    lines.sort()
    assert run_detector(lines) == []


def test_pedidos_de_clip_de_pessoas_diferentes_disparam():
    base = synthetic_chat(burst_at=None, seed=4)
    same = sorted(base + [(200.0, "clipa", "x"), (202.0, "CLIPA", "x"), (204.0, "!clip", "x")])
    assert run_detector(same) == []  # a mesma pessoa três vezes não conta
    many = sorted(base + [(200.0, "clipa isso", "x"), (205.0, "CLIPA", "y"), (209.0, "!clip", "z")])
    got = run_detector(many)
    assert len(got) == 1 and got[0].reason == "clip" and got[0].t == pytest.approx(194.0)


def test_refratario_de_45_s():
    lines = synthetic_chat(burst_at=300.0, seed=1)
    second = synthetic_chat(burst_at=330.0, seed=2, seconds=600)
    lines = sorted(lines + [x for x in second if 330 <= x[0] < 351 and x[2].startswith("b")])
    got = run_detector(lines)
    # o segundo pico a 30 s do primeiro nao vira sugestao nova: ele estende/supera a primeira (SEL-04), e quem
    # recebe leva a sugestao pendente ate ele
    assert len([g for g in got if g.upgrade_of is None]) == 1
    assert all(g.upgrade_of == got[0].t for g in got[1:])
    assert got[-1].t > got[0].t and got[-1].score > got[0].score


def test_queda_nao_vira_pico_na_volta():
    from clipador.livechat.detector import ChatDetector

    det = ChatDetector()
    got = []
    for t, text, user in synthetic_chat(seconds=300, burst_at=None, seed=5):
        got += det.add(t, text, user)
    det.gap()  # 2 min sem conexão
    for t, text, user in synthetic_chat(seconds=600, burst_at=None, seed=6):
        if t >= 420:
            got += det.add(t, text, user)
    assert got == []


# ----------------------------------------------------------------------------- servidor falso
def _priv(t_unix: float, text: str, user: str, channel: str = "gaules") -> str:
    """Linha PRIVMSG no formato real (o mesmo da fixture)."""
    uid = abs(hash(user)) % 10 ** 9
    return (f"@badge-info=;badges=;color=;display-name={user};emotes=;first-msg=0;flags=;"
            f"id=00000000-0000-4000-8000-{uid:012d};mod=0;returning-chatter=0;room-id=181077473;subscriber=0;"
            f"tmi-sent-ts={int(t_unix * 1000)};turbo=0;user-id={uid};user-type= "
            f":{user}!{user}@{user}.tmi.twitch.tv PRIVMSG #{channel} :{text}")


class FakeTwitch:
    """Servidor IRC-sobre-WebSocket em 127.0.0.1 que imita a Twitch. `scripts[i]` roda na i-ésima conexão:
    lista de linhas para mandar, ou "CLOSE" (derruba sem aviso), "WAIT" (espera o teste mandar seguir) ou
    "HOLD" (fica conectado)."""

    def __init__(self, scripts: list[list[str]]):
        self.scripts = scripts
        self.received: list[list[str]] = []
        self.go = threading.Event()
        self.port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None

    async def _handler(self, ws):
        idx = len(self.received)
        got: list[str] = []
        self.received.append(got)
        nick = ""
        while not any(x.startswith("JOIN ") for x in got):
            for line in str(await ws.recv()).split("\r\n"):
                if line:
                    got.append(line)
                    if line.startswith("NICK "):
                        nick = line[5:]
        channel = next(x for x in got if x.startswith("JOIN "))[5:]
        await ws.send(":tmi.twitch.tv CAP * ACK :twitch.tv/tags twitch.tv/commands")
        await ws.send(f":tmi.twitch.tv 001 {nick} :Welcome, GLHF!\r\n:tmi.twitch.tv 376 {nick} :>")
        await ws.send(f":{nick}!{nick}@{nick}.tmi.twitch.tv JOIN {channel}\r\n"
                      f":{nick}.tmi.twitch.tv 366 {nick} {channel} :End of /NAMES list")
        await ws.send(f"@emote-only=0;followers-only=-1;r9k=0;room-id=181077473;slow=0;subs-only=0 "
                      f":tmi.twitch.tv ROOMSTATE {channel}")

        async def reader():
            async for frame in ws:
                got.extend(x for x in str(frame).split("\r\n") if x)

        reading = asyncio.ensure_future(reader())
        try:
            for item in self.scripts[min(idx, len(self.scripts) - 1)]:
                if item == "CLOSE":
                    ws.transport.abort()  # queda sem aviso (cabo, Wi-Fi)
                    return
                if item == "WAIT":
                    await asyncio.to_thread(self.go.wait, 20)
                    continue
                if item == "HOLD":
                    await self._stop.wait()
                    return
                await ws.send(item)
            await self._stop.wait()
        finally:
            reading.cancel()

    def __enter__(self):
        from websockets.asyncio.server import serve

        def main():
            loop = asyncio.new_event_loop()
            self._loop = loop

            async def serve_forever():
                self._stop = asyncio.Event()
                async with serve(self._handler, "127.0.0.1", 0) as server:
                    self.port = server.sockets[0].getsockname()[1]
                    self._ready.set()
                    await self._stop.wait()
                    await asyncio.sleep(0.1)

            loop.run_until_complete(serve_forever())

        self._thread = threading.Thread(target=main, daemon=True)
        self._thread.start()
        assert self._ready.wait(10)
        return self

    def __exit__(self, *exc):
        self.go.set()
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}"


@pytest.fixture
def chat_env(monkeypatch):
    """Chat ao vivo apontando para o servidor falso, com a hora de cada mensagem vinda da própria mensagem
    (o chat sintético de 10 min toca em segundos) e reconexão rápida."""
    from clipador import livechat

    monkeypatch.setattr(livechat.manager, "stamp", lambda msg: msg.sent_ts if msg is not None else None)
    monkeypatch.setattr(livechat.manager, "backoff", (0.05, 0.1, 0.2))
    yield monkeypatch
    livechat.manager.stop_all()


def _wait(cond, timeout: float = 20.0, step: float = 0.05):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = cond()
        if got:
            return got
        time.sleep(step)
    return cond()


def _session(sid: int):
    from clipador.db import session_scope
    from clipador.models import LiveSession

    with session_scope() as db:
        row = db.get(LiveSession, sid)
        db.expunge(row)
        return row


def _anchor_of(sid: int) -> float:
    row = _session(sid)
    ref = row.clock_anchor or row.started_at
    return ref.replace(tzinfo=timezone.utc).timestamp()


def test_servidor_falso_com_rajada_vira_uma_sugestao_no_tempo_certo(logged, chat_env):
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    lines = synthetic_chat(seconds=600, burst_at=300.0, seed=11)
    script = ["WAIT", "PING :tmi.twitch.tv"]
    with FakeTwitch([script]) as fake:
        chat_env.setenv("CLIPADOR_TWITCH_IRC_URL", fake.url)
        live = _new_live(logged, chat_channel="Gaules", chat_enabled=True)
        sid = live["id"]
        assert _wait(lambda: (_session(sid).chat or {}).get("status") == "live"), _session(sid).chat
        anchor = _anchor_of(sid)
        # o chat de 10 min, várias linhas por quadro às vezes (como a Twitch faz em canal cheio)
        frames, batch = [], []
        for t, text, user in lines:
            batch.append(_priv(anchor + t, text, user))
            if len(batch) >= random.Random(int(t)).choice((1, 1, 1, 3)):
                frames.append("\r\n".join(batch))
                batch = []
        if batch:
            frames.append("\r\n".join(batch))
        script.extend(frames)
        script.append(_priv(anchor + 640, "fim", "u1"))  # fecha os segundos finais
        fake.go.set()

        run = livechat.manager.get(sid)
        assert _wait(lambda: run.messages >= len(lines) + 1, 30), (run.messages, len(lines))
        marks = _wait(lambda: [m for m in (_session(sid).marks or []) if m.get("source") == "chat"])
        time.sleep(1.5)  # nenhuma segunda sugestão chegando atrasada
        marks = [m for m in (_session(sid).marks or []) if m.get("source") == "chat"]
        assert len(marks) == 1, marks
        m = marks[0]
        assert m["status"] == "suggested" and abs(m["t"] - 300) <= 10 and m["score"] > 0, m
        assert "pessoas em 10 s" in m["reason"]
        # só leitura: CAP, NICK, JOIN e o PONG; nunca PRIVMSG
        sent = fake.received[0]
        assert sent[0] == "CAP REQ :twitch.tv/tags twitch.tv/commands"
        assert sent[1].startswith("NICK justinfan") and len(sent[1]) == len("NICK justinfan") + 5
        assert sent[2] == "JOIN #gaules"
        assert _wait(lambda: "PONG :tmi.twitch.tv" in fake.received[0])
        assert not any(x.startswith("PRIVMSG") for x in fake.received[0])

        logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 640})
        chat = _session(sid).chat
        assert chat["status"] == "off" and chat["messages"] == len(lines) + 1 and chat["suggestions"] == 1

    rows = livechat.read_chat(sid)
    assert len(rows) == len(lines) + 1
    for (t, text, _), row in zip(lines, rows):
        assert row["t"] == pytest.approx(t, abs=0.02) and row["text"] == text
    logins = {user for _, _, user in lines}
    assert all(len(r["u"]) == 8 and int(r["u"], 16) >= 0 and r["u"] not in logins for r in rows)  # nunca o login
    raw = livechat.chat_path(sid).read_text(encoding="utf-8")
    assert "\"u\":\"u1\"" not in raw and "display-name" not in raw
    # a sugestão aceita vira marca comum (recorte na fila)
    r = logged.post(f"/api/lives/{sid}/marks/{m['n']}/accept")
    assert r.status_code == 200 and r.json()["status"] == "waiting"


def test_queda_e_reconnect_reconectam(logged, chat_env):
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    scripts = [
        ["WAIT", "PING :tmi.twitch.tv", ":tmi.twitch.tv RECONNECT"],  # a Twitch pede para reconectar
        ["CLOSE"],  # cai sem aviso
        ["HOLD"],
    ]
    with FakeTwitch(scripts) as fake:
        chat_env.setenv("CLIPADOR_TWITCH_IRC_URL", fake.url)
        sid = _new_live(logged, chat_channel="#gaules", chat_enabled=True)["id"]
        anchor = _wait(lambda: _session(sid).chat["status"] == "live" and _anchor_of(sid))
        scripts[0].insert(1, _priv(anchor + 5, "salve", "fulano"))
        fake.go.set()
        assert _wait(lambda: len(fake.received) >= 3 and _session(sid).chat["status"] == "live"), \
            (len(fake.received), _session(sid).chat)
        run = livechat.manager.get(sid)
        assert run.client.connections == 3 and run.messages == 1
        for got in fake.received:  # entra de novo no canal a cada conexão
            assert any(x == "JOIN #gaules" for x in got)
        assert _session(sid).chat["error"] == ""
        logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 30})
        assert livechat.manager.get(sid) is None and _session(sid).chat["status"] == "off"


def test_servidor_fora_do_ar_mostra_erro_e_continua_tentando(logged, chat_env):
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    with FakeTwitch([["HOLD"]]) as fake:
        url = fake.url
    chat_env.setenv("CLIPADOR_TWITCH_IRC_URL", url)  # a porta fechou: conexão recusada
    sid = _new_live(logged, chat_channel="gaules", chat_enabled=True)["id"]
    chat = _wait(lambda: (_session(sid).chat or {}).get("error") and _session(sid).chat)
    assert chat["status"] in ("error", "connecting") and "Tentando de novo" in chat["error"]
    assert livechat.manager.get(sid) is not None  # segue tentando
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 5})
    assert livechat.manager.get(sid) is None


def test_canal_suspenso_para_com_erro(logged, chat_env):
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    notice = "@msg-id=msg_channel_suspended :tmi.twitch.tv NOTICE #canalbanido :This channel has been suspended."
    with FakeTwitch([[notice]]) as fake:
        chat_env.setenv("CLIPADOR_TWITCH_IRC_URL", fake.url)
        sid = _new_live(logged, chat_channel="canalbanido", chat_enabled=True)["id"]
        chat = _wait(lambda: _session(sid).chat["status"] == "error" and livechat.manager.get(sid) is None
                     and _session(sid).chat)
        assert chat and "suspenso" in chat["error"] and len(fake.received) == 1


def test_chat_desligado_ou_sem_canal_nao_conecta(logged, chat_env):
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    with FakeTwitch([["HOLD"]]) as fake:
        chat_env.setenv("CLIPADOR_TWITCH_IRC_URL", fake.url)
        a = _new_live(logged, chat_channel="gaules", chat_enabled=False)["id"]
        b = _new_live(logged)["id"]
        time.sleep(0.5)
        assert livechat.manager.get(a) is None and livechat.manager.get(b) is None and fake.received == []
        assert _session(a).chat["status"] == "off"


def test_backend_reiniciou_e_o_chat_volta_com_o_sinal_do_programa(logged, chat_env):
    from clipador import live as live_mod
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    with FakeTwitch([["HOLD"]]) as fake:
        chat_env.setenv("CLIPADOR_TWITCH_IRC_URL", fake.url)
        sid = _new_live(logged, chat_channel="gaules", chat_enabled=True)["id"]
        assert _wait(lambda: len(fake.received) == 1)
        livechat.manager.stop(sid)  # o processo do backend morreu (a conexão com ele)
        live_mod.recover_interrupted()
        assert _session(sid).status == "orphan"
        logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 30})
        assert _wait(lambda: len(fake.received) == 2 and _session(sid).chat["status"] == "live")
        logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 40})


# ----------------------------------------------------------------------------- fatia por parte
def _write_chat(sid: int, rows: list[tuple[float, str]]) -> None:
    from clipador import livechat

    path = livechat.chat_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"t": t, "text": x, "u": "abcd1234"}) + "\n" for t, x in rows),
                    encoding="utf-8")


def test_fatia_do_chat_por_parte_no_tempo_da_selecao():
    from clipador.livechat import part_messages

    _write_chat(1, [(100.0, "antes"), (500.0, "dentro KEKW"), (615.0, "fim da parte"), (630.0, "depois")])
    got = part_messages(1, start=490.0, duration=120.0, lag=18.0)
    # t na parte − 6 (atraso do chat ao vivo) + 18 (o que a seleção desconta): a seleção põe o pico em t − 6
    assert got == [(22.0, "dentro KEKW"), (137.0, "fim da parte")]


def test_parte_fechada_leva_o_chat_junto(logged):
    from clipador import live as live_mod
    from clipador import storage
    from clipador.chat import load_chat
    from clipador.db import session_scope
    from clipador.models import Video
    from tests.test_gravacao_live import _new_live, _raw_segment, _run_live_jobs

    sid = _new_live(logged, chat_channel="gaules", chat_enabled=True)["id"]
    _write_chat(sid, [(float(t), "KEKW" if t % 3 else "salve") for t in range(0, 20)])
    raw = _raw_segment(live_mod.session_dir(sid) / "seg-0000.mkv", 20)
    r = logged.post(f"/api/lives/{sid}/segments",
                    json={"index": 0, "file": raw.name, "start": 0, "state": "closed", "final": True, "duration": 20})
    assert r.status_code == 200
    _run_live_jobs(("live.segment",))
    with session_scope() as db:
        v = db.query(Video).filter(Video.source_type == "live").one()
        vid, summary = v.id, dict(v.summary or {})
    msgs = load_chat(storage.video_dir(vid) / "chat.json")
    assert msgs and msgs[0] == (12.0, "salve")  # 0 s da live + 12 s de compensação (18 − 6)
    assert summary["chat"]["formato"] == "Twitch ao vivo" and summary["chat"]["mensagens"] == len(msgs)


def test_sessao_excluida_apaga_o_chat(logged):
    from clipador import livechat
    from tests.test_gravacao_live import _new_live

    sid = _new_live(logged, chat_channel="gaules", chat_enabled=True)["id"]
    _write_chat(sid, [(1.0, "oi")])
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 5})
    assert logged.delete(f"/api/lives/{sid}").status_code == 200
    assert not livechat.chat_path(sid).exists()


def test_hora_da_mensagem_vira_relogio_da_live():
    from clipador.livechat.irc import parse_line
    from clipador.livechat.service import SessionChat

    run = SessionChat(1, "gaules", url="ws://x", stamp=lambda m: m.sent_ts, backoff=(1.0,))
    run.anchor = datetime(2026, 11, 17, 20, 0, 0, tzinfo=timezone.utc).timestamp()
    msg = parse_line(_priv(run.anchor + 3723.5, "oi", "fulano"))
    assert run.live_time(msg) == pytest.approx(3723.5)
