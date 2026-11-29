"""Regressao dos defeitos de qualidade vistos em lives reais gravadas pelo Clipador (Twitch, estudio com varias
cameras, audio da captura zerado, janela minimizada): selecao, chat ao vivo, idioma, jogo e textos.

Cada teste cita o defeito do relatorio de avaliacao (SEL-xx, TS-xx, V-x) que ele segura."""

from __future__ import annotations

import json

import numpy as np
import pytest

from clipador.ai import selection
from clipador.ai.selection import SelectionPrefs, select_clips
from clipador.ai.transcribe import Transcript
from clipador.chat import chat_signal, chat_topic
from clipador.media.analysis import Signals

RATE = 4


def _signals(total: float, *, rms: float = -30.0, motion: float = 3.0, seed: int = 5, noise: float = 0.3,
             brightness: float = 80.0) -> Signals:
    n = int(total * RATE)
    rng = np.random.default_rng(seed)
    return Signals(rate=RATE, rms_db=(rms + rng.normal(0, noise, n)).astype(np.float32),
                   motion=(motion + np.abs(rng.normal(0, noise, n))).astype(np.float32),
                   cols=np.zeros((n, 32), np.float32), brightness=np.full(n, brightness, np.float32),
                   cuts=np.zeros(0, np.float32))


def _event(sig: Signals, a: float, b: float, *, rms: float | None = -8.0, motion: float | None = 12.0) -> None:
    i, j = int(a * RATE), int(b * RATE)
    if rms is not None:
        sig.rms_db[i:j] = rms
    if motion is not None:
        sig.motion[i:j] = motion


def _chat(total: float, bursts: list[tuple[float, float, int, str]], *, every: float = 2.0,
          lag: float = 18.0) -> list[tuple[float, str]]:
    """Chat normal (1 mensagem a cada `every` s) mais rajadas (inicio, duracao, mensagens por segundo, texto), nos
    horarios que o chat exportado teria (o lance + `lag`)."""
    msgs = [(round(t + lag, 2), "conversa normal do chat") for t in np.arange(0.5, total, every)]
    for start, dur, per_s, text in bursts:
        for k in range(int(dur * per_s)):
            msgs.append((round(start + lag + k / per_s, 2), text))
    return sorted(msgs)


def _silent_tr(total: float) -> Transcript:
    return Transcript(language="pt", duration=total)


# ----------------------------------------------------------------------------- SEL-01 / V5: tela preta
def test_black_or_frozen_picture_never_becomes_a_clip_and_the_user_is_warned():
    """Parte 0 da live real: 1,6-3,4 s e 11,2-34,3 s pretos. O corte saiu 100% preto, com legenda por cima."""
    total = 34.4
    sig = _signals(total)
    sig.brightness[int(1.6 * RATE):int(3.4 * RATE)] = 0.0
    sig.brightness[int(11.2 * RATE):] = 0.0
    sig.motion[int(11.2 * RATE):] = 0.0
    _event(sig, 17.0, 19.0, rms=-6.0, motion=None)  # grito no meio do preto (a fala continuava)
    _event(sig, 6.0, 8.0, rms=-10.0, motion=20.0)
    chosen, info = select_clips(_silent_tr(total), sig, SelectionPrefs(min_duration=15, max_duration=59),
                                marks=[20.0])
    assert chosen == []
    assert info["descartados_por_tela_preta"] >= 1
    assert "sem imagem" in info["aviso_imagem"]


def test_dead_spans_cover_black_and_frozen_but_not_a_dark_moving_scene():
    sig = _signals(60.0, brightness=18.0)  # jogo de terror escuro, com movimento: nao e tela preta
    sig.brightness[int(10 * RATE):int(14 * RATE)] = 2.0  # 4 s de preto
    sig.motion[int(30 * RATE):int(36 * RATE)] = 0.0  # 6 s de captura congelada e calada
    sig.rms_db[int(30 * RATE):int(36 * RATE)] = -90.0
    sig.motion[int(40 * RATE):int(45 * RATE)] = 0.0  # 5 s de tela parada com o streamer falando: nao e morta
    sig.brightness[int(50 * RATE):int(51 * RATE)] = 2.0  # fade de 1 s: nao conta
    spans = selection.dead_picture_spans(sig)
    assert spans == [(10.0, 14.0), (30.0, 36.0)]
    # video sem audio nenhum: tela fixa pode ser de proposito; so o preto conta
    mute = _signals(60.0, rms=-120.0, noise=0.0)
    mute.motion[int(30 * RATE):int(50 * RATE)] = 0.0
    assert selection.dead_picture_spans(mute) == []


