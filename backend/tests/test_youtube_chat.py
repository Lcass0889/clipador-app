"""Chat ao vivo público do YouTube como sinal (livechat/youtube.py): leitura das respostas, o leitor completo contra
um YouTube falso (httpx.MockTransport, sem rede) e a escolha do leitor pela plataforma da live.

A resposta abaixo segue a forma de uma resposta real do ``get_live_chat`` (18/11/2026), encurtada e com nomes, ids
e textos trocados por valores inventados (nada de dados pessoais)."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from clipador.livechat import youtube
from clipador.livechat.service import SessionChat
from clipador.livechat.twitch import BACKOFF as TWITCH_BACKOFF
from clipador.livechat.twitch import TwitchChat
from clipador.livechat.youtube import (ChatMessage, YouTubeChat, YouTubeChatError, parse_chat_page,
                                       parse_chat_response, parse_live_page)
from tests.test_gravacao_live import _new_live


def _text_item(n: int, ts_usec: int, runs: list, name: str = "", channel: str = "") -> dict:
    return {"clickTrackingParams": "CAEQl98BIhM", "addChatItemAction": {"item": {"liveChatTextMessageRenderer": {
        "message": {"runs": runs},
        "authorName": {"simpleText": name or f"@pessoa{n}"},
        "authorPhoto": {"thumbnails": [{"url": "https://exemplo.invalid/foto.png", "width": 32, "height": 32}]},
        "contextMenuEndpoint": {"commandMetadata": {"webCommandMetadata": {"ignoreNavigation": True}}},
        "id": f"ChwKGkNMVGR4c1RT{n:04d}", "timestampUsec": str(ts_usec),
        "authorExternalChannelId": channel or f"UCcanalFalso{n:04d}",
        "contextMenuAccessibility": {"accessibilityData": {"label": "Opções de chat"}}}}, "clientId": f"c{n}"}}


def _response(base_usec: int, *, timeout_ms: int = 10000, ended: bool = False) -> dict:
    actions = [
        # fora de ordem de propósito: o leitor ordena pelo horário de envio
        _text_item(2, base_usec + 3_000_000, [{"text": "KKKKKKKKKK "}, {"emoji": {
            "emojiId": "😂", "shortcuts": [":face_with_tears_of_joy:", ":joy:"], "searchTerms": ["joy"],
            "image": {"thumbnails": [{"url": "https://exemplo.invalid/1f602.png"}]}}}]),
        _text_item(1, base_usec + 1_000_000, [{"text": "MDS O CARRO VOOU"}]),
        _text_item(3, base_usec + 4_000_000, [{"emoji": {
            "emojiId": "UCcanalFalso/abc", "shortcuts": [":face-purple-crying:"], "isCustomEmoji": True,
            "image": {"thumbnails": [{"url": "https://exemplo.invalid/custom.png"}]}}}]),
        _text_item(4, base_usec + 5_000_000, [{"text": "!sorteio"}], name="@Nightbot", channel="UCrobo"),
        {"addChatItemAction": {"item": {"liveChatPlaceholderItemRenderer": {
            "id": "ChwKGkNMVGR4placeholder", "timestampUsec": str(base_usec + 2_000_000)}}}},
        {"addChatItemAction": {"item": {"liveChatViewerEngagementMessageRenderer": {
            "id": "Ci0KK1NVQlNDUklC", "timestampUsec": str(base_usec),
            "message": {"runs": [{"text": "Modo exclusivo para inscritos."}]}}}}},
        {"addChatItemAction": {"item": {"liveChatPaidMessageRenderer": {
            "id": "ChwKGkNMpago0001", "timestampUsec": str(base_usec + 6_000_000),
            "authorName": {"simpleText": "@apoiador"}, "authorExternalChannelId": "UCapoiador",
            "purchaseAmountText": {"simpleText": "R$ 10,00"},
            "message": {"runs": [{"text": "clipa isso"}]}}}}},
        {"removeChatItemByAuthorAction": {"externalChannelId": "UCbanido"}},
        {"clickTrackingParams": "CAEQl98BIhM"},
    ]
    cont = [] if ended else [{"invalidationContinuationData": {
        "invalidationId": {"objectSource": 1056, "objectId": "Y2hhdH5mYWtl", "topic": "chat~fakeVideo01",
                           "subscribeToGcmTopics": True},
        "timeoutMs": timeout_ms, "continuation": "0ofMyAPXAhqeAUNpa3FKd29Z-proximo"}}]
    live = {"actions": actions, "liveInteractivityQueueTimings": {}}
    if cont or not ended:
        live["continuations"] = cont
    return {"responseContext": {"serviceTrackingParams": []},
            "continuationContents": {"liveChatContinuation": live},
            "liveChatStreamingResponseExtension": {"lastPublishAtUsec": str(base_usec)}}


def _page(with_selector: bool = True) -> str:
    renderer: dict = {"continuations": [{"invalidationContinuationData": {
        "timeoutMs": 10000, "continuation": "0ofMyAO2AxqeAUNp-principais"}}], "actions": []}
    if with_selector:
        renderer["header"] = {"liveChatHeaderRenderer": {"viewSelector": {"sortFilterSubMenuRenderer": {
            "subMenuItems": [
                {"title": "Principais mensagens", "selected": True,
                 "continuation": {"reloadContinuationData": {"continuation": "op2w0wR-principais"}}},
                {"title": "Chat ao vivo", "selected": False,
                 "continuation": {"reloadContinuationData": {"continuation": "op2w0wR-todas"}}},
            ]}}}}
    data = {"responseContext": {}, "contents": {"liveChatRenderer": renderer}}
    return ('<html><head><script>ytcfg.set({"INNERTUBE_API_KEY":"chave-publica-falsa",'
            '"INNERTUBE_CLIENT_VERSION":"2.20261118.01.00"});</script></head><body>'
            f'<script nonce="x">window["ytInitialData"] = {json.dumps(data)};</script></body></html>')


# ----------------------------------------------------------------------------- leitura das respostas
def test_resposta_vira_mensagens_na_ordem_com_emojis_e_super_chat():
    base = 1_795_043_600_000_000
    messages, nxt, wait = parse_chat_response(_response(base))
    assert [m.text for m in messages] == ["MDS O CARRO VOOU", "KKKKKKKKKK 😂", "face-purple-crying", "!sorteio",
                                          "clipa isso"]
    assert [m.sent_ts for m in messages] == [1_795_043_601.0, 1_795_043_603.0, 1_795_043_604.0, 1_795_043_605.0,
                                             1_795_043_606.0]
    assert messages[0].user_key == "UCcanalFalso0001" and messages[0].login == "pessoa1"
    assert messages[3].login == "nightbot"  # a sessão pula robôs pelo nome, como na Twitch
    assert nxt == "0ofMyAPXAhqeAUNpa3FKd29Z-proximo" and wait == 10.0  # o intervalo que a resposta pede


def test_resposta_sem_continuacao_quer_dizer_chat_encerrado():
    messages, nxt, _ = parse_chat_response(_response(1_795_043_600_000_000, ended=True))
    assert nxt is None and len(messages) == 5
    assert parse_chat_response({}) == ([], None, youtube.POLL_MAX_S)
    assert parse_chat_response({"continuationContents": {"liveChatContinuation": "mudou"}})[1] is None


def test_intervalo_pedido_fica_dentro_de_limites_sensatos():
    assert parse_chat_response(_response(0, timeout_ms=50))[2] == youtube.POLL_MIN_S
    assert parse_chat_response(_response(0, timeout_ms=600_000))[2] == youtube.POLL_MAX_S


def test_pagina_do_chat_escolhe_o_modo_chat_ao_vivo():
    assert parse_chat_page(_page()) == ("op2w0wR-todas", "2.20261118.01.00")
    assert parse_chat_page(_page(with_selector=False)) == ("0ofMyAO2AxqeAUNp-principais", "2.20261118.01.00")


@pytest.mark.parametrize("html", ["", "<html>sem nada</html>",
                                  '<script>var ytInitialData = {"contents": {"twoColumn": {}}};</script>',
                                  '<script>var ytInitialData = {quebrado};</script>'])
def test_pagina_sem_chat_da_um_aviso_simples(html):
    with pytest.raises(YouTubeChatError) as err:
        parse_chat_page(html)
    assert "chat" in str(err.value).lower()


def test_pagina_ao_vivo_do_canal_da_o_video():
    html = '<link rel="canonical" href="https://www.youtube.com/watch?v=7mWiV5CKGJM">'
    assert parse_live_page(html) == "7mWiV5CKGJM"
    with pytest.raises(YouTubeChatError):
        parse_live_page('<link rel="canonical" href="https://www.youtube.com/@canal">')


# ----------------------------------------------------------------------------- leitor completo (YouTube falso)
def _run_reader(handler, *, target="fakeVideo01", seconds=3.0, until=None, **kw):
    received: list[ChatMessage] = []
    statuses: list[tuple[str, str]] = []
    gaps: list[int] = []

    async def main():
        reader = YouTubeChat(target, base_url="https://yt.falso", transport=httpx.MockTransport(handler),
                             on_message=received.append, on_status=lambda s, e: statuses.append((s, e)),
                             on_gap=lambda: gaps.append(1), backoff=(0.05,), playout_s=kw.pop("playout_s", 0.0),
                             **kw)
        task = asyncio.create_task(reader.run())
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not (until and until(received, statuses)):
            await asyncio.sleep(0.02)
            assert not task.done(), task  # run() nunca termina sozinho (nem com erro)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return reader

    reader = asyncio.run(main())
    return reader, received, statuses, gaps


def test_leitor_entrega_so_as_mensagens_novas_e_respeita_o_intervalo():
    now_usec = int(time.time() * 1_000_000)
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert "Mozilla/5.0" in request.headers["user-agent"]  # navegador comum, nada do usuário
        assert "cookie" not in request.headers and "authorization" not in request.headers
        if request.url.path == "/live_chat":
            calls.append(("page", request.url.params["v"]))
            return httpx.Response(200, text=_page())
        assert request.url.path == "/youtubei/v1/live_chat/get_live_chat"
        body = json.loads(request.content)
        calls.append(("poll", body["continuation"]))
        assert body["context"]["client"]["clientVersion"] == "2.20261118.01.00"
        if len(calls) == 2:  # primeira leitura: o histórico de antes (fica de fora) e mensagens novas
            old = _response(now_usec - 120_000_000)
            new = _response(now_usec - 1_500_000)
            old["continuationContents"]["liveChatContinuation"]["actions"] += \
                new["continuationContents"]["liveChatContinuation"]["actions"][:2]
            for a in old["continuationContents"]["liveChatContinuation"]["actions"][-2:]:
                a["addChatItemAction"]["item"]["liveChatTextMessageRenderer"]["id"] += "-novo"
            return httpx.Response(200, json=old)
        return httpx.Response(200, json=_response(now_usec + 1_000_000, timeout_ms=1000))

    reader, received, statuses, gaps = _run_reader(handler, seconds=3.0, until=lambda r, s: len(r) >= 2)
    assert calls[0] == ("page", "fakeVideo01") and calls[1] == ("poll", "op2w0wR-todas")
    # 10 s pedidos pela 1ª resposta: até aqui só houve a página e uma leitura
    assert len(calls) == 2, calls
    assert [m.text for m in received] == ["MDS O CARRO VOOU", "KKKKKKKKKK 😂"]
    assert ("live", "") in statuses and not gaps


def test_leitor_repete_sem_duplicar_e_espera_o_atraso_fixo():
    now_usec = int(time.time() * 1_000_000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/live_chat":
            return httpx.Response(200, text=_page())
        return httpx.Response(200, json=_response(now_usec, timeout_ms=100))  # o mesmo lote sempre

    t0 = time.time()
    seen_at: list[float] = []

    def until(received, statuses):
        while len(seen_at) < len(received):
            seen_at.append(time.time())
        return len(received) >= 5

    reader, received, _, _ = _run_reader(handler, seconds=9.0, until=until, playout_s=0.5)
    assert [m.text for m in received] == ["MDS O CARRO VOOU", "KKKKKKKKKK 😂", "face-purple-crying", "!sorteio",
                                          "clipa isso"]  # várias leituras, sem repetir
    assert reader.polls >= 3
    # cada mensagem sai ~1 s (o atraso fixo) depois do horário de envio, não tudo de uma vez
    assert seen_at[0] - t0 >= 1.2 and seen_at[-1] - seen_at[0] >= 4.0


@pytest.mark.parametrize("kind", ["sem_chat", "erro_500", "lento_429", "rede", "json_quebrado", "encerrado"])
def test_qualquer_falha_so_avisa_e_tenta_de_novo(kind):
    now_usec = int(time.time() * 1_000_000)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/live_chat":
            if kind == "sem_chat":
                return httpx.Response(200, text="<html>Esta live não tem chat</html>")
            return httpx.Response(200, text=_page())
        if kind == "erro_500":
            return httpx.Response(500, text="erro")
        if kind == "lento_429":
            return httpx.Response(429, text="devagar")
        if kind == "rede":
            raise httpx.ConnectError("sem rede", request=request)
        if kind == "json_quebrado":
            return httpx.Response(200, text="<html>não é json</html>")
        return httpx.Response(200, json=_response(now_usec, ended=True))

    _, _, statuses, gaps = _run_reader(handler, seconds=2.0,
                                       until=lambda r, s: sum(1 for x in s if x[0] == "error") >= 2)
    errors = [e for s, e in statuses if s == "error"]
    assert len(errors) >= 1 and gaps
    assert all("Tentando de novo" in e for e in errors)
    words = {"sem_chat": "achei o chat", "erro_500": "recusou", "lento_429": "devagar", "rede": "Sem conexão",
             "json_quebrado": "mudou", "encerrado": "terminou"}[kind]
    assert words in errors[0], errors[0]


def test_canal_ao_vivo_acha_o_video_pela_pagina_live():
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/@canalfalso/live":
            return httpx.Response(200, text='<link rel="canonical" href="https://www.youtube.com/watch?v=abcdefghijk">')
        if request.url.path == "/live_chat":
            assert request.url.params["v"] == "abcdefghijk"
            return httpx.Response(200, text=_page())
        return httpx.Response(200, json=_response(int(time.time() * 1e6), timeout_ms=10000))

    _, _, statuses, _ = _run_reader(handler, target="@canalfalso", seconds=1.0,
                                    until=lambda r, s: ("live", "") in s)
    assert paths[:3] == ["/@canalfalso/live", "/live_chat", "/youtubei/v1/live_chat/get_live_chat"]


# ----------------------------------------------------------------------------- ligação com a gravação
def test_sessao_escolhe_o_leitor_pela_plataforma():
    tw = SessionChat(1, "gaules", url="off", stamp=lambda m: 1000.0, backoff=TWITCH_BACKOFF)
    assert isinstance(tw._reader(), TwitchChat) and tw.stamp(None) == 1000.0
    yt = SessionChat(2, "fakeVideo01", url="off", stamp=lambda m: 1000.0, backoff=TWITCH_BACKOFF,
                     platform="youtube")
    reader = yt._reader()
    assert isinstance(reader, YouTubeChat) and reader.target == "fakeVideo01"
    assert reader.backoff == youtube.BACKOFF  # espera própria do YouTube (mais calma)
    # o relógio desconta o atraso fixo do repasse: a mensagem conta no instante em que foi enviada
    assert yt.stamp(None) == 1000.0 - youtube.PLAYOUT_S


def test_mensagem_do_youtube_entra_no_chat_da_sessao():
    yt = SessionChat(3, "fakeVideo01", url="off", stamp=lambda m: 1100.0, backoff=(0.1,), platform="youtube")
    yt.anchor = 1000.0

    async def main():
        await yt.on_message(ChatMessage(text="KKKKKKKK", user_key="UCx", login="pessoa", sent_ts=1085.0))
        await yt.on_message(ChatMessage(text="!sorteio", user_key="UCbot", login="nightbot", sent_ts=1085.0))

    asyncio.run(main())
    assert len(yt._buffer) == 1 and yt._buffer[0]["text"] == "KKKKKKKK"
    assert yt._buffer[0]["t"] == 100.0 - youtube.PLAYOUT_S and yt._buffer[0]["u"] != "UCx"  # código, não o id


def test_link_do_youtube_liga_o_chat_publico(logged):
    yt = _new_live(logged, source_kind="link", source_url="https://youtu.be/7sGrXwrGJcU")
    assert yt["chat"] == {"platform": "youtube", "channel": "7sGrXwrGJcU", "enabled": True, "status": "off",
                          "messages": 0, "suggestions": 0, "error": ""}
    handle = _new_live(logged, source_kind="link", source_url="https://www.youtube.com/@inteligencialtda/live",
                       chat_enabled=False)
    assert handle["chat"]["platform"] == "youtube" and handle["chat"]["channel"] == "@inteligencialtda"
    assert handle["chat"]["enabled"] is False
    # chat da Twitch escolhido à mão continua valendo com live do YouTube
    both = _new_live(logged, source_kind="link", source_url="https://youtu.be/7sGrXwrGJcU", chat_channel="gaules",
                     chat_enabled=True)
    assert both["chat"]["platform"] == "twitch" and both["chat"]["channel"] == "gaules"
