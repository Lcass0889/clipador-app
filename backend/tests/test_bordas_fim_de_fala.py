"""Fim do corte nao corta a ultima palavra (encaixe no vale de energia do audio) e a janela que passa por pouco da
duracao maxima encolhe em vez de ser vetada.

Caso real (corte 13 do felps): o Whisper juntou "mar." e a palavra seguinte com intervalo 0; o fim ficava no t0 da
seguinte (208,66) e cortava o "mar", que vai ate ~208,85. Silencio de verdade em 208,9-209,2; o audio do corte
ainda estava a -14 dB no ultimo quadro."""

from __future__ import annotations

from types import SimpleNamespace

from clipador.ai.bordas import QUIET_DB, Edges
from clipador.ai.transcribe import Transcript

RATE = 4


def _words(t0: float, t1: float, n: int, last: str = "", first: str = "palavra") -> list[dict]:
    """n palavras coladas (intervalo 0,1 s) de t0 a t1; a ultima com o texto `last` se dado."""
    step = (t1 - t0) / n
    out = []
    for k in range(n):
        a = t0 + k * step
        out.append({"t0": round(a, 3), "t1": round(a + step - 0.1 if k < n - 1 else t1, 3),
                    "text": first if k == 0 else "fala"})
    if last:
        out[-1]["text"] = last
    return out


def _tr(segments: list[list[dict]], total: float) -> Transcript:
    return Transcript(duration=total, segments=[{"start": ws[0]["t0"], "end": ws[-1]["t1"], "words": ws,
                                                 "text": " ".join(w["text"] for w in ws)} for ws in segments])


def _curve(total: float, db: float = -14.0, quiet: list[tuple[float, float, float]] = ()) -> list[float]:
    """Volume por amostra (4/s): `db` em tudo, e (inicio, fim, dB) nos trechos dados."""
    rms = [db] * int(total * RATE)
    for a, b, v in quiet:
        for i in range(int(a * RATE), min(len(rms), int(b * RATE))):
            rms[i] = v
    return rms


def _db_at(rms: list[float], t: float) -> float:
    return rms[min(len(rms) - 1, int(t * RATE))]


TOTAL = 230.0


def _felps_tr() -> Transcript:
    """Frase "... no mar." de 190 a 208,66 e a seguinte ("Então ...") colada: t0 = 208,66 (intervalo 0)."""
    before = _words(170.0, 188.0, 30, last="antes.", first="Antes")
    sent = _words(190.0, 208.66, 30, last="mar.", first="Olha")
    after = _words(208.66, 220.0, 20, last="depois.", first="Então")
    return _tr([before, sent, after], TOTAL)


def _felps_rms(**kw) -> list[float]:
    # silencio antes da frase (188-190) e o respiro real depois do "mar" (208,9-209,2): a amostra 208,75-209,0 tem o
    # fim do "mar" (-18 dB) e a 209,0-209,25 e quase toda silencio (-42 dB)
    return _curve(TOTAL, quiet=[(188.0, 190.0, -45.0), (208.75, 209.0, -18.0), (209.0, 209.25, -42.0)], **kw)


def test_glued_sentence_end_is_moved_to_the_silence_after_the_last_word():
    rms = _felps_rms()
    e = Edges(_felps_tr(), TOTAL, 15.0, 59.0, energy=(rms, RATE))
    res = e.fit((189.0, 208.66), (190.0, 208.6))
    assert res is not None
    assert res.end_kind == "frase_colada"
    # termina no respiro de verdade, depois do fim do "mar" (~208,85), e nao no t0 da palavra seguinte
    assert 208.9 <= res.end <= 209.2, res.end
    assert _db_at(rms, res.end) <= QUIET_DB
    assert res.start <= 190.0 and _db_at(rms, res.start) <= QUIET_DB
    assert "bordas encaixadas no silêncio do áudio" in res.notes


def test_without_the_energy_curve_the_old_edges_are_kept():
    e = Edges(_felps_tr(), TOTAL, 15.0, 59.0)
    assert e.rms is None
    res = e.fit((189.0, 208.66), (190.0, 208.6))
    assert res is not None and res.end == 208.66  # sem curva: so os tempos das palavras (comportamento antigo)
    assert not res.notes


def test_end_already_in_silence_is_not_moved():
    sent = _words(190.0, 208.0, 30, last="mar.", first="Olha")
    after = _words(209.5, 220.0, 20, last="depois.", first="Então")
    tr = _tr([_words(170.0, 188.0, 30, last="antes.", first="Antes"), sent, after], TOTAL)
    rms = _curve(TOTAL, quiet=[(188.0, 190.0, -45.0), (208.0, 209.5, -45.0)])
    e = Edges(tr, TOTAL, 15.0, 59.0, energy=(rms, RATE))
    plain = Edges(tr, TOTAL, 15.0, 59.0).fit((189.0, 208.5), (190.0, 207.9))
    res = e.fit((189.0, 208.5), (190.0, 207.9))
    assert res is not None and plain is not None
    assert (res.start, res.end) == (plain.start, plain.end)
    assert not res.notes