def test_clip_is_trimmed_out_of_a_frozen_stretch():
    total = 120.0
    sig = _signals(total)
    _event(sig, 60.0, 62.0)
    sig.motion[int(40 * RATE):int(50 * RATE)] = 0.0  # 10 s de imagem congelada (a captura travou) antes do lance
    chosen, info = select_clips(_silent_tr(total), sig, SelectionPrefs(min_duration=10, max_duration=40, max_clips=1))
    assert len(chosen) == 1
    c = chosen[0]
    assert c.start >= 50.0 - 0.01 and c.start <= 60.0 <= c.end
    assert selection._span_fraction(selection.dead_picture_spans(sig), c.start, c.end) == 0.0


def test_silent_capture_is_flagged_and_never_auto_approved():
    """Audio da captura a -120 dB nos cortes 2 a 10: os cortes saem marcados como "sem som", com aviso."""
    total = 120.0
    sig = _signals(total, rms=-120.0, noise=0.0)
    _event(sig, 60.0, 62.0, rms=None, motion=15.0)
    chosen, info = select_clips(_silent_tr(total), sig, SelectionPrefs(min_duration=10, max_duration=40))
    assert chosen and all(c.signals.get("sem_som") for c in chosen)
    assert "sem som" in info["aviso_som"]


# ----------------------------------------------------------------------------- SEL-05 / SEL-09: marcas
def _studio_live(total: float = 80.0):
    sig = _signals(total, rms=-120.0, noise=0.0)
    return sig, _silent_tr(total)


def test_mark_window_follows_the_chat_reaction_instead_of_a_fixed_40_8_window():
    """Marca F8 em 60 s de um recorte de 80 s: o lance (revelacao) em ~48 s e o chat rindo ate ~76 s. A janela
    fixa (20-68 s) comecava 20 s antes do lance e cortava a reacao."""
    sig, tr = _studio_live()
    msgs = _chat(80.0, [(49.0, 6.0, 4, "DANO DE QUE"), (55.0, 20.0, 9, "KKKKKKKK VAZOU")])
    chat = chat_signal(msgs, 80.0, RATE, lag=18.0)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1), chat=chat,
                                marks=[60.0], mark_meta=[{"source": "key", "live_t": 250.6, "note": ""}],
                                live_offset=190.6)
    assert len(chosen) == 1
    c = chosen[0]
    assert 34.0 <= c.start <= 44.0, c.start  # 5 a 15 s antes do lance
    assert c.end >= 75.0, c.end  # termina depois que o chat voltou ao normal
    assert "4:10.6 da live" in c.reason and "1:00.0" not in c.reason


def test_accepted_chat_suggestion_says_so_with_the_live_time():
    sig, tr = _studio_live()
    msgs = _chat(80.0, [(55.0, 12.0, 6, "KKKKKKKKKK")])
    chat = chat_signal(msgs, 80.0, RATE, lag=18.0)
    note = "O chat explodiu de rir: 35 mensagens de 31 pessoas em 10 s"
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1), chat=chat,
                             marks=[60.0], mark_meta=[{"source": "chat", "live_t": 333.0, "note": note}],
                             live_offset=273.0)
    reason = chosen[0].reason
    assert reason.startswith("Sugerido pelo chat ao vivo (5:33.0 da live)") and note in reason
    assert "Você marcou" not in reason


# ----------------------------------------------------------------------------- SEL-07: marca sem lance
def test_mark_without_any_lance_is_flagged_low_and_does_not_take_a_slot():
    total = 300.0
    sig = _signals(total)
    _event(sig, 200.0, 203.0)  # o lance de verdade, longe da marca
    chosen, info = select_clips(_silent_tr(total), sig, SelectionPrefs(min_duration=10, max_duration=40, max_clips=1),
                                marks=[60.0])
    mark = next(c for c in chosen if c.source == "marca")
    assert mark.no_lance and mark.signals["sem_lance"] and mark.score <= 35.0
    assert "Nenhum lance detectado" in mark.reason
    assert any(c.source != "marca" and c.start <= 200.0 <= c.end for c in chosen)  # o pico manteve a vaga
    assert info["marcas_sem_lance"] == 1


