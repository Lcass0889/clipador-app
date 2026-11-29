"""Publicacao no padrao dos canais de cortes: titulos em CAIXA ALTA com o nome do streamer, corte longo horizontal,
espera depois da live (publish_delay_hours) e validacao por formato."""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from clipador.ai import llm, metadata
from clipador.ai.metadata import EMOJI_RE, generate_metadata, heuristic_metadata
from clipador.db import session_scope, utcnow
from clipador.media.ffmpeg import MediaInfo, probe
from clipador.media.render import render_clip
from clipador.models import Account, Clip, Job, Notification, Project, Publication, Video
from clipador.publish import scheduler, youtube
from clipador.publish.base import PublishRequest, platform_label, validate_for_platform
from clipador.publish.scheduler import (ScheduleError, autopilot_schedule, create_publication, earliest_publish_at,
                                        next_slot, slot_allowed, tick)
from clipador.security import encrypt_json
from tests.conftest import run_queue

GAULES = {"name": "Gaules", "handle": "gaules", "platform": "twitch", "official": False}
GAULES_OFICIAL = {**GAULES, "official": True}


def _meta(**kw) -> dict:
    args = dict(title="Ace no último round", hook_text="", reason="", transcript="que isso, olha o ace",
                game="Valorant", kind_label="Jogada impressionante", language="pt", streamer=GAULES,
                rights="third_party", title_style="cortes")
    args.update(kw)
    return generate_metadata(**args)


def _emoji_only_at_end(title: str) -> bool:
    found = list(EMOJI_RE.finditer(title))
    if not found:
        return True
    body = title.split(" | CORTES DO ")[0]
    return len(found) <= 2 and EMOJI_RE.sub("", body).rstrip() == body[:found[0].start()].rstrip()


# ----------------------------------------------------------------------------- titulos sem IA
def test_cortes_title_is_caps_with_the_streamer_name_and_official_suffix_only_on_official_channels():
    fan = _meta()
    title = fan["youtube"]["title"]
    assert title == "GAULES: ACE NO ÚLTIMO ROUND"  # caixa alta mantendo o acento
    assert "CORTES DO" not in title and "OFICIAL" not in title.upper()
    assert "canal de cortes não oficial" in fan["youtube"]["description"]  # credito de fa continua no fim

    official = _meta(streamer=GAULES_OFICIAL, rights="authorized", kind_label="Momento engraçado")
    t = official["youtube"]["title"]
    assert t == "GAULES: ACE NO ÚLTIMO ROUND 😂 | CORTES DO GAULES"  # emoji no fim do titulo, antes do sufixo
    assert _emoji_only_at_end(t) and len(t) <= 100
    assert official["tiktok"]["caption"].startswith("Ace no último round 😂")  # legenda: frase comum
    assert official["youtube"]["hashtags"][0] == "gaules"


def test_long_cortes_title_keeps_the_name_up_front_and_drops_the_suffix_before_cutting_words():
    long_title = ("Olha o que aconteceu quando o time inteiro resolveu correr pro bomb e no fim o Gaules ficou "
                  "sozinho contra cinco no último round da partida decisiva")
    out = _meta(title=long_title, streamer=GAULES_OFICIAL)
    title = out["youtube"]["title"]
    # sem IA o assunto e cortado em fim de palavra para o titulo ficar perto de 80 caracteres
    assert title.startswith("GAULES: OLHA O QUE ACONTECEU") and title.endswith(" | CORTES DO GAULES")
    assert len(title) <= 90
    assert title.split(" | ")[0].split()[-1] not in ("E", "DE", "DO", "O", "NO", "COM", "PRO")  # sem conectivo
    short = _meta(title="Ace", streamer=GAULES_OFICIAL)["youtube"]["title"]
    assert short == "GAULES: ACE | CORTES DO GAULES"
    ai_like = metadata._cortes_title(long_title + " e ainda virou o jogo 😂😂😂", who="Gaules", official=True,
                                     react=False, fallback="x")
    assert len(ai_like) <= 100 and ai_like.endswith("😂😂") and "CORTES DO" not in ai_like  # o sufixo sai primeiro
    assert ai_like.startswith("GAULES: OLHA O QUE ACONTECEU")

    # o nome tem que aparecer nos primeiros 40 caracteres; mais longe, entra na frente
    far = metadata._cortes_title("A jogada mais absurda de todos os tempos do CS feita pelo Gaules hoje",
                                 who="Gaules", official=False, react=False, fallback="x")
    assert far.startswith("GAULES: A JOGADA")
    near = metadata._cortes_title("Quando o Gaules pega o paninho na live", who="Gaules", official=False,
                                  react=False, fallback="x")
    assert near == "QUANDO O GAULES PEGA O PANINHO NA LIVE"


