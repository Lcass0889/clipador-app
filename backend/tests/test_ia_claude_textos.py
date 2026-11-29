"""Afinacao da IA do Claude nos cortes (avaliacao com lives reais do felps e da CNN Brasil).

Tudo com cliente falso: nenhum teste chama a rede.
"""

from __future__ import annotations

import json

import pytest

from clipador.ai import llm, metadata, selection
from clipador.ai.selection import Candidate, SelectionPrefs
from clipador.ai.transcribe import Transcript
from clipador.media.captions import Word, build_ass, clean_words


def _tr(lines: list[tuple[float, str]], total: float) -> Transcript:
    segs = []
    for i, (start, text) in enumerate(lines):
        words, t = [], start
        for w in text.split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += 0.35
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


# ----------------------------------------------------------------------------- 1) o motivo da IA e do trecho dela
def test_ai_window_wins_over_a_signal_cut_of_the_same_moment():
    """Corte 15 (CNN): o corte dos sinais ficava com a janela dele (terminando em "Os pais") e herdava o motivo
    da IA, que citava o fecho que ficou de fora."""
    sig = Candidate(start=11.8, end=41.97, kind="reacao", score=70.0, source="sinais", peaks=[30.0],
                    reason="Selecionado como reação: pico de áudio/movimento.")
    ai = Candidate(start=10.0, end=71.3, kind="historia", title="Desnaturalizar o fracasso escolar",
                   hook_text="O que ninguém questiona na escola", reason="Raciocínio completo até o fecho.",
                   score=60.0, source="ia", peaks=[30.0], proposed=(10.0, 71.3))
    chosen = selection._pick([sig, ai], max_clips=3)
    assert len(chosen) == 1
    c = chosen[0]
    assert (c.start, c.end) == (10.0, 71.3) and c.source == "ia+sinais"
    assert c.reason == "Raciocínio completo até o fecho." and c.score == 70.0


def test_mark_takes_the_ai_window_when_it_holds_the_moment_and_keeps_its_origin():
    mark = Candidate(start=29.7, end=80.0, kind="historia", score=75.0, source="marca", peaks=[50.0], anchor=60.0,
                     reason="Você marcou este momento durante a gravação da live (2:30.0 da live). Nenhum lance "
                            "logo antes da tecla; o corte usa o pico mais próximo (2:20.0 da live).", no_lance=True)
    ai = Candidate(start=4.0, end=62.0, kind="historia", title="Duas palavras para conquistar uma escola",
                   hook_text="O segredo em duas palavras", reason="Começa no convite e fecha no agradecimento.",
                   score=40.0, source="ia", peaks=[50.0], proposed=(4.0, 62.0), signals={"palavras": 120})
    chosen = selection._pick([mark, ai], max_clips=2)
    m = next(c for c in chosen if c.source == "marca")
    assert (m.start, m.end) == (4.0, 62.0) and not m.no_lance
    assert m.reason.startswith("Você marcou este momento") and "Nenhum lance" not in m.reason
    assert m.reason.endswith("Começa no convite e fecha no agradecimento.")
    assert m.title == "Duas palavras para conquistar uma escola" and m.signals["palavras"] == 120


def test_ai_text_of_another_stretch_never_moves_to_the_winner():
    """Corte 13: o motivo citava "vou te contar uma coisa", que estava antes do comeco do corte."""
    sig = Candidate(start=29.7, end=80.0, kind="reacao", score=80.0, source="sinais", peaks=[31.0, 70.0],
                    reason="Selecionado como reação.")
    ai = Candidate(start=4.0, end=32.0, kind="historia", title="Vou te contar uma coisa",
                   hook_text="O convite do prefeito", reason="Começa com 'vou te contar uma coisa'.",
                   score=50.0, source="ia", peaks=[31.0], proposed=(4.0, 32.0))
    chosen = selection._pick([sig, ai], max_clips=1)
    assert chosen == [sig] and sig.reason == "Selecionado como reação." and sig.title == ""
    assert (sig.start, sig.end) == (29.7, 80.0) and sig.source == "sinais"