def test_mark_far_from_any_lance_moves_to_the_nearest_peak_and_says_it():
    total = 120.0
    sig = _signals(total)
    _event(sig, 20.0, 22.0)  # 40 s antes da tecla: fora da faixa do lance, dentro do recorte
    chosen, _ = select_clips(_silent_tr(total), sig, SelectionPrefs(min_duration=10, max_duration=40, max_clips=1),
                             marks=[60.0])
    mark = next(c for c in chosen if c.source == "marca")
    assert mark.start <= 20.0 <= mark.end and not mark.no_lance
    assert "pico mais próximo" in mark.reason


# ----------------------------------------------------------------------------- SEL-02: lance partido em dois
def test_stronger_moment_next_to_an_existing_cut_becomes_the_whole_moment_and_replaces_it():
    """Corte 2 (210-259 s) sem a reacao e corte 4 (255-286 s) sem a causa: o lance tinha de sair inteiro."""
    total = 120.0
    sig, tr = _signals(total, rms=-120.0, noise=0.0), _silent_tr(total)
    msgs = _chat(total, [(52.0, 6.0, 4, "DANO DE QUE"), (58.0, 22.0, 10, "KKKKKKKK")])
    chat = chat_signal(msgs, total, RATE, lag=18.0)
    old = {"id": 7, "start": 10.0, "end": 58.0, "score": 80.0, "replaceable": True}
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1), chat=chat,
                                existing=[old])
    assert len(chosen) == 1
    c = chosen[0]
    assert c.replaces == [7] and info["juntados_a_corte_existente"] >= 1
    assert c.start <= 50.0 and c.end >= 78.0 and c.duration <= 59.0
    assert "substitui" in c.reason


def test_moment_already_inside_a_cut_is_dropped_and_a_published_cut_is_never_replaced():
    total = 120.0
    sig, tr = _signals(total, rms=-120.0, noise=0.0), _silent_tr(total)
    msgs = _chat(total, [(58.0, 12.0, 10, "KKKKKKKK")])
    chat = chat_signal(msgs, total, RATE, lag=18.0)
    prefs = SelectionPrefs(min_duration=15, max_duration=59, max_clips=2)
    inside = {"id": 1, "start": 30.0, "end": 89.0, "score": 50.0, "replaceable": True}
    chosen, info = select_clips(tr, sig, prefs, chat=chat, existing=[inside])
    assert not any(c.start <= 60.0 <= c.end for c in chosen) and info["ja_cortados_a_parte"] >= 1
    locked = {"id": 2, "start": 20.0, "end": 62.0, "score": 99.0, "replaceable": False}
    chosen, _ = select_clips(tr, sig, prefs, chat=chat, existing=[locked])
    assert all(not c.replaces for c in chosen)
    assert all(min(c.end, 62.0) - max(c.start, 20.0) <= 0.01 for c in chosen)  # nada repetido do corte publicado


# ----------------------------------------------------------------------------- SEL-03: cota por parte
def test_strong_chat_peaks_get_extra_slots_beyond_the_part_quota():
    total = 300.0
    sig, tr = _signals(total, rms=-120.0, noise=0.0), _silent_tr(total)
    msgs = _chat(total, [(80.0, 15.0, 9, "KKKKKKKKKK"), (200.0, 15.0, 9, "KKKKKKKKKKKK")])
    chat = chat_signal(msgs, total, RATE, lag=18.0)
    one, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1), chat=chat)
    burst, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1, burst_clips=1),
                            chat=chat)
    assert len(one) == 1 and len(burst) == 2
    assert any(c.start <= 85.0 <= c.end for c in burst) and any(c.start <= 205.0 <= c.end for c in burst)


def test_weak_chat_bumps_do_not_get_extra_slots():
    total = 300.0
    sig, tr = _signals(total, rms=-120.0, noise=0.0), _silent_tr(total)
    _event(sig, 80.0, 82.0, rms=None, motion=15.0)
    _event(sig, 200.0, 202.0, rms=None, motion=15.0)
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1, burst_clips=2))
    assert len(chosen) == 1  # sem chat forte, a cota da parte vale


# ----------------------------------------------------------------------------- SEL-06 / SEL-08: estudio
def _multicam(total: float = 300.0) -> Signals:
    sig = _signals(total, rms=-120.0, noise=0.0)
    cuts = np.arange(5.0, total - 5.0, 7.0).astype(np.float32)  # troca de camera a cada 7 s
    for t in cuts:
        sig.motion[int(t * RATE)] = 45.0
    sig.cuts = cuts
    return sig


