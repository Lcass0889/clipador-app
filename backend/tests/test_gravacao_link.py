"""Gravação pelo link da live (modo "link"): o programa toca a live num player escondido e grava o que toca, sem
baixar nada da plataforma. Do lado do motor: o link é validado e normalizado (só https, só Twitch, YouTube e Kick, só
páginas que tocam uma live), a sessão guarda a fonte em `capture`, o rótulo sai da plataforma, o chat da Twitch vem
do canal do link e não há recorte de área."""

from __future__ import annotations

import pytest

from tests.test_gravacao_live import _new_live


# ----------------------------------------------------------------------------- validação do link (função pura)
@pytest.mark.parametrize("raw, platform, url, extra", [
    ("https://www.twitch.tv/Cellbit", "twitch", "https://www.twitch.tv/cellbit", {"channel": "cellbit"}),
    ("twitch.tv/gaules", "twitch", "https://www.twitch.tv/gaules", {"channel": "gaules"}),
    ("http://m.twitch.tv/gaules/", "twitch", "https://www.twitch.tv/gaules", {"channel": "gaules"}),
    ("https://www.twitch.tv/gaules/about", "twitch", "https://www.twitch.tv/gaules", {"channel": "gaules"}),
    ("https://www.twitch.tv/popout/gaules/chat?popout=", "twitch", "https://www.twitch.tv/gaules",
     {"channel": "gaules"}),
    ("https://player.twitch.tv/?channel=Xarola_&parent=twitch.tv&muted=false", "twitch",
     "https://www.twitch.tv/xarola_", {"channel": "xarola_"}),
    ("  https://www.youtube.com/watch?v=7sGrXwrGJcU&t=30s  ", "youtube",
     "https://www.youtube.com/watch?v=7sGrXwrGJcU", {"video_id": "7sGrXwrGJcU"}),
    ("https://youtu.be/7sGrXwrGJcU?si=abc", "youtube", "https://www.youtube.com/watch?v=7sGrXwrGJcU",
     {"video_id": "7sGrXwrGJcU"}),
    ("https://m.youtube.com/live/7sGrXwrGJcU?feature=share", "youtube",
     "https://www.youtube.com/watch?v=7sGrXwrGJcU", {"video_id": "7sGrXwrGJcU"}),
    ("https://www.youtube.com/embed/7sGrXwrGJcU", "youtube", "https://www.youtube.com/watch?v=7sGrXwrGJcU",
     {"video_id": "7sGrXwrGJcU"}),
    ("https://www.youtube.com/@inteligencialtda/live", "youtube", "https://www.youtube.com/@inteligencialtda/live",
     {"handle": "@inteligencialtda"}),
    ("youtube.com/@inteligencialtda", "youtube", "https://www.youtube.com/@inteligencialtda/live",
     {"handle": "@inteligencialtda"}),
    ("https://www.youtube.com/channel/UC1234567890abcdefghijAB/live", "youtube",
     "https://www.youtube.com/channel/UC1234567890abcdefghijAB/live", {"channel_id": "UC1234567890abcdefghijAB"}),
    ("https://kick.com/Gaules", "kick", "https://kick.com/gaules", {"channel": "gaules"}),
    ("https://www.kick.com/canal-legal/about", "kick", "https://kick.com/canal-legal", {"channel": "canal-legal"}),
])
def test_links_aceitos_saem_normalizados(raw, platform, url, extra):
    from clipador import livelink

    got = livelink.parse(raw)
    assert got["platform"] == platform and got["url"] == url
    for k, v in extra.items():
        assert got[k] == v
    assert got["url"].startswith("https://")