def test_ai_window_is_not_cut_at_the_start_to_swallow_an_old_cut():
    """Corte 10: juntar o corte antigo passava de 59 s e o comeco ("E a Barbara Streisand...") saia."""
    c = Candidate(start=160.0, end=218.5, kind="dica", score=80.0, source="ia", proposed=(160.0, 218.5))
    verdict = selection._against_existing(c, [{"id": 9, "start": 190.0, "end": 230.0, "score": 30.0,
                                               "replaceable": True}], SelectionPrefs(max_duration=59.0), 600.0)
    assert verdict == "merged" and (c.start, c.end) == (160.0, 218.5) and c.replaces == [9]


def test_moved_ai_text_drops_the_old_reason_and_gets_a_new_one(monkeypatch):
    tr = _tr([(0.5, "a gente estava conversando sobre o horário do jogo."), (5.0, "e aí o chat falou da linha."),
              (40.0, "e a linha internacional de data pula um dia inteiro."), (45.0, "isso é muito doido mesmo.")],
             60.0)
    c = Candidate(start=38.0, end=50.0, kind="historia", title="Linha do tempo", hook_text="A linha",
                  reason="Fala do horário do jogo. Pega o lance inteiro: substitui o corte da live que tinha só uma "
                         "parte dele.", score=70.0, source="ia", proposed=(0.0, 12.0), signals={"palavras": 18})
    selection._check_text_fits(c, tr)
    assert c.retext and "horário" not in c.reason and c.reason.startswith("Pega o lance inteiro")

    def fake(system, user, schema, **kw):
        assert "reason" in schema["properties"]["items"]["items"]["required"]
        return {"items": [{"index": 0, "title": "A linha que pula um dia", "hook_text": "Um dia some do calendário",
                           "kind": "historia", "reason": "Explica a linha que pula um dia."}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    assert selection._fill_missing_text([c], tr, "") is True
    assert c.reason.startswith("Explica a linha que pula um dia.") and "Pega o lance inteiro" in c.reason
    assert "(Título reescrito" in c.reason and c.hook_text == "Um dia some do calendário"


# ----------------------------------------------------------------------------- 2) a IA julga os cortes dos sinais
def test_signal_only_cuts_with_speech_are_judged_and_can_be_vetoed(monkeypatch):
    tr = _tr([(1.0, "muito obrigado a todos que vieram hoje aqui no painel."),
              (5.0, "foi um prazer enorme, obrigado Paulo, obrigado secretário."),
              (60.0, "a gente naturalizou o fracasso escolar e ninguém mais se indigna com isso."),
              (66.0, "quando o resultado é ruim a família acha normal e a escola também.")], 120.0)
    end_panel = Candidate(start=0.5, end=12.0, kind="reacao", score=86.3, source="sinais", peaks=[6.0],
                          signals={"palavras": 20, "pico": 0.9})
    talk = Candidate(start=59.0, end=72.0, kind="reacao", score=60.0, source="sinais", peaks=[62.0],
                     signals={"palavras": 25, "pico": 0.5})
    silent = Candidate(start=90.0, end=110.0, kind="jogada", score=70.0, source="sinais", peaks=[95.0],
                       signals={"palavras": 0})
    seen = {}

    def fake(system, user, schema, **kw):
        seen.update(system=system, user=user, purpose=kw.get("purpose"))
        return {"items": [
            {"index": 0, "keep": False, "score": 10, "title": "", "hook_text": "", "kind": "reacao",
             "reason": "Encerramento com agradecimentos: não se sustenta sozinho."},
            {"index": 1, "keep": True, "score": 80, "title": "O fracasso escolar virou normal",
             "hook_text": "Ninguém mais se indigna", "kind": "historia",
             "reason": "Fala completa sobre a naturalização do fracasso escolar."}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    out, judged, vetoed = selection._judge_signal_cuts([end_panel, talk, silent], tr, "", SelectionPrefs())
    assert (judged, vetoed) == (2, 1) and seen["purpose"] == "avaliar_cortes"
    assert end_panel not in out and silent in out and talk in out  # sem fala nao ha o que ler: fica
    assert talk.source == "ia+sinais" and talk.judged and talk.kind == "historia"
    assert talk.score == round(0.65 * 80 + 0.35 * 60.0, 1)
    assert talk.reason == "Fala completa sobre a naturalização do fracasso escolar."
    assert "games" not in seen["system"] and "painel" in seen["system"]
    assert "nenhum identificado" in seen["user"]
    # o corte avaliado nao e pedido de novo na escrita dos textos
    monkeypatch.setattr(selection.llm, "complete_json", lambda *a, **k: pytest.fail("pedido repetido"))
    talk.hook_text = ""
    assert selection._fill_missing_text([talk], tr, "") is True


def test_judging_is_skipped_when_the_model_fails(monkeypatch):
    tr = _tr([(1.0, "uma fala qualquer com bastante palavra para ler aqui no trecho.")], 30.0)
    c = Candidate(start=0.5, end=20.0, kind="reacao", score=50.0, source="sinais", signals={"palavras": 11})

    def boom(*a, **k):
        raise llm.LLMError("fora do ar")

    monkeypatch.setattr(selection.llm, "complete_json", boom)
    assert selection._judge_signal_cuts([c], tr, "", SelectionPrefs()) == ([c], 0, 0)


# ----------------------------------------------------------------------------- 3) gancho
def test_ai_hook_quoting_a_line_of_the_clip_is_refused():
    """Corte 16: gancho "Muito obrigado, Paulo" e a mesma fala na legenda do quadro 4."""
    tr = _tr([(0.5, "foi um prazer estar aqui."), (8.0, "muito obrigado, Paulo, de verdade.")], 20.0)
    sentences = selection.sentence_bounds(tr)
    c = Candidate(start=0.0, end=15.0, kind="reacao", hook_text="Muito obrigado, Paulo")
    assert selection.quotes_speech("Muito obrigado, Paulo", tr.text_between(0, 15))
    assert not selection.quotes_speech("Ela tentou esconder a casa", tr.text_between(0, 15))
    assert not selection.quotes_speech("Obrigado Paulo", tr.text_between(0, 15))  # 2 palavras: nao e citacao
    assert selection._lint_hook(c, tr, sentences) == 1 and c.hook_text == ""


def test_prompts_are_not_about_games_only(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen.update(system=system, user=user)
        return {"clips": []}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _tr([(10.0, "uma fala qualquer do painel.")], 120.0)
    selection._llm_candidates(tr, [], SelectionPrefs(), "", 120.0, 3)
    assert "games" not in seen["system"] and "notícia" in seen["system"] and "painel" in seen["system"]
    assert "não comente o formato da live" in seen["system"] and "gênero" in seen["system"]
    assert "não entregue a resposta" in seen["system"] and "não copie nenhuma frase" in seen["system"]
    assert "nenhum identificado" in seen["user"] and "não identificado" not in seen["user"]
    selection._llm_candidates(tr, [], SelectionPrefs(), "Valorant", 120.0, 3)
    assert "Jogo da live: Valorant" in seen["user"]


# ----------------------------------------------------------------------------- 4) textos das plataformas
@pytest.fixture
def fake_meta(monkeypatch):
    calls: list[dict] = []

    def install(answer: dict) -> list[dict]:
        def complete_json(system, user, schema, **kw):
            calls.append({"system": system, "user": user, "schema": schema})
            return json.loads(json.dumps(answer))

        monkeypatch.setattr(metadata.llm, "available", lambda *a, **k: True)
        monkeypatch.setattr(metadata.llm, "resolve", lambda *a, **k: llm.LLMInfo("anthropic", "fake", True))
        monkeypatch.setattr(metadata.llm, "complete_json", complete_json)
        return calls

    return install


CNN = {"name": "CNNbrasil", "handle": "CNNbrasil", "platform": "youtube", "official": False}
FELPS = {"name": "felps", "handle": "felps", "platform": "twitch", "official": False}


def _gen(streamer: dict, **kw):
    args = dict(title="t", hook_text="", reason="", transcript="naturalizamos o fracasso escolar e ninguém se indigna.", game="",
                kind_label="História", language="pt", streamer=streamer, rights="third_party", title_style="cortes",
                niche="cortes de live")
    args.update(kw)
    return metadata.generate_metadata(**args)


def test_news_channel_title_opens_with_the_topic_and_uses_the_display_name(fake_meta):
    calls = fake_meta({
        "youtube": {"title": "“Naturalizamos o fracasso escolar”, diz secretária de educação",
                    "description": "No painel, a secretária de educação diz que o fracasso escolar foi naturalizado.",
                    "hashtags": ["CNNbrasil", "educacao", "reacao", "fracassoescolar"]},
        "instagram": {"caption": "Ponto forte sobre a escola.", "hashtags": ["educacao", "cortesdolive", "fail"]},
        "tiktok": {"caption": "a escola e o fracasso", "hashtags": ["momentoengracado", "educacao"]},
        "cover_text": "ESCOLA EM XEQUE", "display_name": "CNN Brasil", "is_person": False})
    out = _gen(CNN)
    title = out["youtube"]["title"]
    assert title.startswith("“NATURALIZAMOS O FRACASSO ESCOLAR”") and "CNNBRASIL" not in title
    assert out["youtube"]["hashtags"] == ["cnnbrasil", "educacao", "fracassoescolar"]
    assert out["instagram"]["hashtags"] == ["cnnbrasil", "educacao", "cortesdelive"]
    assert "momentoengracado" not in out["tiktok"]["hashtags"]
    assert "Créditos: CNN Brasil — https://youtube.com/@CNNbrasil" in out["youtube"]["description"]
    user, system = calls[0]["user"], calls[0]["system"]
    assert "games" not in system and "games" not in user and "Nicho: cortes de live" in user
    assert "gênero" in system and "chat “alan”" in system and "Linha Internacional de Data" in system
    assert "emissora" in user and "display_name" in user
    assert {"display_name", "is_person"} <= set(calls[0]["schema"]["required"])


def test_display_name_never_changes_the_letters():
    assert metadata.display_name("CNNbrasil", "CNN Brasil") == "CNN Brasil"
    assert metadata.display_name("felps", "Felps") == "Felps"
    assert metadata.display_name("felps", "Felipe") == "felps"  # outra pessoa: fica o nome configurado
    assert metadata.display_name("CNNbrasil", "") == "CNNbrasil"


def test_person_streamer_keeps_the_name_and_offensive_words_leave_without_masks(fake_meta):
    fake_meta({
        "youtube": {"title": "Felps descobre a linha que pula um dia",
                    "description": "Felps descobre que existe uma linha no Pacífico que muda o dia. No fim, acha "
                                   "tudo uma ideia idiota.", "hashtags": ["felps", "cortesdolive"]},
        "instagram": {"caption": "o felps e a linha que pula um dia. que ideia idiota kkkk", "hashtags": []},
        "tiktok": {"caption": "idiota", "hashtags": []},
        "cover_text": "UM DIA SOME", "display_name": "Felps", "is_person": True})
    out = _gen(FELPS, hook_text="Uma linha no oceano")
    assert out["youtube"]["title"].startswith("FELPS DESCOBRE")
    desc = out["youtube"]["description"]
    assert "idiota" not in desc.lower() and "i****a" not in desc and desc.startswith("Felps descobre que existe")
    assert "idiota" not in out["instagram"]["caption"] and "i****a" not in out["instagram"]["caption"]
    assert "idiota" not in out["tiktok"]["caption"]  # so tinha a ofensa: a mascara continua valendo
    assert out["youtube"]["hashtags"] == ["felps", "cortesdelive"]
    assert "Créditos: Felps — https://twitch.tv/felps" in desc


def test_without_ai_the_heuristic_path_is_unchanged_but_the_streamer_tag_is_lowercase():
    out = metadata.heuristic_metadata(title="Clutch 1v3", transcript="que isso", game="Valorant",
                                      kind_label="Jogada impressionante", language="pt", streamer=FELPS,
                                      title_style="cortes")
    assert out["youtube"]["title"].startswith("FELPS: CLUTCH 1V3") and out["youtube"]["hashtags"][0] == "felps"


# ----------------------------------------------------------------------------- 5) legenda
def test_emphatic_repetition_with_a_comma_stays_in_the_captions():
    words = [Word(0.0, 0.3, "Não,"), Word(0.35, 0.6, "não"), Word(0.6, 0.8, "dá,"), Word(0.8, 1.1, "mano.")]
    assert [w.text for w in clean_words(words)] == ["Não,", "não", "dá,", "mano."]
    hesitation = [Word(0.0, 0.3, "É..."), Word(0.35, 0.6, "É"), Word(0.6, 0.8, "os"), Word(0.8, 1.1, "nabos.")]
    assert [w.text for w in clean_words(hesitation)] == ["É", "os", "nabos."]


def test_sentence_end_inside_a_caption_line_keeps_its_period():
    words = [Word(0.0, 0.2, "é"), Word(0.2, 0.5, "doido."), Word(0.55, 0.9, "Existe"), Word(0.9, 1.1, "uma"),
             Word(1.1, 1.4, "linha.")]
    ass = build_ass(words, {"style": "frase", "max_words": 5, "uppercase": False}, duration=3.0)
    text = " ".join(line.rsplit("}", 1)[-1].replace("\\N", " ") for line in ass.splitlines()
                    if line.startswith("Dialogue: 1"))
    assert "doido Existe" not in text and "doido. Existe" in text
    assert not text.rstrip().endswith(".")  # o fim da frase na tela continua sem ponto


def test_quotes_must_be_said_exactly_or_lose_the_quote_marks():
    said = "A gente precisa desnaturalizar o fracasso escolar, porque a confiança leva tempo para ser produzida."
    title = "‘PRECISAMOS DESNATURALIZAR O FRACASSO ESCOLAR’: O ALERTA"
    assert metadata.faithful_quotes(title, said) == "PRECISAMOS DESNATURALIZAR O FRACASSO ESCOLAR: O ALERTA"
    ok = "\"A CONFIANÇA LEVA TEMPO\": A FALA SOBRE APOIO"
    assert metadata.faithful_quotes(ok, said) == ok
    assert metadata.faithful_quotes("copo d'água 'x'", said) == "copo d'água 'x'"


# ----------------------------------------------------------------------------- claude-v2: bordas da janela da IA
def _streisand() -> Transcript:
    """Fala do efeito Streisand do felps (tempos reais das frases), resumida."""
    return _tr([(147.66, "Efeito Streisand é o que aconteceu com a Barbara Streisand."),
                (160.0, "E a Barbara Streisand, ela tinha uma casa, uma das mansões foi fotografada."),
                (173.54, "Só que nessa, ficou público."),
                (193.62, "Aí sim, todo mundo viu a foto, sabia qual era a mansão."),
                (200.21, "com o bagulho do Alan."),
                (201.2, "Isso faz tempo, tá?"),
                (202.59, "Tanto é que o nome disso é efeito Streisand, que é quando você esconde e todo mundo vê."),
                (215.6, "Esse é o efeito Streisand, entendeu?"),
                (222.62, "Levou o nome dela.")], 390.0)


def test_ai_window_that_loses_the_old_cut_ending_keeps_the_ending():
    """claude-v2, corte 10: a janela da IA (presa aos 59 s) trocou o corte 9 e terminou em "Isso faz tempo, tá?",
    sem a definicao; o corte novo tem de terminar onde o antigo fechava e comecar numa frase inteira."""
    tr = _streisand()
    sentences = selection.sentence_bounds(tr)
    c = Candidate(start=147.31, end=202.82, kind="engracado", score=70.0, source="ia", proposed=(147.3, 202.8))
    verdict = selection._against_existing(c, [{"id": 9, "start": 173.24, "end": 219.47, "score": 67.6,
                                               "replaceable": True}], SelectionPrefs(max_duration=59.0), 390.0,
                                          sentences)
    assert verdict == "merged" and c.replaces == [9]
    assert c.end - c.start <= 59.0
    text = tr.text_between(c.start, c.end)
    assert text.startswith("E a Barbara Streisand") and "o nome disso é efeito Streisand" in text


def test_end_padding_never_takes_the_next_sentence():
    """claude-v2: a folga de 0,45 s depois de "tá?" pegava "Tanto é" (a frase seguinte comeca 0,2 s depois)."""
    tr = _streisand()
    sentences = selection.sentence_bounds(tr)
    end_tá = next(b for a, b in sentences if a > 201.0)
    nxt = next(a for a, b in sentences if a > end_tá)
    start, end = selection.snap(160.0, end_tá - 0.1, sentences, 390.0, SelectionPrefs(max_duration=59.0))
    assert end < nxt and end >= end_tá
    assert "Tanto" not in tr.text_between(start, end)