def test_camera_switches_of_a_studio_are_not_lances():
    sig = _multicam()
    lsig, multicam = selection.lance_signals(sig)
    assert multicam and float(lsig.motion.max()) < 10.0
    chosen, info = select_clips(_silent_tr(300.0), sig, SelectionPrefs(min_duration=15, max_duration=59))
    assert chosen == [] and info["estudio_varias_cameras"]


def test_no_speech_peak_in_a_talk_show_is_a_reaction_not_a_play():
    sig = _multicam()
    _event(sig, 150.0, 153.0, rms=None, motion=20.0)  # gente levantando da mesa
    chosen, _ = select_clips(_silent_tr(300.0), sig, SelectionPrefs(min_duration=15, max_duration=59))
    assert chosen and all(c.kind != "jogada" for c in chosen)
    assert selection.guess_kind("", 0.9) == "jogada" and selection.guess_kind("", 0.9, talk=True) == "reacao"


def test_window_without_speech_runs_to_the_end_of_the_chat_reaction():
    """Corte 10: janela simetrica de 30,8 s em volta do pico de movimento, terminando antes das risadas."""
    total = 300.0
    sig = _signals(total, rms=-120.0, noise=0.0)
    _event(sig, 150.0, 152.0, rms=None, motion=15.0)
    msgs = _chat(total, [(152.0, 25.0, 8, "OLHA ESSE CARA KKKKKK")])
    chat = chat_signal(msgs, total, RATE, lag=18.0)
    chosen, _ = select_clips(_silent_tr(total), sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                             chat=chat)
    c = chosen[0]
    assert c.start <= 150.0 and c.end >= 176.0
    assert c.kind == "engracado"  # o chat rindo


# ----------------------------------------------------------------------------- chat
def test_short_mark_video_uses_the_chat_from_before_it_as_the_normal_rhythm():
    """Recorte de 80 s inteiro dentro de um chat quente: sem o historico, o pico nao parecia pico."""
    hot = [(t, "KKKKKK") for t in np.arange(18.0, 98.0, 0.25)]
    hot += [(t, "KKKKKK") for t in np.arange(60.0 + 18.0, 75.0 + 18.0, 0.1)]
    history = [(t, "oi") for t in np.arange(-280.0, 0.0, 2.0)]
    alone = chat_signal(sorted(hot), 80.0, RATE, lag=18.0)
    with_history = chat_signal(sorted(hot), 80.0, RATE, lag=18.0, history=history)
    i = int(30 * RATE)  # no meio do recorte, o chat ja esta quente (o recorte inteiro e o lance)
    assert alone.activity[i] < 0.5 <= selection.CHAT_SIGNIFICANT <= with_history.activity[i]
    assert len(with_history.activity) == len(alone.activity)


def test_chat_topic_gives_the_subject_without_emotes_laughs_or_swearing():
    msgs = [(18.0 + 1.0 * k, txt) for k, txt in enumerate(
        ["DANO DE ASSOMBRAÇÃO???", "dano de assombração??", "VAZOU", "VAZOU", "vazou", "cellA cellA cellA",
         "KKKKKKKKK", "porra vazou", "O NOME É ASSOMBRAÇÃO ENTÃO", "DANO DE ASSOMBRAÇÃO", "@fulano olha"])]
    topic = chat_topic(msgs, 0.0, 20.0, 18.0)
    assert topic["frases"][0].upper().startswith("DANO DE ASSOMBRAÇÃO")
    assert "VAZOU" in topic["frases"]
    assert "assombração" in topic["palavras"] and "vazou" in topic["palavras"]
    assert not any("cell" in w or "porra" in w for w in topic["palavras"])


# ----------------------------------------------------------------------------- SEL-04: detector ao vivo
def _burst_lines(start: float, dur: float, per_s: float, prefix: str, text: str = "KKKKKKK") -> list:
    return [(start + k / per_s, text, f"{prefix}{k % 60}") for k in range(int(dur * per_s))]