def test_normal_style_keeps_sentence_case_and_is_the_default_for_old_callers():
    old = generate_metadata(title="Ace no último round", hook_text="", reason="", transcript="que isso",
                            game="Valorant", kind_label="Jogada impressionante", language="pt", streamer=GAULES,
                            rights="third_party")
    assert old["youtube"]["title"] == "Gaules: Ace no último round"
    assert _meta(title_style="normal")["youtube"]["title"] == "Gaules: Ace no último round"
    no_streamer = heuristic_metadata(title="Clutch 1v3", transcript="", game="Valorant",
                                     kind_label="Jogada impressionante", language="pt", title_style="normal")
    assert no_streamer["youtube"]["title"] == "Clutch 1v3 | Valorant"
    caps = heuristic_metadata(title="Clutch 1v3", transcript="", game="Valorant",
                              kind_label="Jogada impressionante", language="pt", title_style="cortes")
    assert caps["youtube"]["title"] == "CLUTCH 1V3 | VALORANT"


def test_titles_never_quote_insults_nor_carry_profanity_or_fake_official_claims():
    insult = _meta(title='Gaules: "o fulano é um idiota"', kind_label="Momento engraçado")
    assert insult["youtube"]["title"] == "GAULES: MOMENTO ENGRAÇADO 😂"  # a citacao saiu inteira: titulo do tipo
    assert "idiota" not in insult["tiktok"]["caption"].lower()
    assert insult["tiktok"]["caption"].startswith("Gaules: Momento engraçado")
    swear = _meta(title="Gaules mandou um porra no chat", transcript="porra, que isso")
    assert "PORRA" not in swear["youtube"]["title"] and swear["youtube"]["title"].startswith("GAULES MANDOU UM")
    assert "p***a" in swear["youtube"]["description"]  # na descricao o palavrao fica mascarado
    fake = _meta(title="Corte oficial [OFICIAL] do clutch do chat de otário")
    assert "OFICIAL" not in fake["youtube"]["title"] and "OTÁRIO" not in fake["youtube"]["title"]
    assert not fake["youtube"]["title"].endswith(" DE")
    # canal oficial pode dizer que e oficial no texto, mas '[OFICIAL]' so vale no nome do canal
    ok = _meta(title="Clutch [OFICIAL]", streamer=GAULES_OFICIAL, rights="authorized")
    assert ok["youtube"]["title"] == "GAULES: CLUTCH | CORTES DO GAULES"