def test_loud_game_audio_uses_the_relative_valley():
    # jogo alto o tempo todo (nada abaixo de -30 dB): o fim vai para o ponto bem mais baixo que a borda
    rms = _curve(TOTAL, db=-12.0, quiet=[(188.0, 190.0, -24.0), (209.0, 209.25, -22.0)])
    e = Edges(_felps_tr(), TOTAL, 15.0, 59.0, energy=(rms, RATE))
    res = e.fit((189.0, 208.66), (190.0, 208.6))
    assert res is not None and 209.0 <= res.end <= 209.25, res.end


def test_no_valley_nearby_keeps_the_word_edge():
    rms = _curve(TOTAL, db=-14.0)
    e = Edges(_felps_tr(), TOTAL, 15.0, 59.0, energy=(rms, RATE))
    res = e.fit((189.0, 208.66), (190.0, 208.6))
    assert res is not None and res.end == 208.66


def test_snap_never_passes_the_max_duration():
    # a frase inteira tem 58,7 s (190 -> 248,7) e o vale fica 0,45 s depois do fim: passaria de 59 s
    total = 300.0
    before = _words(170.0, 188.0, 30, last="antes.", first="Antes")
    sent = _words(190.0, 248.7, 90, last="mar.", first="Olha")
    after = _words(248.7, 260.0, 20, last="depois.", first="Então")
    tr = _tr([before, sent, after], total)
    rms = _curve(total, quiet=[(249.0, 249.25, -45.0)])
    e = Edges(tr, total, 15.0, 59.0, energy=(rms, RATE))
    res = e.fit((190.0, 248.7), (190.0, 248.6))
    assert res is not None and res.duration <= 59.0 + 1e-6


def _long_sentence_tr(length: float) -> tuple[Transcript, float]:
    """Uma frase so (comeco e fim de frase) de `length` s comecando em 100, sem pontos de corte no meio."""
    total = 100.0 + length + 30.0
    before = _words(80.0, 98.0, 30, last="antes.", first="Antes")
    sent = _words(100.0, 100.0 + length, int(length * 2), last="fim.", first="Olha")
    after = _words(100.0 + length + 2.0, total - 5.0, 20, last="depois.", first="Então")
    return _tr([before, sent, after], total), total


def test_window_just_over_the_limit_shrinks_instead_of_being_vetoed():
    tr, total = _long_sentence_tr(60.2)  # passa 1,2 s dos 59 s mesmo sem folgas
    e = Edges(tr, total, 15.0, 59.0)
    res = e.fit((100.0, 160.2), (100.0, 160.2))
    assert res is not None, "a janela que passa por 1,2 s era vetada inteira"
    assert res.duration <= 59.0 + 1e-6
    assert res.start_kind.startswith("frase") and res.end_kind == "frase"
    assert res.start >= 100.0 - 1e-6 and res.end <= 160.2 + 1e-6
    assert any("encolhido" in n for n in res.notes)
    # fit_window (o que a selecao usa) tambem nao veta
    res2, why = e.fit_window((100.0, 160.2), (100.0, 160.2))
    assert res2 is not None and not why


def test_shrinking_uses_the_quieter_side():
    tr, total = _long_sentence_tr(60.0)  # 1,0 s a mais
    # o fim da ultima palavra tem um rabo em silencio (159,25-160) e o comeco esta em fala alta
    rms = _curve(total, quiet=[(159.25, 160.25, -45.0)])
    e = Edges(tr, total, 15.0, 59.0, energy=(rms, RATE))
    res = e.fit((100.0, 160.0), (100.0, 160.0))
    assert res is not None and res.duration <= 59.0 + 1e-6
    assert res.start <= 100.3  # quase nada sai do comeco: o corte sai do silencio do fim
    assert _db_at(rms, res.end) <= QUIET_DB


def test_window_far_over_the_limit_is_still_vetoed():
    tr, total = _long_sentence_tr(61.0)  # 2 s a mais: alem da tolerancia de 1,5 s
    e = Edges(tr, total, 15.0, 59.0)
    assert e.fit((100.0, 161.0), (100.0, 161.0)) is None


def test_window_that_fits_does_not_shrink():
    tr, total = _long_sentence_tr(58.0)
    e = Edges(tr, total, 15.0, 59.0)
    res = e.fit((100.0, 158.0), (100.0, 158.0))
    assert res is not None and res.start < 100.0 and res.end > 158.0  # folgas normais
    assert not any("encolhido" in n for n in res.notes)


def test_edges_pick_up_the_signals_of_the_caller():
    """A selecao (select_clips) passa os sinais (`energy=sig`) ao criar o Edges; sem isso o encaixe nao acontece."""
    import inspect

    from clipador.ai import selection

    assert "energy=sig" in inspect.getsource(selection.select_clips)
    sig = SimpleNamespace(rms_db=_felps_rms(), rate=RATE)
    edges = Edges(_felps_tr(), TOTAL, 15.0, 59.0, energy=sig)
    assert edges.rms is not None and edges.rate == RATE
    res = edges.fit((189.0, 208.66), (190.0, 208.6))
    assert res is not None and 208.9 <= res.end <= 209.2


