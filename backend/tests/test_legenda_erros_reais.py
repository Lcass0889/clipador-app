"""Erros de legenda vistos nos cortes reais das lives de GTA 6 (20/11/2026: paulinho, bistecone, alanzoka).

1. "galera Eu simplesmente dormi" / "hein Eu tô vendo": o "Eu" no começo do segmento novo era tratado como nome
   próprio e o ponto que faltava não entrava.
2. Palavra com hífen em pedaços: o Whisper entrega "bem" + "-vindos", "Diga" + "-me", "8" + "-7" + "-3", e a
   legenda mostrava "BEM -VINDOS", "8 -7 -3" (e podia pôr "escola" e "-família" em linhas diferentes).
3. Depois de artigo/preposição ("pra", "de") a frase continua: sem ponto, e a maiúscula do segmento novo cai.
"""

from __future__ import annotations

from clipador.ai.transcribe import Transcript
from clipador.media.captions import Word, build_ass, build_srt, fix_eu, join_hyphen_words, phrase_pages


def _seg(i: int, words: list[tuple[float, float, str]]) -> dict:
    return {"id": i, "start": words[0][0], "end": words[-1][1], "text": " ".join(w[2] for w in words),
            "words": [{"t0": a, "t1": b, "text": t, "p": 0.9} for a, b, t in words]}


def _tr(*segs: list[tuple[float, float, str]]) -> Transcript:
    return Transcript(language="pt", duration=100.0, segments=[_seg(i, s) for i, s in enumerate(segs)])


def test_eu_at_segment_start_gets_the_missing_period():
    # paulinho, parte 1: "Ontem eu falei que eu ia entrar de noite, galera" / "Eu simplesmente dormi, cara."
    tr = _tr([(0.0, 0.4, "Ontem"), (0.4, 0.5, "eu"), (0.5, 0.9, "falei"), (0.9, 1.4, "de"), (1.4, 1.8, "noite,"),
              (1.8, 2.3, "galera")],
             [(2.3, 2.5, "Eu"), (2.5, 3.2, "simplesmente"), (3.2, 3.6, "dormi,"), (3.6, 3.9, "cara.")])
    assert tr.mark_sentence_ends() == 1
    assert "galera. Eu simplesmente dormi" in tr.text_between(0, 4)


def test_word_capitalized_mid_sentence_more_often_than_not_is_still_a_name():
    tr = _tr([(0.0, 0.5, "falei"), (0.5, 0.9, "com"), (0.9, 1.4, "Jason"), (1.4, 1.8, "ontem")],
             [(1.8, 2.3, "o"), (2.3, 2.8, "cara")],
             [(3.0, 3.5, "Jason"), (3.5, 3.9, "voltou")])
    tr.mark_sentence_ends()
    assert "cara Jason voltou" in tr.text_between(0, 4)


def test_no_period_after_preposition_and_the_capital_drops():
    # alanzoka: "...tem que ir pra" / "Fazer um treino," (0,44 s entre eles)
    tr = _tr([(0.0, 0.4, "tem"), (0.4, 0.6, "que"), (0.6, 0.8, "ir"), (0.8, 1.0, "pra")],
             [(1.44, 1.8, "Fazer"), (1.8, 1.9, "um"), (1.9, 2.4, "treino.")],
             [(3.0, 3.3, "vou"), (3.3, 3.6, "fazer"), (3.6, 3.9, "isso."), (4.0, 4.2, "com"), (4.2, 4.3, "o")],
             [(4.8, 5.2, "Brian"), (5.2, 5.6, "hoje.")],
             [(6.0, 6.3, "botar"), (6.3, 6.5, "uma")], [(6.9, 7.1, "Ah,"), (7.1, 7.4, "tem"), (7.4, 7.6, "que.")])
    assert tr.mark_sentence_ends() == 1
    text = tr.text_between(0, 8)
    assert "pra fazer um treino." in text
    assert "Com o Brian hoje." in text  # nunca aparece em minuscula: nome, fica com maiuscula e sem ponto antes
    assert "uma. Ah, tem" in text  # interjeicao com virgula: o streamer se interrompeu, frase nova


