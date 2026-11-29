"""Pesquisa de referencias, pontuacao, perfis derivados e selecao de cortes (sem rede e sem IA)."""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pytest
from sqlalchemy import select

from clipador.ai.selection import SelectionPrefs, select_clips, sentence_bounds, snap
from clipador.ai.transcribe import Transcript
from clipador.db import session_scope, utcnow
from clipador.media.analysis import Signals
from clipador.models import EditingProfile, ReferenceVideo
from clipador.profiles import BASE_PROFILES, effective_values, features_used, find_profile
from clipador.research import service
from clipador.research.youtube import QuotaExceeded, ResearchError, YouTubeData, parse_duration
from tests.conftest import run_queue


class FakeYouTube:
    """Imita o cliente da API com um canal enorme 'na media' e um canal pequeno com um sucesso fora da curva."""

    def __init__(self):
        self.searches = 0
        now = utcnow()
        self.videos_db = {}
        for i in range(8):  # canal grande: videos com desempenho normal para o proprio canal
            self.videos_db[f"big{i}"] = self._v(f"big{i}", "BIG", f"Highlights ranked {i} clutch", 900_000, 20_000,
                                                 now - timedelta(days=20), 28 + i)
        self.videos_db["small_hit"] = self._v("small_hit", "SMALL", "CLUTCH 1v4 insano 😱 #valorant", 400_000,
                                              45_000, now - timedelta(days=4), 22)
        for i in range(6):
            self.videos_db[f"fun{i}"] = self._v(f"fun{i}", f"FUN{i}", f"Fail engraçado kkk {i}", 80_000 + i * 9000,
                                                6000, now - timedelta(days=10), 14 + i)
        self.videos_db["long"] = self._v("long", "X", "Gameplay completo", 5_000_000, 1000, now, 900)
        self.history = {"BIG": [900_000] * 12, "SMALL": [3000, 4000, 2500, 5000, 3500, 4200, 400_000]}

    @staticmethod
    def _v(vid, channel, title, views, likes, published, duration):
        return {"id": vid, "title": title, "description": "", "tags": [], "channel_id": channel,
                "channel_title": channel, "published_at": published, "language": "pt", "duration": float(duration),
                "views": views, "likes": likes, "comments": likes // 20, "thumbnail": ""}

    def search(self, q, **kw):
        self.searches += 1
        return list(self.videos_db)

    def videos(self, ids):
        out = []
        for i in ids:
            if i in self.videos_db:
                out.append(dict(self.videos_db[i]))
            elif i.startswith("hist:"):
                _, ch, n = i.split(":")
                out.append(self._v(i, ch, "antigo", self.history[ch][int(n)], 10, utcnow(), 30))
        return out

    def channels(self, ids):
        subs = {"BIG": 5_000_000, "SMALL": 2_000}
        return {c: {"subs": subs.get(c, 50_000), "uploads": f"UU{c}"} for c in ids}

    def recent_upload_ids(self, playlist, limit=30):
        ch = playlist[2:]
        return [f"hist:{ch}:{n}" for n in range(len(self.history.get(ch, [])))]


def test_iso_duration_parsing():
    assert parse_duration("PT45S") == 45 and parse_duration("PT1M5S") == 65 and parse_duration("PT2H") == 7200


def test_score_does_not_favor_big_channels():
    items = [
        {"views": 900_000, "views_per_day": 45_000, "engagement_rate": 0.02, "outlier_ratio": 1.0},
        {"views": 400_000, "views_per_day": 100_000, "engagement_rate": 0.11, "outlier_ratio": 95.0},
        {"views": 90_000, "views_per_day": 9_000, "engagement_rate": 0.07, "outlier_ratio": None, "subs_ratio": 1.8},
    ]
    service.score_batch(items)
    assert items[1]["score"] > items[0]["score"]  # o sucesso fora da curva do canal pequeno vence
    assert set(items[0]["score_parts"]) == {"velocidade", "relativo_ao_canal", "engajamento", "volume"}


def test_refresh_stores_public_data_and_derives_profiles():
    fake = FakeYouTube()
    result = service.refresh_references("valorant", "pt", client=fake)
    assert result["game"] == "Valorant" and result["kept"] >= 9 and fake.searches == 3
    with session_scope() as db:
        refs = db.scalars(select(ReferenceVideo).order_by(ReferenceVideo.score.desc())).all()
        ids = [r.external_id for r in refs]
        assert "long" not in ids  # mais de 3 min nao e Short
        assert ids[0] == "small_hit"
        top = refs[0]
        assert top.outlier_ratio and top.outlier_ratio > 50 and top.url == "https://www.youtube.com/shorts/small_hit"
        assert sum(1 for r in refs if r.channel_id == "BIG") <= service.MAX_PER_CHANNEL  # um canal nao domina
        assert top.features["title_emoji"] and top.category == "competitive"
        assert {r.category for r in refs} >= {"competitive", "funny"}

        funny = db.scalars(select(EditingProfile).where(EditingProfile.key == "funny",
                                                        EditingProfile.game == "Valorant")).one()
        assert funny.sample_size == 6 and funny.analyzed_at is not None and len(funny.reference_ids) == 6
        target = funny.derived["duration.target"]
        assert target["apply"] and target["n"] == 6 and "hipótese" in target["confidence"]
        values = effective_values(funny, "funny")
        assert values["duration"]["target"] == target["value"] != BASE_PROFILES["funny"]["duration"]["target"]
        assert values["captions"]["font"] == BASE_PROFILES["funny"]["captions"]["font"]  # o resto vem da base
        used = features_used(funny, "funny")
        assert any(f["source"] == "referências" and f["sample"] == 6 for f in used)

        comp = db.scalars(select(EditingProfile).where(EditingProfile.key == "competitive",
                                                       EditingProfile.game == "Valorant")).one()
        # poucas referencias: o padrao e mostrado, mas nao aplicado
        assert comp.sample_size == 3 and not comp.derived["duration.target"]["apply"]
        assert "insuficiente" in comp.derived["duration.target"]["confidence"]
        assert effective_values(comp, "competitive")["duration"] == BASE_PROFILES["competitive"]["duration"]
        # perfil especifico do jogo e preferido; sem amostra, cai no generico
        assert find_profile(db, "funny", "Valorant", "pt").id == funny.id
        assert find_profile(db, "horror", "Valorant", "pt").game == ""


def test_profile_switches_chosen_by_the_user_survive_a_refresh(logged):
    """Ligar/desligar um padrao e uma escolha do usuario: a proxima atualizacao das referencias nao a desfaz."""
    service.refresh_references("valorant", "pt", client=FakeYouTube())

    def profile(key: str) -> EditingProfile:
        with session_scope() as db:
            return db.scalars(select(EditingProfile).where(EditingProfile.key == key,
                                                           EditingProfile.game == "Valorant")).one()

    funny, comp = profile("funny"), profile("competitive")
    assert funny.derived["duration.target"]["apply"] is True  # amostra suficiente: ligado por padrao
    assert comp.derived["duration.target"]["apply"] is False  # amostra insuficiente: desligado por padrao
    assert not any("pattern_" in path for path in funny.derived)  # chaves fixas, nao por posicao
    assert {path for path in comp.derived if path.startswith("title.")} == {"title.length", "title.hashtags"}
    off = logged.patch(f"/api/profiles/{funny.id}", json={"derived_apply": {"duration.target": False,
                                                                             "title.length": False}})
    on = logged.patch(f"/api/profiles/{comp.id}", json={"derived_apply": {"duration.target": True}})
    assert off.status_code == 200 and on.status_code == 200
    assert off.json()["values"]["duration"]["target"] == BASE_PROFILES["funny"]["duration"]["target"]

    for _ in range(2):  # atualizacao automatica (a cada N dias) ou pelo botao: o mesmo caminho
        service.refresh_references("valorant", "pt", client=FakeYouTube())
        funny, comp = profile("funny"), profile("competitive")
        assert funny.derived["duration.target"]["apply"] is False
        assert funny.derived["title.length"]["apply"] is False
        assert funny.derived["duration.min"]["apply"] is True  # o que nao foi mexido segue o padrao
        assert effective_values(funny, "funny")["duration"]["target"] == BASE_PROFILES["funny"]["duration"]["target"]
        assert comp.derived["duration.target"]["apply"] is True
        assert "insuficiente" in comp.derived["duration.target"]["confidence"]  # a evidencia continua visivel
        assert effective_values(comp, "competitive")["duration"]["target"] == comp.derived["duration.target"]["value"]
    # e a escolha pode ser desfeita depois
    logged.patch(f"/api/profiles/{funny.id}", json={"derived_apply": {"duration.target": True}})
    service.rebuild_profiles("Valorant", "pt")
    assert profile("funny").derived["duration.target"]["apply"] is True


def test_game_names_match_whole_words_only():
    from clipador.ai import games

    for text in ("Eliminei um... Terminei, vamo pra zona", "partida frustrante.mp4 partida frustrante",
                 "qual o valor disso", "vou adotar um cachorro", "kkk lol", "meus pés doem", "this one is mine",
                 "cod ff"):
        assert games.match_known(text) == ("", 0.0), text
    assert games.match_known("fortnite ranked") == ("Fortnite", 0.6)
    assert games.match_known("Free Fire rush")[0] == "Free Fire"
    assert games.match_known("rust") == ("Rust", 0.6)  # nome e apelido iguais contam uma vez so
    assert games.match_known("NBA 2K25 - jogada do ano")[0] == "NBA 2K"
    assert games.match_known("Baldurs Gate 3 parte 4")[0] == "Baldur's Gate 3"
    assert games.match_known("Pokémon: capturei um lendário")[0] == "Pokémon"
    # os apelidos curtos continuam valendo para o nome DIGITADO pelo usuario
    assert games.canonical("lol") == "League of Legends" and games.canonical("mine") == "Minecraft"


def test_game_is_not_guessed_from_ordinary_words_in_speech():
    from clipador.ai import games

    recording = {"filename": "2026-11-10 21-33-02.mp4", "title": "2026-11-10 21-33-02"}
    found = games.identify_game(**recording, transcript_text="Eliminei um... Terminei, vamo pra zona")
    assert (found["game"], found["source"], found["confidence"]) == ("", "", 0.0)
    assert games.identify_game(filename="partida frustrante.mp4", title="partida frustrante",
                               transcript_text="")["game"] == ""
    # uma mencao solta na fala nao basta; duas viram sugestao, que o painel pede para confirmar
    once = games.identify_game(**recording, transcript_text="isso aqui parece fortnite, mas não é")
    assert once["game"] == ""
    twice = games.identify_game(**recording, transcript_text="bora de fortnite hoje... esse fortnite tá difícil")
    assert twice["game"] == "Fortnite" and twice["source"] == "ai" and "confirme" in twice["evidence"]
    by_name = games.identify_game(filename="fortnite_ranked.mp4", title="fortnite_ranked", transcript_text="")
    assert by_name["game"] == "Fortnite" and by_name["source"] == "heuristic"
    assert games.identify_game(**recording, transcript_text="", project_game="valo")["game"] == "Valorant"


def test_old_reference_data_is_purged_after_30_days():
    with session_scope() as db:
        db.add(ReferenceVideo(external_id="velho", url="u", fetched_at=utcnow() - timedelta(days=31)))
        db.add(ReferenceVideo(external_id="novo", url="u", fetched_at=utcnow() - timedelta(days=3)))
    assert service.purge_old_references() == 1
    with session_scope() as db:
        assert [r.external_id for r in db.scalars(select(ReferenceVideo)).all()] == ["novo"]


def _age_references(*external_ids: str) -> None:
    """Faz as referencias indicadas (ou todas) parecerem pesquisadas ha 31 dias."""
    with session_scope() as db:
        q = select(ReferenceVideo)
        if external_ids:
            q = q.where(ReferenceVideo.external_id.in_(external_ids))
        for row in db.scalars(q).all():
            row.fetched_at = utcnow() - timedelta(days=31)


def _assert_back_to_editorial_base(game: str) -> None:
    """Nenhum perfil do jogo guarda mais nada tirado das referencias, e os cortes voltam a usar a base."""
    with session_scope() as db:
        rows = db.scalars(select(EditingProfile).where(EditingProfile.game == game)).all()
        assert len(rows) == len(BASE_PROFILES)
        for row in rows:
            assert (row.sample_size, row.reference_ids, row.derived) == (0, [], {}), row.key
        for key, base in BASE_PROFILES.items():
            chosen = find_profile(db, key, game, "pt")
            assert chosen.game == "" and effective_values(chosen, key) == base, key  # perfil generico


def test_purge_also_drops_what_the_profiles_derived_from_the_purged_references():
    """A regra dos 30 dias vale tambem para o que foi calculado: titulos, hashtags e medianas nao podem
    continuar no perfil (nem ser aplicados aos cortes) depois que as referencias de origem foram apagadas."""
    service.refresh_references("fortnite", "pt", client=FakeYouTube())
    with session_scope() as db:
        funny = find_profile(db, "funny", "Fortnite", "pt")
        assert funny.game == "Fortnite" and funny.sample_size == 6
        assert effective_values(funny, "funny")["duration"] != BASE_PROFILES["funny"]["duration"]

    # metade das referencias do perfil vence: ele e refeito so com as que continuam gravadas
    _age_references("fun0", "fun1", "fun2")
    assert service.purge_old_references() == 3
    with session_scope() as db:
        left = {r.id for r in db.scalars(select(ReferenceVideo).where(ReferenceVideo.category == "funny")).all()}
        funny = find_profile(db, "funny", "Fortnite", "pt")
        assert funny.game == "Fortnite" and funny.sample_size == 3 and set(funny.reference_ids) == left
        assert "insuficiente" in funny.derived["duration.target"]["confidence"]
        assert effective_values(funny, "funny")["duration"] == BASE_PROFILES["funny"]["duration"]
        comp = find_profile(db, "competitive", "Fortnite", "pt")
        assert comp.sample_size == 3  # quem nao perdeu referencia fica como estava

    # o resto vence: nada do que veio do YouTube sobra, nem nas referencias nem nos perfis
    _age_references()
    assert service.purge_old_references() == 6
    with session_scope() as db:
        assert db.scalars(select(ReferenceVideo)).all() == []
    _assert_back_to_editorial_base("Fortnite")
    assert service.purge_old_references() == 0  # e nao ha mais nada a refazer


def test_cleanup_job_resets_profiles_orphaned_by_an_earlier_purge():
    """Bancos em que a limpeza antiga ja apagou as referencias e deixou o perfil para tras se consertam sozinhos."""
    from sqlalchemy import delete

    from clipador.jobs.queue import enqueue

    service.refresh_references("fortnite", "pt", client=FakeYouTube())
    with session_scope() as db:
        db.execute(delete(ReferenceVideo))
        assert find_profile(db, "funny", "Fortnite", "pt").sample_size == 6  # o perfil orfao continuava valendo
        enqueue(db, "maintenance.cleanup", {})
    assert run_queue() == [("maintenance.cleanup", "succeeded")]
    _assert_back_to_editorial_base("Fortnite")


def test_refreshing_one_game_resets_another_whose_references_expired():
    """A pesquisa de um jogo tambem dispara a limpeza: o perfil de OUTRO jogo, que nao e recalculado nessa
    hora, nao pode ficar com dados das referencias que acabaram de ser apagadas."""
    service.refresh_references("fortnite", "pt", client=FakeYouTube())
    _age_references()
    other = FakeYouTube()  # videos diferentes: os do Fortnite nao sao encontrados (nem atualizados) de novo
    other.videos_db = {f"val_{vid}": {**video, "id": f"val_{vid}"} for vid, video in other.videos_db.items()}
    result = service.refresh_references("valorant", "pt", client=other)
    assert result["profiles"]["funny"] == 6
    with session_scope() as db:
        refs = db.scalars(select(ReferenceVideo)).all()
        assert refs and {r.game for r in refs} == {"Valorant"}
        funny = find_profile(db, "funny", "Valorant", "pt")
        assert funny.game == "Valorant" and funny.sample_size == 6
        assert set(funny.reference_ids) <= {r.id for r in refs}
    _assert_back_to_editorial_base("Fortnite")


def test_cleanup_racing_a_refresh_of_the_same_game_cannot_empty_its_fresh_profile(monkeypatch):
    """A limpeza (a cada 12 h) e a pesquisa de um jogo rodam em threads diferentes. A limpeza le as referencias
    do jogo (todas vencidas: nenhuma sobra) e, antes de gravar o perfil vazio, a pesquisa grava referencias novas
    e recalcula o perfil. O perfil vazio nao pode ser gravado por cima: o jogo ficaria na base editorial, com
    referencias novas no banco, ate a pesquisa seguinte."""
    import threading
    from contextlib import contextmanager

    service.refresh_references("fortnite", "pt", client=FakeYouTube())
    _age_references()
    real_scope = service.session_scope
    about_to_write, resume = threading.Event(), threading.Event()

    @contextmanager
    def paused_before_writing():
        with real_scope() as db:
            yield db
            # a limpeza ja leu as referencias e calculou o perfil vazio; para aqui, um instante antes de gravar
            if threading.current_thread() is cleanup and any(isinstance(o, EditingProfile) for o in db.dirty):
                about_to_write.set()
                assert resume.wait(20)

    monkeypatch.setattr(service, "session_scope", paused_before_writing)
    fresh = FakeYouTube()  # videos novos: os antigos venceram e nao sao encontrados de novo
    fresh.videos_db = {f"novo_{vid}": {**video, "id": f"novo_{vid}"} for vid, video in fresh.videos_db.items()}
    cleanup = threading.Thread(target=service.purge_old_references)
    research = threading.Thread(target=service.refresh_references, args=("fortnite", "pt"), kwargs={"client": fresh})
    cleanup.start()
    assert about_to_write.wait(20)
    research.start()
    research.join(1.0)  # a pesquisa grava as referencias novas e espera a limpeza terminar para recalcular
    resume.set()
    cleanup.join(20)
    research.join(20)
    assert not cleanup.is_alive() and not research.is_alive()
    with session_scope() as db:
        refs = db.scalars(select(ReferenceVideo)).all()
        assert len(refs) == 9 and {r.game for r in refs} == {"Fortnite"}
        funny = find_profile(db, "funny", "Fortnite", "pt")
        assert funny.game == "Fortnite" and funny.sample_size == 6
        assert set(funny.reference_ids) <= {r.id for r in refs}
        assert effective_values(funny, "funny")["duration"] != BASE_PROFILES["funny"]["duration"]


def test_research_without_key_or_quota_is_explicit(monkeypatch):
    with pytest.raises(ResearchError, match="não configurada"):
        YouTubeData()
    assert "desativada" in service.ensure_fresh_references("Valorant", "pt")
    monkeypatch.setenv("CLIPADOR_YOUTUBE_SEARCH_DAILY_CALLS", "0")
    from clipador import config

    config.get_settings.cache_clear()
    with pytest.raises(QuotaExceeded):
        YouTubeData(api_key="k").search("valorant shorts")


# ----------------------------------------------------------------------------- selecao de cortes
def _material(total=120.0):
    rate = 4
    n = int(total * rate)
    rms = np.full(n, -40.0, dtype=np.float32)
    motion = np.full(n, 1.0, dtype=np.float32)
    for t in (30, 80):  # dois momentos fortes
        rms[t * rate:(t + 3) * rate] = -8.0
        motion[t * rate:(t + 3) * rate] = 9.0
    sig = Signals(rate=rate, rms_db=rms, motion=motion, cols=np.zeros((n, 32), np.float32),
                  brightness=np.full(n, 100.0, np.float32), cuts=np.zeros(0, np.float32))

    def seg(i, start, text):
        words, t = [], start
        for w in text.split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += 0.35
        return {"id": i, "start": start, "end": round(t, 2), "text": text, "words": words}

    tr = Transcript(language="pt", duration=total, segments=[
        seg(0, 20.0, "Vou entrar devagar por aqui para ninguém me ouvir chegando."),
        seg(1, 27.0, "Espera, tem três deles ali."),
        seg(2, 30.5, "Meu Deus, olha isso, que jogada absurda!"),
        seg(3, 36.0, "Não acredito que deu certo."),
        seg(4, 74.0, "Agora é só pular essa ponte."),
        seg(5, 80.5, "Não, não, não, caí do mapa de novo!"),
        seg(6, 100.0, "Esse trecho fala de um assunto proibido aqui."),
    ])
    return sig, tr


def test_snap_never_cuts_a_sentence_and_respects_duration():
    _, tr = _material()
    sentences = sentence_bounds(tr)
    prefs = SelectionPrefs(min_duration=8, max_duration=20)
    start, end = snap(28.0, 31.5, sentences, 120.0, prefs, [31.0])
    assert 8 <= end - start <= 20.5
    for a, b in sentences:
        assert not (a + 0.06 < start < b - 0.06), "início no meio de uma frase"
        assert not (a + 0.06 < end < b - 0.06), "fim no meio de uma frase"


def test_selection_without_ai_is_grounded_and_non_repetitive():
    sig, tr = _material()
    prefs = SelectionPrefs(min_duration=8, max_duration=25, max_clips=4, avoid_words=["proibido"])
    chosen, info = select_clips(tr, sig, prefs, game="Valorant")
    assert not info["ia"] and "heurísticas" in info["aviso"]
    assert len(chosen) == 2
    first, second = chosen
    assert first.start <= 28 and first.end >= 33 and first.kind == "jogada" and first.profile_key == "competitive"
    assert second.kind == "fail" and second.profile_key == "funny"
    assert first.end <= second.start  # sem sobreposicao
    for c in chosen:
        assert 8 <= c.duration <= 25.5 and c.reason and c.profile_reason
        assert "proibido" not in tr.text_between(c.start, c.end).lower()
        assert c.end >= max(c.peaks) + 1.5  # o desfecho fica dentro do corte
        assert c.start <= min(c.peaks) - 2.0  # e a preparacao tambem


def test_avoid_words_drop_candidates():
    sig, tr = _material()
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=8, max_duration=25, avoid_words=["jogada"]))
    assert all("jogada" not in tr.text_between(c.start, c.end).lower() for c in chosen)
    assert info["descartados_por_palavras"] >= 1