def test_felps_cut_13_with_the_real_word_times_and_volume():
    """Tempos de palavra e volume (dB por 0,25 s) reais do corte 13 do felps (claude-v4, video 4)."""
    head = _words(190.0, 205.9, 40, last="hoje.", first="Olha")
    real = [(206.62, 207.1, "Uma"), (207.1, 207.56, "bosta,"), (207.56, 208.04, "ainda"), (208.04, 208.18, "bem"),
            (208.18, 208.3, "que"), (208.3, 208.32, "é"), (208.32, 208.36, "no"), (208.36, 208.46, "meio"),
            (208.46, 208.54, "do"), (208.54, 208.66, "mar")]
    nxt = [(208.66, 209.36, "Mas"), (209.36, 209.48, "o"), (209.48, 209.78, "pessoal"), (209.78, 210.02, "da"),
           (210.02, 210.62, "Ilha")]
    seg2 = [{"t0": a, "t1": b, "text": t} for a, b, t in real]
    seg3 = [{"t0": a, "t1": b, "text": t} for a, b, t in nxt] + _words(210.7, 220.0, 15, last="depois.")
    tr = _tr([_words(170.0, 188.0, 30, last="antes.", first="Antes"), head, seg2, seg3], TOTAL)
    measured = {207.5: -51.8, 207.75: -36.5, 208.0: -19.7, 208.25: -23.3, 208.5: -22.1, 208.75: -36.3,
                209.0: -48.5, 209.25: -22.5, 209.5: -22.1, 209.75: -19.0}
    rms = _curve(TOTAL, db=-20.0, quiet=[(188.0, 190.0, -45.0)] + [(t, t + 0.25, v) for t, v in measured.items()])
    old = Edges(tr, TOTAL, 15.0, 59.0).fit((189.0, 208.7), (190.0, 208.66))
    assert old is not None and old.end == 208.66 and old.end_kind == "frase_colada"  # o defeito: corta o "mar"
    res = Edges(tr, TOTAL, 15.0, 59.0, energy=(rms, RATE)).fit((189.0, 208.7), (190.0, 208.66))
    assert res is not None and res.end_kind == "frase_colada"
    assert 208.9 <= res.end <= 209.2 and _db_at(rms, res.end) <= -45.0, res.end  # no meio do respiro


# ----------------------------------------------------------------------------- duracao ideal do jogo (GTA VI)
def _sentences_tr(t0: float, t1: float, total: float = 200.0) -> Transcript:
    """Frases de 3,4 s (5 palavras, ponto no fim) com 1 s de pausa entre elas, de t0 a t1."""
    segs, t = [], t0
    while t + 3.4 <= t1:
        segs.append(_words(t, t + 3.4, 5, last="fim.", first="Frase"))
        t += 4.4
    return _tr(segs, total)


def test_window_over_the_ideal_is_trimmed_around_the_core_with_whole_sentences():
    tr = _sentences_tr(90.0, 160.0)
    core, desired = (112.0, 128.0), (100.0, 144.0)
    plain, why = Edges(tr, 200.0, 12.0, 45.0).fit_window(desired, core, peaks=[120.0])
    assert plain is not None and plain.duration > 40.0, why  # sem faixa ideal: igual a antes
    res, why = Edges(tr, 200.0, 12.0, 45.0, ideal_max=35.0).fit_window(desired, core, peaks=[120.0])
    assert res is not None, why
    assert 20.0 <= res.duration <= 35.0 + 1e-6, res
    assert res.start <= 112.0 and res.end >= 128.0 and res.start <= 120.0 <= res.end
    assert res.start_kind.startswith("frase") and res.end_kind.startswith("frase"), res
    assert any("duração ideal" in n for n in res.notes)


def test_core_longer_than_the_ideal_is_never_vetoed_only_loses_the_leftovers():
    tr = _sentences_tr(90.0, 160.0)
    core, desired = (104.4, 142.0), (96.0, 152.0)
    res, why = Edges(tr, 200.0, 12.0, 59.0, ideal_max=35.0).fit_window(desired, core)
    assert res is not None, why
    assert res.start <= 104.4 and res.end >= 142.0
    assert res.duration <= (142.0 - 104.4) + 3.5, res


def test_ideal_at_or_above_the_max_changes_nothing():
    tr = _sentences_tr(90.0, 160.0)
    a, _ = Edges(tr, 200.0, 12.0, 45.0).fit_window((100.0, 144.0), (112.0, 128.0))
    b, _ = Edges(tr, 200.0, 12.0, 45.0, ideal_max=45.0).fit_window((100.0, 144.0), (112.0, 128.0))
    assert (a.start, a.end) == (b.start, b.end)