def test_acronym_after_preposition_keeps_its_capitals():
    tr = _tr([(0.0, 0.4, "live"), (0.4, 0.6, "de")], [(0.6, 1.0, "GTA"), (1.0, 1.2, "seis")])
    tr.mark_sentence_ends()
    assert "de GTA seis" in tr.text_between(0, 2)


def test_hyphen_pieces_are_joined_in_the_transcript():
    tr = _tr([(0.0, 0.3, "muito"), (0.3, 0.5, "bem"), (0.5, 0.9, "-vindos"), (0.9, 1.2, "aí")],
             [(2.0, 2.2, "8"), (2.2, 2.4, "-7"), (2.4, 2.6, "-3,"), (2.6, 2.8, "em")],
             [(3.0, 3.3, "Diga"), (3.3, 3.5, "-me,"), (3.5, 3.8, "esse")])
    assert tr.join_hyphen_pieces() == 4
    words = [w["text"] for w in tr.words(0, 4)]
    assert words == ["muito", "bem-vindos", "aí", "8-7-3,", "em", "Diga-me,", "esse"]
    bem = tr.segments[0]["words"][1]
    assert (bem["t0"], bem["t1"]) == (0.3, 0.9)
    assert tr.segments[1]["text"] == "8-7-3, em"


def test_dash_pause_and_stutter_are_not_joined():
    tr = _tr([(0.0, 0.3, "Eu-"), (0.3, 0.6, "eu"), (0.6, 0.9, "acho"), (0.9, 1.1, "—"), (1.1, 1.4, "sei"),
              (2.0, 2.3, "-não")])  # o "-não" vem 0,6 s depois: nao e a mesma palavra
    assert tr.join_hyphen_pieces() == 0


def test_load_transcript_joins_hyphens_and_marks_eu(tmp_path):
    from clipador.pipeline import load_transcript

    tr = _tr([(0.0, 0.3, "sejam"), (0.3, 0.5, "bem"), (0.5, 0.9, "-vindos,"), (0.9, 1.3, "galera")],
             [(1.3, 1.5, "Eu"), (1.5, 1.9, "dormi.")])
    path = tmp_path / "transcript.json"
    tr.save(path)
    text = load_transcript(path, {}).text_between(0, 2)
    assert text == "sejam bem-vindos, galera. Eu dormi."


# ------------------------------------------------------------------ legenda de cortes ja criados (palavras salvas)
def _words(items):
    return [Word(a, b, t) for a, b, t in items]


def test_caption_joins_hyphen_pieces_of_saved_words():
    words = _words([(0.0, 0.3, "a"), (0.3, 0.6, "escola"), (0.6, 1.0, "-família"), (1.0, 1.4, "funciona.")])
    assert [w.text for w in join_hyphen_words(words)] == ["a", "escola-família", "funciona."]
    for page in phrase_pages(join_hyphen_words(words)):
        assert all(not w.text.startswith("-") for w in page.words)
    ass = build_ass(words, {"style": "frase"}, duration=2.0)
    assert "ESCOLA-FAMÍLIA" in ass and "-FAMÍLIA" not in ass.replace("ESCOLA-FAMÍLIA", "")
    assert "escola-família" in build_srt(words)


def test_caption_fixes_eu_of_saved_words():
    words = _words([(0.0, 0.4, "noite,"), (0.4, 0.8, "galera"), (0.8, 1.0, "Eu"), (1.0, 1.5, "dormi.")])
    assert [w.text for w in fix_eu(words)] == ["noite,", "galera.", "Eu", "dormi."]
    srt = build_srt(words)
    assert "Noite, galera.\n" in srt and "\nEu dormi.\n" in srt and "galera Eu" not in srt
    words = _words([(0.0, 0.4, "acho"), (0.4, 0.6, "que"), (0.6, 0.8, "Eu"), (0.8, 1.2, "vou.")])
    assert [w.text for w in fix_eu(words)] == ["acho", "que", "eu", "vou."]
    ass = build_ass(_words([(0.0, 0.4, "noite,"), (0.4, 0.8, "galera"), (0.8, 1.0, "Eu"), (1.0, 1.5, "dormi.")]),
                    {"style": "frase", "uppercase": False}, duration=2.0)
    assert "galera Eu" not in ass