@pytest.mark.parametrize("raw, words", [
    ("", "Cole o link"),
    ("   ", "Cole o link"),
    ("ftp://twitch.tv/gaules", "https://"),
    ("javascript:alert(1)", "https://"),
    ("file:///C:/Windows/win.ini", "https://"),
    ("https://twitch.tv/gau les", "https://"),
    ("https://evil.com/twitch.tv/gaules", "Twitch, do YouTube ou do Kick"),
    ("https://twitch.tv.evil.com/gaules", "Twitch, do YouTube ou do Kick"),
    ("https://clips.twitch.tv/AlgumClipe", "Twitch, do YouTube ou do Kick"),
    ("https://user:senha@twitch.tv/gaules", "Twitch, do YouTube ou do Kick"),
    ("https://twitch.tv:8443/gaules", "Twitch, do YouTube ou do Kick"),
    ("https://www.facebook.com/gaming/gaules", "Twitch, do YouTube ou do Kick"),
    ("https://www.twitch.tv/", "canal da Twitch"),
    ("https://www.twitch.tv/directory/category/just-chatting", "canal da Twitch"),
    ("https://www.twitch.tv/x", "canal da Twitch"),
    ("https://www.twitch.tv/videos/2345678901", "já gravado"),
    ("https://www.twitch.tv/gaules/clip/AlgumClipe-abc", "já gravado"),
    ("https://player.twitch.tv/?video=v2345678901&parent=twitch.tv", "já gravado"),
    ("https://player.twitch.tv/?parent=twitch.tv", "canal da Twitch"),
    ("https://www.youtube.com/shorts/7sGrXwrGJcU", "Shorts"),
    ("https://www.youtube.com/watch?v=curto", "live do YouTube"),
    ("https://www.youtube.com/", "live do YouTube"),
    ("https://www.youtube.com/results?search_query=live", "live do YouTube"),
    ("https://www.youtube.com/@x/videos", "live do YouTube"),
    ("https://youtu.be/", "live do YouTube"),
    ("https://kick.com/", "canal do Kick"),
    ("https://kick.com/categories/just-chatting", "canal do Kick"),
    ("https://kick.com/video/0a1b2c3d", "já gravado"),
    ("https://kick.com/gaules/videos/0a1b2c3d", "já gravado"),
    ("https://kick.com/gaules/clips/clip_01", "já gravado"),
    ("https://www.twitch.tv/" + "a" * 3000, "https://"),
])
def test_links_recusados_com_mensagem_simples(raw, words):
    from clipador import livelink

    with pytest.raises(livelink.LinkError) as err:
        livelink.parse(raw)
    assert words in str(err.value)


# ----------------------------------------------------------------------------- POST /api/lives
def test_sessao_por_link_da_twitch_guarda_a_fonte_e_liga_o_chat(logged):
    live = _new_live(logged, source_kind="link", source_url="https://www.twitch.tv/Cellbit", source_label="")
    assert live["capture"] == {"kind": "link", "url": "https://www.twitch.tv/cellbit", "platform": "twitch",
                               "crop": None, "fps": 30, "channel": "cellbit"}
    assert live["source_label"] == "Twitch · cellbit"
    # sem chat_channel, o chat vem do canal do link e liga sozinho
    assert live["chat"] == {"platform": "twitch", "channel": "cellbit", "enabled": True, "status": "off",
                            "messages": 0, "suggestions": 0, "error": ""}
    # a sessão relida devolve a mesma fonte (a lista e o detalhe)
    assert logged.get(f"/api/lives/{live['id']}").json()["capture"] == live["capture"]
    assert logged.get("/api/lives").json()[0]["capture"] == live["capture"]


def test_link_da_twitch_respeita_o_chat_que_a_pessoa_escolheu(logged):
    off = _new_live(logged, source_kind="link", source_url="twitch.tv/gaules", chat_enabled=False)
    assert off["chat"]["channel"] == "gaules" and off["chat"]["enabled"] is False
    other = _new_live(logged, source_kind="link", source_url="twitch.tv/gaules", chat_channel="#Cellbit")
    assert other["chat"]["channel"] == "cellbit" and other["chat"]["enabled"] is True
    assert other["capture"]["channel"] == "gaules"