def test_horizontal_long_corte_packaging_without_ai():
    out = _meta(fmt="horizontal", hook_text="o ace mais limpo do ano", streamer={**GAULES, "official": True},
                rights="own")
    yt = out["youtube"]
    # corte longo: '{STREAMER} {TOPICO}' sem dois-pontos (no Short fica 'GAULES: ...')
    assert yt["title"] == "GAULES ACE NO ÚLTIMO ROUND | CORTES DO GAULES"
    assert yt["description"].startswith("🎥 Live completa: Gaules — https://twitch.tv/gaules\n\n")
    assert len(yt["hashtags"]) == 3
    assert out["cover_text"] == "O ACE MAIS LIMPO DO ANO" and 3 <= len(out["cover_text"].split()) <= 6
    # as legendas de Instagram/TikTok continuam com o credito no fim
    assert out["tiktok"]["caption"].endswith("https://twitch.tv/gaules")
    # assunto que comeca por pergunta, artigo ou aspas: dois-pontos depois do nome
    assert _meta(fmt="horizontal", title="Quando o time inteiro correu pro bomb")["youtube"]["title"] == \
        "GAULES: QUANDO O TIME INTEIRO CORREU PRO BOMB"
    assert _meta(fmt="horizontal", title='"Zywoo nunca tomou 13x0"')["youtube"]["title"] == \
        'GAULES: "ZYWOO NUNCA TOMOU 13X0"'
    # o nome ja no comeco (ate 40 caracteres) nao e repetido
    assert _meta(fmt="horizontal", title="Gaules alastrou o BT no war")["youtube"]["title"] == \
        "GAULES ALASTROU O BT NO WAR"

    react = _meta(fmt="horizontal", title="Gaules vê o Neymar jogando no Red Bull Five", react=True)
    assert react["youtube"]["title"] == "GAULES REAGE: NEYMAR JOGANDO NO RED BULL FIVE"  # sem o 'vê o' repetido
    auto = _meta(fmt="horizontal", title="Neymar no Red Bull Five", reason="o Gaules reage ao vídeo do Neymar")
    assert auto["youtube"]["title"].startswith("GAULES REAGE: NEYMAR NO RED BULL FIVE")
    assert _meta(fmt="horizontal", title_style="normal", react=True)["youtube"]["title"] == \
        "Gaules reage: Ace no último round"
    assert _meta(fmt="horizontal", title_style="normal", react=True, title="Gaules assiste ao jogo do Brasil")[
        "youtube"]["title"] == "Gaules reage: jogo do Brasil"
    assert _meta(fmt="horizontal", react=True, title="Gaules vê o que aconteceu")["youtube"]["title"] == \
        "GAULES REAGE: O QUE ACONTECEU"  # 'vê o que' nao perde o artigo da pergunta
    # react sem nome de streamer nao existe: fica o titulo comum em caixa alta
    assert heuristic_metadata(title="Neymar no five", transcript="", game="", kind_label="Reação",
                              language="pt", title_style="cortes", fmt="horizontal", react=True)[
        "youtube"]["title"] == "NEYMAR NO FIVE"
    # capa com menos de 3 palavras ganha o nome do streamer e, se ainda faltar, o jogo
    tiny = _meta(fmt="horizontal", title="Clutch")
    assert tiny["cover_text"] == "GAULES CLUTCH NO VALORANT" and len(tiny["cover_text"].split()) >= 3
    assert _meta(fmt="horizontal", title="Clutch", game="")["cover_text"] == "GAULES CLUTCH"
    cover = _meta(fmt="horizontal", hook_text='o chat chamou de "otário" e ele virou')["cover_text"]
    assert "OTÁRIO" not in cover and cover.startswith("O CHAT CHAMOU DE")


def test_vertical_cover_suggestion_follows_the_title_safety_rules():
    out = _meta(title='Gaules: "o fulano é um idiota" porra [OFICIAL]')
    assert "idiota" not in out["cover_text"].lower() and "porra" not in out["cover_text"].lower()
    assert "OFICIAL" not in out["cover_text"].upper()
    # estilo cortes: a capa em CAIXA ALTA como o titulo (TS-06)
    assert _meta(title="Ace no último round 😂")["cover_text"] == "ACE NO ÚLTIMO ROUND"
    assert _meta(title="Ace no último round 😂", title_style="normal")["cover_text"] == "Ace no último round"


# ----------------------------------------------------------------------------- titulos com IA (simulada)
@pytest.fixture
def fake_llm(monkeypatch):
    seen: dict = {}

    def install(answer: dict) -> dict:
        def complete_json(system, user, schema, **kw):
            seen.update(system=system, user=user)
            return json.loads(json.dumps(answer))

        monkeypatch.setattr(metadata.llm, "available", lambda *a, **k: True)
        monkeypatch.setattr(metadata.llm, "resolve", lambda *a, **k: llm.LLMInfo("anthropic", "fake", True))
        monkeypatch.setattr(metadata.llm, "complete_json", complete_json)
        return seen

    return install