def test_detector_extends_or_beats_the_previous_suggestion_inside_the_refractory():
    from clipador.livechat.detector import ChatDetector

    rng = np.random.default_rng(3)
    lines = [(float(t), "conversa", f"u{int(rng.integers(0, 40))}") for t in np.arange(0.0, 500.0, 1.0)]
    lines += _burst_lines(200.0, 10.0, 4.0, "a")  # o primeiro pico (dispara)
    lines += _burst_lines(225.0, 15.0, 9.0, "b")  # um pico bem maior 25 s depois (antes: ignorado)
    lines.sort()
    det, got, last = ChatDetector(), [], 0
    for t, text, user in lines:
        while last + 1 < t:
            last += 1
            got += det.flush(last)
        got += det.add(t, text, user)
    got += det.flush(520)
    first = [g for g in got if g.upgrade_of is None]
    assert len(first) == 1 and 190 <= first[0].t <= 200
    later = [g for g in got if g.upgrade_of is not None]
    assert later and later[-1].upgrade_of == first[0].t and later[-1].t >= 215
    assert any(not g.extend_only and g.score > first[0].score for g in later)


def test_service_moves_a_pending_suggestion_to_the_bigger_peak(logged):
    from clipador.db import session_scope
    from clipador.livechat.detector import Suggestion
    from clipador.livechat.service import SessionChat
    from clipador.models import LiveSession
    from tests.test_gravacao_live import _new_live

    sid = _new_live(logged, chat_channel="gaules", chat_enabled=True)["id"]
    run = SessionChat(sid, "gaules", url="ws://x", stamp=lambda m: None, backoff=(1.0,))
    assert run._add_suggestion(Suggestion(t=333.0, score=5.2, reason="risada", msgs=35, users=31,
                                          detected_at=339.0)) == "new"
    assert run._add_suggestion(Suggestion(t=354.0, score=8.0, reason="risada", msgs=71, users=63, detected_at=360.0,
                                          upgrade_of=333.0)) == "grew"
    with session_scope() as db:
        marks = db.get(LiveSession, sid).marks
    assert len(marks) == 1
    m = marks[0]
    assert m["t"] == 354.0 and m["before"] == pytest.approx(81.0) and m["score"] == 8.0
    assert "71 mensagens" in m["reason"]
    # ja aceita: o pico claramente maior vira outra sugestao; o surto so parecido, nao
    with session_scope() as db:
        row = db.get(LiveSession, sid)
        row.marks = [{**marks[0], "status": "waiting"}]
    assert run._add_suggestion(Suggestion(t=380.0, score=6.0, reason="pico", msgs=50, users=40, detected_at=386.0,
                                          upgrade_of=354.0, extend_only=True)) == ""
    assert run._add_suggestion(Suggestion(t=385.0, score=11.0, reason="pico", msgs=90, users=70, detected_at=391.0,
                                          upgrade_of=354.0)) == "new"


# ----------------------------------------------------------------------------- TS-02: idioma
def test_language_detected_on_silence_never_beats_the_project_language():
    from clipador.pipeline import effective_language

    assert effective_language("en", 0.515, "pt", has_speech=False) == "pt"
    assert effective_language("en", 0.52, "pt", has_speech=True) == "pt"  # deteccao incerta
    assert effective_language("en", 0.95, "pt", has_speech=True) == "en"  # live em ingles de verdade
    assert effective_language("", 0.0, "pt") == "pt" and effective_language("", 0.0, "") == "pt"


# ----------------------------------------------------------------------------- TS-03: jogo
def test_streamer_name_and_unseen_pictures_are_not_a_game(monkeypatch):
    from clipador.ai import games

    answers = iter([
        {"game": "Cellbit", "confidence": 0.95, "evidence": "O nome aparece no título"},
        {"game": "The Legend of Zelda: Breath of the Wild", "confidence": 0.95,
         "evidence": "A Triforce brilhando na arte de fundo"},
        {"game": "Valorant", "confidence": 0.9, "evidence": "ele fala de valorant"},
    ])
    monkeypatch.setattr(games.llm, "available", lambda *a, **k: True)
    monkeypatch.setattr(games.llm, "complete_json", lambda *a, **k: next(answers))
    got = games.identify_game(filename="marca.mp4", title="Cellbit ao vivo na Twitch · momento 4:10",
                              transcript_text="", not_games=["Cellbit"])
    assert got["game"] == ""
    got = games.identify_game(filename="parte-0001.mkv", title="Cellbit ao vivo na Twitch · parte 1",
                              transcript_text="o crente corpo ia se destruindo, a Triforce", not_games=["Cellbit"])
    assert got["game"] == ""  # sem imagem enviada, "Triforce" na fala nao e "Zelda" dito
    got = games.identify_game(filename="live.mkv", title="Live de sexta", transcript_text="bora de valorant hoje")
    assert got["game"] == "Valorant"