def test_link_do_youtube_e_do_kick_sem_chat(logged):
    yt = _new_live(logged, source_kind="link", source_url="https://youtu.be/7sGrXwrGJcU")
    assert yt["capture"]["platform"] == "youtube" and yt["capture"]["url"] == "https://www.youtube.com/watch?v=7sGrXwrGJcU"
    assert yt["capture"]["video_id"] == "7sGrXwrGJcU" and yt["source_label"] == "YouTube · 7sGrXwrGJcU"
    # o chat público do YouTube (só leitura) é ligado por padrão em live do YouTube
    assert yt["chat"]["platform"] == "youtube" and yt["chat"]["channel"] == "7sGrXwrGJcU"
    handle = _new_live(logged, source_kind="link", source_url="https://www.youtube.com/@inteligencialtda/live")
    assert handle["source_label"] == "YouTube · @inteligencialtda"
    kick = _new_live(logged, source_kind="link", source_url="https://kick.com/Gaules")
    assert kick["capture"]["platform"] == "kick" and kick["source_label"] == "Kick · gaules"
    assert kick["chat"] is None
    # chat da Twitch escolhido à mão continua valendo com live de outra plataforma
    both = _new_live(logged, source_kind="link", source_url="https://kick.com/gaules", chat_channel="gaules",
                     chat_enabled=True)
    assert both["chat"]["channel"] == "gaules" and both["chat"]["enabled"] is True


def test_modo_link_ignora_area_de_recorte(logged):
    live = _new_live(logged, source_kind="link", source_url="https://www.twitch.tv/gaules",
                     capture={"crop": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5}, "fps": 60})
    assert live["capture"]["crop"] is None and live["capture"]["fps"] == 60
    from clipador import live as live_mod
    from tests.test_gravacao_motor_v2 import _row

    assert live_mod.crop_filter(_row(live["id"]).capture) == ""


def test_link_invalido_nao_cria_sessao_nem_interrompe_a_atual(logged):
    current = _new_live(logged)
    pid = current["project_id"]
    base = {"project_id": pid, "title": "Live", "rights_confirmed": True, "source_kind": "link"}
    for url, words in (("", "Cole o link"), ("https://www.facebook.com/x", "Twitch, do YouTube ou do Kick"),
                       ("https://www.twitch.tv/videos/123456789", "já gravado"),
                       ("javascript:alert(1)", "https://")):
        r = logged.post("/api/lives", json={**base, "source_url": url})
        assert r.status_code == 400 and words in r.json()["detail"], (url, r.text)
    assert logged.post("/api/lives", json={**base, "source_kind": "outro"}).status_code == 422
    assert [x["id"] for x in logged.get("/api/lives").json()] == [current["id"]]
    assert logged.get(f"/api/lives/{current['id']}").json()["status"] == "recording"


def test_modo_tela_continua_igual(logged):
    # padrão "screen": a fonte de antes, sem "kind", chat desligado e o link ignorado
    live = _new_live(logged, source_url="https://www.twitch.tv/gaules")
    assert live["capture"] == {"crop": None, "fps": 30} and live["source_label"] == "Tela 1"
    assert live["chat"] is None
    chat = _new_live(logged, chat_channel="gaules")
    assert chat["chat"]["enabled"] is False
    screen = _new_live(logged, source_kind="screen", capture={"crop": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5}})
    assert screen["capture"] == {"crop": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5}, "fps": 30}


def test_sessao_por_link_retoma_com_a_mesma_fonte(logged):
    from clipador import live as live_mod

    live = _new_live(logged, source_kind="link", source_url="https://www.twitch.tv/gaules")
    live_mod.recover_interrupted()  # o backend reiniciou: a sessão fica "orphan"
    r = logged.post(f"/api/lives/{live['id']}/resume")
    assert r.status_code == 200 and r.json()["status"] == "recording"
    assert logged.get(f"/api/lives/{live['id']}").json()["capture"] == live["capture"]