def test_ai_cortes_title_is_normalised_and_captions_stay_safe(fake_llm):
    seen = fake_llm({
        "youtube": {"title": "gaules 😂 amassou o time no clutch [OFICIAL] #valorant 🔥🔥 | Cortes do Gaules",
                    "description": "Canal oficial de cortes do Gaules: clutch insano.", "hashtags": ["valorant"]},
        "instagram": {"caption": 'o chat chamou ele de "otário" e ele virou o round KKKK', "hashtags": ["cs2"]},
        "tiktok": {"caption": "que clutch, mano", "hashtags": []},
        "cover_text": "CLUTCH INSANO"})
    out = _meta()
    assert out["youtube"]["title"] == "GAULES AMASSOU O TIME NO CLUTCH 🔥🔥"  # ate 2 emojis, so no fim
    assert out["youtube"]["description"].startswith("Canal de cortes do Gaules: clutch insano.")
    assert "oficial" not in out["youtube"]["description"].split("\n\n")[0].lower()
    assert "otário" not in out["instagram"]["caption"] and "virou o round" in out["instagram"]["caption"]
    assert out["youtube"]["hashtags"][0] == "gaules" and out["source"] == "IA (anthropic:fake)"
    assert "CAIXA ALTA" in seen["user"] and "voz de quem assiste" in seen["user"]
    assert "NÃO oficial" in seen["user"] and "xingamentos" in seen["system"]

    # canal oficial: o sufixo e recolocado pelo Clipador
    official = _meta(streamer=GAULES_OFICIAL, rights="authorized")
    assert official["youtube"]["title"] == "GAULES AMASSOU O TIME NO CLUTCH 🔥🔥 | CORTES DO GAULES"
    assert "oficial (autorizado pelo streamer)" in seen["user"]


def test_ai_normal_style_keeps_the_original_request(fake_llm):
    seen = fake_llm({"youtube": {"title": "Clutch absurdo no Valorant", "description": "d", "hashtags": []},
                     "instagram": {"caption": "c", "hashtags": []}, "tiktok": {"caption": "t", "hashtags": []},
                     "cover_text": ""})
    out = _meta(title_style="normal")
    assert out["youtube"]["title"] == "Clutch absurdo no Valorant"
    assert "no máximo uma palavra em caixa alta" in seen["user"] and "CAIXA ALTA (mantenha" not in seen["user"]
    assert out["cover_text"]  # capa vazia da IA e completada pela heuristica


def test_ai_horizontal_react_long_corte(fake_llm):
    seen = fake_llm({
        "youtube": {"title": "Vídeo do Neymar no Red Bull Five", "description": "Gaules assiste ao Neymar.",
                    "hashtags": ["gaules", "neymar", "redbullfive", "futebol"]},
        "instagram": {"caption": "o Gaules vendo o Neymar", "hashtags": []},
        "tiktok": {"caption": "Gaules e o Neymar", "hashtags": []},
        "cover_text": "o neymar humilhou geral no five hoje sim"})
    out = _meta(fmt="horizontal", streamer=GAULES_OFICIAL, rights="authorized",
                reason="O Gaules reage ao vídeo do Neymar")
    yt = out["youtube"]
    assert yt["title"] == "GAULES REAGE: VÍDEO DO NEYMAR NO RED BULL FIVE | CORTES DO GAULES"
    assert yt["description"].startswith("Créditos: Gaules — https://twitch.tv/gaules\n\nGaules assiste")
    assert yt["hashtags"] == ["gaules", "neymar", "redbullfive"]  # a tag do streamer sai em minusculas
    assert out["cover_text"] == "O NEYMAR HUMILHOU GERAL NO FIVE"
    assert len(out["cover_text"].split()) <= 6 and len(out["cover_text"]) <= 40
    assert "corte LONGO" in seen["user"] and "3 a 6 palavras" in seen["user"] and "REAGE" in seen["user"]