# ----------------------------------------------------------------------------- TS-03/04/06/11: textos
@pytest.fixture
def fake_llm(monkeypatch):
    from clipador.ai import llm, metadata

    calls: list[dict] = []

    def install(answer: dict) -> list[dict]:
        def complete_json(system, user, schema, **kw):
            calls.append({"system": system, "user": user})
            return json.loads(json.dumps(answer))

        monkeypatch.setattr(metadata.llm, "available", lambda *a, **k: True)
        monkeypatch.setattr(metadata.llm, "resolve", lambda *a, **k: llm.LLMInfo("ollama", "local", False))
        monkeypatch.setattr(metadata.llm, "complete_json", complete_json)
        return calls

    return install


CELLBIT = {"name": "Cellbit", "handle": "cellbit", "platform": "twitch", "official": False}


def _meta(**kw):
    from clipador.ai.metadata import generate_metadata

    args = dict(title="Reação", hook_text="", reason="Selecionado como reação: pico de áudio/movimento em 1:33.2, "
                "momento visual, sem fala. Bordas ajustadas para não cortar frases.", transcript="", game="",
                kind_label="Reação", language="pt", streamer=CELLBIT, rights="third_party", title_style="cortes")
    args.update(kw)
    return generate_metadata(**args)


def test_without_speech_nor_chat_the_model_is_not_asked_to_invent(fake_llm):
    calls = fake_llm({"youtube": {"title": "CELLBIT TOCA OBJETO ESTRANHO E REAGE", "description": "x",
                                  "hashtags": ["clashroyales"]},
                      "instagram": {"caption": "c", "hashtags": []}, "tiktok": {"caption": "t", "hashtags": []},
                      "cover_text": "OBJETO"})
    out = _meta()
    assert calls == []
    assert "OBJETO" not in out["youtube"]["title"] and "clashroyales" not in out["youtube"]["hashtags"]


def test_invented_english_or_jargon_texts_fall_back_and_the_chat_subject_is_used(fake_llm):
    calls = fake_llm({
        "youtube": {"title": "CELLBIT JUMP NO ARBORETO COM PERFECÇÃO! 🤯",
                    "description": "Um momento visual puro sem fala, focado nos picos de áudio e movimento intenso",
                    "hashtags": ["cellbit", "cellbitjump", "funny", "clashroyales", "assombracao"]},
        "instagram": {"caption": "Witness the incredible visual peak at 1:33 #históriainesperada",
                      "hashtags": ["historiainesperada", "streamcutter"]},
        "tiktok": {"caption": "The movement at 1:33 is insane", "hashtags": ["coolmoves"]},
        "cover_text": "STUNNING MOVE"})
    chat = {"palavras": ["dano", "assombração", "vazou"], "frases": ["DANO DE ASSOMBRAÇÃO??", "VAZOU"],
            "risadas": 0.36, "mensagens": 231}
    out = _meta(title="Dano de assombração", chat=chat)
    user = calls[0]["user"]
    assert "DANO DE ASSOMBRAÇÃO" in user and "vazou" in user
    assert "pico de áudio" not in user and "Bordas" not in user and "momento visual" not in user
    yt = out["youtube"]
    assert yt["title"].startswith("CELLBIT") and "DANO DE ASSOMBRAÇÃO" in yt["title"] and "ARBORETO" not in yt["title"]
    assert "pico" not in yt["description"].lower() and "movimento" not in yt["description"].lower()
    for plat in ("instagram", "tiktok"):
        assert "1:33" not in out[plat]["caption"] and "Witness" not in out[plat]["caption"]
    assert out["cover_text"] != "STUNNING MOVE" and out["cover_text"] == out["cover_text"].upper()
    tags = [t.lower() for t in yt["hashtags"]]
    assert tags[0] == "cellbit" and "cellbitjump" not in tags and "funny" not in tags and "clashroyales" not in tags
    assert "#" not in out["instagram"]["caption"]
    ig = [t.lower() for t in out["instagram"]["hashtags"]]
    assert ig.count("historiainesperada") <= 1 and "streamcutter" not in ig