def test_ai_horizontal_title_without_the_name_gets_the_streamer_up_front(fake_llm):
    answer = {"youtube": {"title": "amassou o time no clutch 😂", "description": "d", "hashtags": []},
              "instagram": {"caption": "c", "hashtags": []}, "tiktok": {"caption": "t", "hashtags": []},
              "cover_text": "CLUTCH"}
    seen = fake_llm(answer)
    out = _meta(fmt="horizontal")
    assert out["youtube"]["title"] == "GAULES AMASSOU O TIME NO CLUTCH 😂"
    assert out["cover_text"] == "GAULES CLUTCH NO VALORANT"
    assert "'NOME ASSUNTO'" in seen["user"] and "REAGE" not in seen["user"]
    fake_llm({**answer, "youtube": {**answer["youtube"], "title": "o time inteiro correu pro bomb"}})
    assert _meta(fmt="horizontal")["youtube"]["title"] == "GAULES: O TIME INTEIRO CORREU PRO BOMB"
    assert _meta(fmt="vertical")["youtube"]["title"] == "GAULES: O TIME INTEIRO CORREU PRO BOMB"
    assert len(_meta(fmt="horizontal")["youtube"]["title"]) <= 100


# ----------------------------------------------------------------------------- validacao por formato
def _info(duration: float, w: int, h: int) -> MediaInfo:
    return MediaInfo(duration=duration, width=w, height=h, fps=30.0, has_video=True, has_audio=True,
                     video_codec="h264", audio_codec="aac", size_bytes=50 * 1024 ** 2, format_name="mp4")


def test_long_horizontal_corte_is_a_regular_youtube_video_but_tiktok_and_instagram_limits_hold():
    wide = _info(1500, 1920, 1080)  # 25 min
    assert any("horizontal" in p for p in validate_for_platform("youtube", wide))  # como Short: recusa
    assert validate_for_platform("youtube", wide, fmt="horizontal") == []
    tk = validate_for_platform("tiktok", wide, fmt="horizontal")
    ig = validate_for_platform("instagram", wide, fmt="horizontal")
    assert any("600 s" in p and "Corte longo" in p for p in tk) and any("900 s" in p for p in ig)
    eleven = _info(660, 1920, 1080)
    assert validate_for_platform("instagram", eleven, fmt="horizontal") == []
    assert validate_for_platform("tiktok", eleven, fmt="horizontal")
    assert validate_for_platform("youtube", _info(13 * 3600, 1920, 1080), fmt="horizontal")  # passa de 12 h
    # vertical continua com as regras de Short
    assert any("180 s" in p for p in validate_for_platform("youtube", _info(200, 1080, 1920)))
    assert platform_label("youtube", "horizontal") == "YouTube"
    assert platform_label("youtube") == "YouTube Shorts" and platform_label("tiktok", "horizontal") == "TikTok"


@respx.mock
def test_youtube_upload_of_a_long_corte_has_no_shorts_text(tmp_path):
    video = tmp_path / "longo.mp4"
    video.write_bytes(b"\x00" * 2048)
    init = respx.post(youtube.UPLOAD_URL).mock(return_value=httpx.Response(
        200, headers={"Location": "https://upload.example/longo"}))
    respx.put("https://upload.example/longo").mock(return_value=httpx.Response(201, json={"id": "LONG1"}))
    req = PublishRequest(video_path=video, cover_path=None, title="", description="Corte longo #shorts da live",
                         hashtags=["Shorts", "gaules", "cs2"], options={}, duration=1500.0, fmt="horizontal")
    with httpx.Client() as http:
        result = youtube.publish({"access_token": "t"}, req, {}, lambda s: None, lambda f, l: None, http)
    assert result.url == "https://www.youtube.com/watch?v=LONG1"
    body = json.loads(init.calls[0].request.content)
    assert body["snippet"]["title"] == "Corte"
    assert "#shorts" not in body["snippet"]["description"].lower() and "#gaules #cs2" in body["snippet"]["description"]
    assert [t.lower() for t in body["snippet"]["tags"]] == ["gaules", "cs2"]
    # um Short continua com o link /shorts e sem mexer na descricao
    assert youtube._result("V1").url == "https://www.youtube.com/shorts/V1"
    with httpx.Client() as http:
        resumed = youtube.publish({"access_token": "t"}, req, {"video_id": "LONG1"}, lambda s: None,
                                  lambda f, l: None, http)
    assert resumed.url.endswith("watch?v=LONG1")


# ----------------------------------------------------------------------------- agenda
@pytest.fixture(scope="module")
def rendered(tiny_video, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("render_pub")
    return render_clip(tiny_video, 0.0, 6.0, {"layout": "fill", "words": []}, out, basename="c").output


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(youtube, "fetch_metrics", lambda token, ids, http: {})
    # a conferencia periodica das contas tambem nao pode tocar a rede
    from clipador.publish import instagram as _ig, tiktok as _tt
    monkeypatch.setattr(youtube, "check", lambda token, http: [])
    monkeypatch.setattr(_ig, "check", lambda token, ig_id, http: [])
    monkeypatch.setattr(_tt, "check", lambda token, http: [])


def _world(path: Path, *, delay: float | None = None, plan: dict | None = None, platform: str = "youtube") -> dict:
    with session_scope() as db:
        prefs = {"variant_min_days": 7}
        if delay is not None:
            prefs["publish_delay_hours"] = delay
        p = Project(name="P", prefs=prefs)
        db.add(p)
        db.flush()
        v = Video(project_id=p.id, title="live", path="x", duration=600)
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=p.id, start=0, end=6, title="Corte", status="rendered",
                 approval="approved", output_path=str(path), output_duration=6.0, content_hash=f"h-{v.id}",
                 plan=plan or {}, meta={"youtube": {"title": "GAULES: ACE", "description": "d", "hashtags": []}})
        a = Account(platform=platform, external_id=f"UC{v.id}", username="canal", label="Meu canal",
                    token_enc=encrypt_json({"access_token": "tok", "refresh_token": "ref", "expires_at": 9e12}),
                    timezone="America/Sao_Paulo", slots=["12:00", "18:00"], weekdays=list(range(7)),
                    daily_limit=5, min_interval_minutes=60, auto_publish=True)
        db.add_all([c, a])
        db.flush()
        return {"project": p.id, "video": v.id, "clip": c.id, "account": a.id}


def test_publish_delay_moves_scheduling_after_the_wait_and_refuses_earlier_dates(rendered):
    w = _world(rendered, delay=24)
    with session_scope() as db:
        clip, acc, video = db.get(Clip, w["clip"]), db.get(Account, w["account"]), db.get(Video, w["video"])
        earliest = earliest_publish_at(db, clip)
        assert earliest == video.created_at + timedelta(hours=24)
        assert next_slot(db, acc, clip=clip) >= earliest
        assert next_slot(db, acc) < earliest  # sem o corte, a conta segue so o proprio calendario
        with pytest.raises(ScheduleError, match=r"24 h depois da live.*a partir de \d\d/\d\d/\d{4} às \d\d:\d\d"):
            create_publication(db, clip, platform="youtube", account=acc, when=utcnow() + timedelta(hours=2))
        with pytest.raises(ScheduleError, match="24 h depois da live"):  # exportacao manual com data tambem
            create_publication(db, clip, platform="youtube", account=None, when=utcnow() + timedelta(hours=1),
                               mode="manual")
        pub = create_publication(db, clip, platform="youtube", account=acc, when=None)
        assert pub.scheduled_at >= earliest
        # remarcar para antes da espera (PATCH da publicacao usa slot_allowed com ignore_id)
        assert "depois da live" in slot_allowed(db, acc, utcnow() + timedelta(hours=3), ignore_id=pub.id)
        assert slot_allowed(db, acc, earliest + timedelta(hours=5), ignore_id=pub.id) == ""
        pub.status, pub.dedupe_key = "cancelled", f"{pub.dedupe_key}:cancelled:{pub.id}"
        db.flush()
        explicit = create_publication(db, clip, platform="youtube", account=acc, when=earliest + timedelta(hours=1))
        assert explicit.scheduled_at == earliest + timedelta(hours=1)
        manual = create_publication(db, clip, platform="tiktok", account=None, when=None, mode="manual")
        assert manual.scheduled_at is None  # pacote manual sem data continua livre