def test_faithful_ai_text_with_chat_subject_is_kept(fake_llm):
    fake_llm({"youtube": {"title": "Cellbit vazou sem querer o nome da assombração", "description":
                          "O chat não acreditou quando o dano de assombração apareceu.", "hashtags": ["cellbit"]},
              "instagram": {"caption": "ele vazou o nome da assombração KKKK", "hashtags": []},
              "tiktok": {"caption": "vazou tudo", "hashtags": []}, "cover_text": "VAZOU"})
    out = _meta(title="Dano de assombração", chat={"palavras": ["dano", "assombração", "vazou"],
                                                   "frases": ["VAZOU"], "risadas": 0.4})
    assert out["youtube"]["title"].startswith("CELLBIT VAZOU SEM QUERER O NOME DA ASSOMBRAÇÃO")
    assert out["cover_text"] == "VAZOU"


# ----------------------------------------------------------------------------- V7 / TS-07: gancho
def _words_tr(lines: list[tuple[float, str]], total: float) -> Transcript:
    segs = []
    for i, (start, text) in enumerate(lines):
        words, t = [], start
        for w in text.split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += 0.35
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


def test_hook_never_repeats_the_opening_caption():
    """Corte 1: gancho "É OS NABOS" em cima da legenda "É os nabos" ao mesmo tempo."""
    total = 40.0
    tr = _words_tr([(0.3, "É..."), (1.2, "É os nabos."), (8.0, "O monstro se destruiu sozinho!"),
                    (15.0, "Ninguém viu as artes.")], total)
    c = selection.Candidate(start=0.0, end=20.0, kind="engracado", peaks=[9.0])
    sentences = selection.sentence_bounds(tr)
    assert selection.hook_problem("É os nabos", selection._opening_speech(0.0, 20.0, tr, sentences)) == "repete"
    hook = selection._heuristic_hook(c, tr, sentences)
    assert "nabos" not in hook.lower()
    c.hook_text = "É OS NABOS"
    assert selection._lint_hook(c, tr, sentences) == 1 and c.hook_text == ""


def test_clip_without_speech_gets_title_and_hook_from_the_chat():
    from clipador.pipeline import _chat_text

    c = selection.Candidate(start=40.0, end=85.0, kind="engracado", title="Momento engraçado",
                            signals={"palavras": 0})
    msgs = [(18.0 + 50.0 + k * 0.5, txt) for k, txt in enumerate(
        ["DANO DE ASSOMBRAÇÃO???", "DANO DE ASSOMBRAÇÃO", "VAZOU", "VAZOU", "VAZOU", "KKKKKK", "cellA cellA"])]
    _chat_text(c, msgs, 18.0, _silent_tr(120.0))
    assert c.title == "Dano de assombração"
    assert c.hook_text == "Dano de assombração?"
    assert any(f.startswith("DANO") for f in c.signals["chat_assunto"]["frases"])


def test_failed_cut_of_another_live_video_still_holds_its_moment():
    """Live real (cellbit): o corte do momento marcado foi recusado no render por falta de som; a parte seguinte
    recortou o mesmo lance de novo (17 s sobrepostos). O corte que falhou continua contando, e pode ser trocado."""
    from clipador import pipeline
    from clipador.db import session_scope
    from clipador.models import Clip, LiveSession, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        row = LiveSession(project_id=p.id, title="L", segment_seconds=600, overlap_seconds=90, marks=[])
        db.add(row)
        db.flush()
        part = Video(project_id=p.id, title="parte", source_type="live", status="ready", stage="done", duration=390.0,
                     summary={"live": {"session_id": row.id, "kind": "segment", "index": 1, "offset": 300.0}})
        mark_v = Video(project_id=p.id, title="momento", source_type="live", status="ready", stage="done",
                       duration=80.0, summary={"live": {"session_id": row.id, "kind": "mark", "mark": 1,
                                                        "offset": 280.0}})
        db.add_all([part, mark_v])
        db.flush()
        db.add(Clip(video_id=mark_v.id, project_id=p.id, start=37.4, end=73.0, status="failed",
                    error="Gravação sem som neste trecho", score=75.0))
        part_id, live_info = part.id, dict(part.summary["live"])
    existing, _ctx, _meta = pipeline._live_cuts(part_id, live_info, 390.0, {})
    assert len(existing) == 1
    e = existing[0]
    assert (e["start"], e["end"]) == (17.4, 53.0) and e["replaceable"] is True