def test_no_delay_keeps_the_old_calendar_and_the_cap_is_168_hours(rendered):
    w = _world(rendered)
    with session_scope() as db:
        clip = db.get(Clip, w["clip"])
        assert earliest_publish_at(db, clip) is None
        pub = create_publication(db, clip, platform="youtube", account=db.get(Account, w["account"]),
                                 when=utcnow() + timedelta(minutes=10))
        assert pub.status == "scheduled"
        db.get(Project, w["project"]).prefs = {"publish_delay_hours": 999}
        db.flush()
        assert scheduler.publish_delay_hours(db, clip) == 168
        db.get(Project, w["project"]).prefs = {"publish_delay_hours": "x"}
        db.flush()
        assert earliest_publish_at(db, clip) is None


def test_autopilot_and_the_ticker_wait_for_the_delay(rendered, monkeypatch):
    w = _world(rendered, delay=48)
    with session_scope() as db:
        clip = db.get(Clip, w["clip"])
        created = autopilot_schedule(db, clip)
        assert len(created) == 1 and created[0].scheduled_at >= earliest_publish_at(db, clip)
        created[0].scheduled_at = utcnow() - timedelta(minutes=1)  # ex.: agendado antes de a espera mudar
        pub_id = created[0].id
    assert tick()["queued"] == 0  # a espera ainda nao acabou: fica agendado
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "scheduled"
        # "Tentar de novo" antes da hora: a tarefa aguarda sem enviar nada
        from clipador.jobs.queue import enqueue

        enqueue(db, "publication.publish", {"publication_id": pub_id})
    sent = []
    monkeypatch.setattr(youtube, "publish", lambda *a, **k: sent.append(1))
    run_queue()
    with session_scope() as db:
        job = db.scalars(select(Job).where(Job.type == "publication.publish")).one()
        assert sent == [] and job.status == "queued" and job.run_after > utcnow() + timedelta(hours=5)
        assert db.get(Publication, pub_id).status == "scheduled"
        db.delete(job)
        db.get(Video, w["video"]).created_at = utcnow() - timedelta(hours=49)  # a espera passou
    assert tick()["queued"] == 1


def test_horizontal_clip_is_scheduled_and_published_as_a_regular_youtube_video(tiny_video, monkeypatch):
    horizontal = _world(tiny_video, plan={"format": "horizontal"})  # 640x360: o arquivo e horizontal
    vertical_plan = _world(tiny_video)
    with session_scope() as db:
        with pytest.raises(ScheduleError, match="horizontal"):
            create_publication(db, db.get(Clip, vertical_plan["clip"]), platform="youtube",
                               account=db.get(Account, vertical_plan["account"]), when=None)
        pub = create_publication(db, db.get(Clip, horizontal["clip"]), platform="youtube",
                                 account=db.get(Account, horizontal["account"]), when=None)
        pub.scheduled_at = utcnow() - timedelta(minutes=1)
        pub_id = pub.id
    seen = []

    def fake_publish(token, req, state, save_state, progress, http):
        seen.append((req.fmt, req.title))
        return youtube._result("LONG9", req.fmt)

    monkeypatch.setattr(youtube, "publish", fake_publish)
    assert tick()["queued"] == 1
    assert [s for n, s in run_queue() if n == "publication.publish"] == ["succeeded"]
    assert seen == [("horizontal", "GAULES: ACE")]
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "published" and pub.external_url == "https://www.youtube.com/watch?v=LONG9"
        titles = [n.title for n in db.scalars(select(Notification)).all()]
        assert any(t.startswith("Publicado em YouTube:") for t in titles)
        assert not any("YouTube Shorts" in t for t in titles)


def test_manual_package_names_the_long_corte_platform(tiny_video):
    w = _world(tiny_video, plan={"format": "horizontal"})
    with session_scope() as db:
        pub = create_publication(db, db.get(Clip, w["clip"]), platform="youtube", account=None, when=None,
                                 mode="manual")
        text = (Path(pub.remote_state["export_dir"]) / "texto.txt").read_text(encoding="utf-8")
    assert text.startswith("Plataforma: YouTube\n") and "Shorts" not in text.split("\n")[0]
    assert probe(tiny_video).width > probe(tiny_video).height
    assert re.search(r"Título:\nGAULES: ACE", text)


# ----------------------------------------------------------------------------- revisao: casos de borda
def test_short_streamer_names_match_whole_words_only():
    ed = {"name": "Ed", "handle": "ed", "platform": "twitch", "official": False}

    def title(**kw) -> str:
        args = dict(title="A queda do time", transcript="", game="CS2", kind_label="Jogada impressionante",
                    language="pt", streamer=ed, title_style="cortes")
        args.update(kw)
        return heuristic_metadata(**args)["youtube"]["title"]

    # 'ED' dentro de 'QUEDA' ou 'EDSON' nao e o nome do streamer: o nome entra na frente
    assert title() == "ED: A QUEDA DO TIME"
    assert title(title="Edson fez o ace") == "ED: EDSON FEZ O ACE"
    assert title(title="Edson fez o ace", fmt="horizontal", react=True) == "ED REAGE: EDSON FEZ O ACE"
    assert title(title="Ed fez o ace", fmt="horizontal") == "ED FEZ O ACE"
    assert title(title_style="normal", title="Edson fez") == "Ed: Edson fez"
    assert heuristic_metadata(title="Edinho clutch", transcript="", game="", kind_label="Jogada", language="pt",
                              streamer=ed, title_style="cortes", fmt="horizontal")["cover_text"] == "ED EDINHO CLUTCH"


def test_react_is_only_detected_when_the_streamer_watches_something():
    # "reagiu mal" e "o chat reagiu" sao reacoes a um lance: nada de "GAULES REAGE: ..."
    assert _meta(fmt="horizontal", title="Gaules reagiu mal à derrota")["youtube"]["title"] == \
        "GAULES REAGIU MAL À DERROTA"
    assert not _meta(fmt="horizontal", title="Clutch no fim",
                     reason="O chat reagiu em massa")["youtube"]["title"].startswith("GAULES REAGE")
    assert not _meta(fmt="horizontal", title="Clutch no fim",
                     reason="o chat reage ao clutch")["youtube"]["title"].startswith("GAULES REAGE")
    assert _meta(fmt="horizontal", title="Neymar no five",
                 hook_text="o Gaules reage ao vídeo")["youtube"]["title"] == "GAULES REAGE: NEYMAR NO FIVE"
    assert _meta(fmt="horizontal", title="Neymar no five", reason="React do vídeo")["youtube"]["title"] == \
        "GAULES REAGE: NEYMAR NO FIVE"


def test_long_youtube_message_never_says_shorts_and_fractional_delay_uses_comma(rendered):
    over = validate_for_platform("youtube", _info(13 * 3600, 1920, 1080), fmt="horizontal")
    assert len(over) == 1 and "no YouTube o máximo é 720 min; divida em partes." in over[0]
    assert "Shorts" not in over[0] and "publique no YouTube" not in over[0]
    w = _world(rendered, delay=1.5)
    with session_scope() as db:
        clip = db.get(Clip, w["clip"])
        with pytest.raises(ScheduleError, match=r"só libera cortes 1,5 h depois da live"):
            create_publication(db, clip, platform="youtube", account=db.get(Account, w["account"]),
                               when=utcnow() + timedelta(minutes=30))
