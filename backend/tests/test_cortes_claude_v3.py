"""Defeitos da rodada claude-v3 (avaliacao independente dos cortes do felps e da CNN Brasil refeitos com o Claude).

Os tempos e as falas imitam as transcricoes reais da copia claude-v3 (felps: efeito Streisand, Linha Internacional de
Data; CNN Brasil: fracasso escolar). Tudo com cliente falso do Claude: nenhum teste chama a rede.
"""

from __future__ import annotations

import numpy as np
from sqlalchemy import select

from clipador.ai import selection
from clipador.ai.bordas import Edges, end_kind_ok, start_kind_ok
from clipador.ai.llm import LLMInfo
from clipador.ai.selection import Candidate, SelectionPrefs, select_clips
from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals
from clipador.media.captions import Word, build_srt, sentence_case

RATE = 4


def _signals(total: float, events: list[tuple[float, float]] = ()) -> Signals:
    n = int(total * RATE)
    rng = np.random.default_rng(7)
    sig = Signals(rate=RATE, rms_db=(-40.0 + rng.normal(0, 0.3, n)).astype(np.float32),
                  motion=(2.0 + rng.normal(0, 0.15, n)).astype(np.float32),
                  cols=np.zeros((n, 32), np.float32), brightness=np.full(n, 90, np.float32),
                  cuts=np.zeros(0, np.float32))
    for a, b in events:
        sig.rms_db[int(a * RATE):int(b * RATE)] = -8.0
        sig.motion[int(a * RATE):int(b * RATE)] = 12.0
    return sig


def _tr(segments: list[tuple], total: float) -> Transcript:
    """Segmentos com os tempos reais; as palavras dividem o segmento por igual, salvo quando vem a lista de palavras
    com os tempos reais (4o item)."""
    segs = []
    for i, seg in enumerate(segments):
        a, b, text = seg[:3]
        if len(seg) > 3:
            words = [{"t0": t0, "t1": t1, "text": w, "p": 1.0} for w, t0, t1 in seg[3]]
        else:
            ws = text.split()
            step = (b - a) / len(ws)
            words = [{"t0": round(a + k * step, 2), "t1": round(a + (k + 1) * step, 2), "text": w, "p": 1.0}
                     for k, w in enumerate(ws)]
        segs.append({"id": i, "start": a, "end": b, "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


def _fake_claude(monkeypatch, *, clips=None, judge=None):
    def fake(system, user, schema, **kw):
        purpose = kw.get("purpose")
        if purpose == "selecao_cortes":
            return {"clips": list(clips or [])}
        if purpose == "avaliar_cortes":
            return judge(user) if judge else {"items": []}
        return {"items": []}

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("anthropic", "claude-teste", False))
    monkeypatch.setattr(selection.llm, "complete_json", fake)


def _prop(first, last, ctx, pay, start, end, score, title="Proposta") -> dict:
    return {"first_line": first, "last_line": last, "context_line": ctx, "payoff_line": pay, "start": start,
            "end": end, "kind": "historia", "title": title, "hook_text": "", "reason": "Trecho completo.",
            "score": score}


# ----------------------------------------------------------------------------- felps, video 3 (marca 3)
# recorte de 80 s da marca 3 (tecla em 60 s = 7:11.7 da live); o lance (a Linha Internacional de Data) foi 17 s antes
LINHA_MARK = [
    (0.00, 1.76, "pra outro dia. Não faz"), (1.76, 3.74, "o menor sentido, mano. É maluquice,"),
    (4.00, 6.40, "velho. É confuso"), (6.40, 7.80, "o horário. Não, não dá, mano."),
    (8.20, 10.14, "Dá pra voltar no tempo. Cadê? Linha"), (10.14, 11.94, "que volta no tempo."),
    (12.20, 13.34, "Não é isso o nome da linha?"), (14.08, 16.38, "Ixi, linha do tempo é o nome de um filme."),
    (16.54, 17.40, "Timeline. Não!"), (18.14, 19.40, "No mar. Pronto."),
    (21.02, 22.52, "Linha internacional da data."), (22.74, 24.60, "Aí faz sentido, né? Uma linha no"),
    (24.60, 26.56, "oceano Pacífico. Ao"), (26.56, 28.44, "cruzar a linha do oeste pro"),
    (28.44, 30.50, "leste, você volta"), (30.50, 31.42, "um dia no calendário."),
    (33.03, 35.59, "Ao cruzar do leste para o oeste, você avança"), (35.59, 36.53, "um dia no calendário."),
    (41.03, 43.19, "É idiota, mano. É idiota."), (48.05, 49.89, "Aqui, ó. Tem um navegador"),
    (49.89, 51.61, "atravessou o Atlântico em um barco"), (51.61, 53.71, "a remo. Há 35"),
    (54.79, 55.25, "anos..."), (55.48, 56.96, "Cadê? Não, não é esse aqui."),
    (58.38, 59.96, "Esse aqui é completamente outra coisa."), (61.32, 62.08, "Aqui, ó."),
    (63.64, 64.56, "Olha isso aqui."), (65.32, 67.46, "Duas ilhas no meio do mar separam os Estados"),
    (67.46, 69.82, "Unidos da Rússia. A distância é pequena."), (69.82, 71.46, "Só que o fuso horário muda bastante."),
    (71.82, 73.50, "Olha o fuso horário. Olha que idiota, gente."), (73.72, 75.02, "O mundo é idiota."),
]


def test_mark_whose_lance_came_long_before_the_key_keeps_the_claude_proposal(monkeypatch):
    """claude-v3, felps marca 3: o filtro "não tem o lance do momento marcado" exigia o corte terminando até 10 s
    antes da tecla. A proposta do Claude (8,2–43,2 s, nota 72) e o próprio candidato da marca (movido para o pico
    em 8,7 s) saíam, e o melhor corte da v2 sumiu. O lance agora é o pico da janela da marca."""
    tr = _tr(LINHA_MARK, 80.0)
    sig = _signals(80.0, [(8.2, 9.4)])
    _fake_claude(monkeypatch, clips=[_prop(4, 18, 4, 18, 8.2, 43.2, 72.0, "Linha Internacional de Data")])
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                                marks=[60.0], mark_meta=[{"source": "key"}], live_offset=371.68, talk=True,
                                live_kind="mark")
    assert len(chosen) == 1
    text = tr.text_between(chosen[0].start, chosen[0].end)
    assert "Linha internacional da data." in text and text.rstrip().endswith((".", "!", "?"))
    assert info["propostas_ia"][0]["destino"].startswith("virou corte")
    assert "não tem o lance" not in info["propostas_ia"][0]["destino"]


def test_mark_moved_to_the_nearest_peak_is_not_dropped_without_the_ai():
    tr = _tr(LINHA_MARK, 80.0)
    chosen, _ = select_clips(tr, _signals(80.0, [(8.2, 9.4)]),
                             SelectionPrefs(min_duration=15, max_duration=59, max_clips=1), marks=[60.0], talk=True,
                             live_kind="mark")
    assert len(chosen) == 1 and chosen[0].source == "marca" and chosen[0].start <= 8.7 <= chosen[0].end


# ----------------------------------------------------------------------------- felps, video 4: revisao x exclusao
def _speech(a: float, b: float, step: float = 3.0) -> list[tuple[float, float, str]]:
    """Fala corrida: uma frase completa a cada `step` segundos."""
    out, t, k = [], a, 0
    while t + step <= b:
        out.append((round(t, 2), round(t + step - 0.3, 2), f"Frase {k} sobre a linha do tempo no mar."))
        t += step
        k += 1
    return out


def test_review_extension_into_a_marked_moment_does_not_take_the_only_slot(monkeypatch):
    """claude-v3, felps video 4: a revisão estendeu o corte dos sinais 61,44–79,72 para 61,44–108,56, dentro da
    marca 3 (já cortada à parte). Ele ficou com a única vaga e o pipeline o descartou depois como repetido: a parte
    2 saiu sem corte e a proposta "Linha de Data na Bahia" (nota 76) caiu "sem vaga". A exclusão vale de novo
    depois da revisão."""
    segs = _speech(0.0, 300.0)
    tr = _tr(segs, 300.0)
    sig = _signals(300.0, [(69.0, 71.0)])
    end_line = next(i for i, s in enumerate(segs) if s[1] >= 99.0)  # dentro dos 30 s mostrados depois do corte
    judge = lambda user: {"items": [{  # noqa: E731
        "index": 0, "keep": True, "self_contained": False, "missing": "desfecho", "context_line": -1,
        "end_line": end_line, "score": 95, "title": "A linha", "hook_text": "", "kind": "historia",
        "reason": "A explicação vem logo depois."}]}
    bahia_a = next(i for i, s in enumerate(segs) if s[0] >= 150.0)
    bahia_b = next(i for i, s in enumerate(segs) if s[1] >= 205.0)
    _fake_claude(monkeypatch, clips=[_prop(bahia_a, bahia_b, bahia_a, bahia_b, segs[bahia_a][0], segs[bahia_b][1],
                                           76.0, "E se a linha passasse na Bahia?")], judge=judge)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                                own=(45.0, 300.0), exclude=[(71.65, 151.65)], talk=True, live_kind="segment")
    assert info["revisao"][0]["decisao"].startswith("estendido")
    assert len(chosen) == 1 and chosen[0].source == "ia" and chosen[0].start >= 149.0
    assert info["ja_cortados_a_parte"] >= 1


# ----------------------------------------------------------------------------- CNN, video 8: cota da parte
def test_strong_second_claude_proposal_gets_an_extra_slot_in_a_short_part(monkeypatch):
    """claude-v3, CNN video 8: a parte de 196 s tem cota 1. "Escola e família precisam parar de se culpar" (nota
    70, sem sobreposição) caía "sem vaga". Proposta do Claude com nota a partir de 65 disputa as vagas extras da
    parte; uma fraca (55) continua de fora."""
    segs = _speech(40.0, 240.0)
    tr = _tr(segs, 240.0)

    def lines(a, b):
        i = next(k for k, s in enumerate(segs) if s[0] >= a)
        j = next(k for k, s in enumerate(segs) if s[1] >= b)
        return i, j, segs[i][0], segs[j][1]

    p1, p2, p3 = lines(73.0, 127.0), lines(145.0, 199.0), lines(205.0, 230.0)
    veto_all = lambda user: {"items": [{  # noqa: E731
        "index": k, "keep": False, "self_contained": False, "missing": "", "context_line": -1, "end_line": -1,
        "score": 10, "title": "", "hook_text": "", "kind": "historia", "reason": "Fala solta."} for k in range(8)]}
    _fake_claude(monkeypatch, clips=[_prop(p1[0], p1[1], p1[0], p1[1], p1[2], p1[3], 78.0, "Fracasso escolar"),
                                     _prop(p2[0], p2[1], p2[0], p2[1], p2[2], p2[3], 70.0, "Escola e família"),
                                     _prop(p3[0], p3[1], p3[0], p3[1], p3[2], p3[3], 55.0, "Fraco")],
                 judge=veto_all)
    chosen, info = select_clips(tr, _signals(240.0), SelectionPrefs(min_duration=15, max_duration=59, max_clips=1,
                                                                    burst_clips=1),
                                own=(45.0, 240.0), talk=True, live_kind="segment")
    fates = {p["titulo"]: p["destino"] for p in info["propostas_ia"]}
    assert len(chosen) == 2 and all(c.source == "ia" for c in chosen)
    assert fates["Fracasso escolar"].startswith("virou corte") and fates["Escola e família"].startswith("virou corte")
    assert fates["Fraco"].startswith("sem vaga")


# ----------------------------------------------------------------------------- felps, video 2: fecho do corte antigo
STREISAND_PART = [
    (138.78, 140.96, "agora que vai abrir a live"), (140.96, 142.20, "do"),
    (142.36, 145.12, "Alan sabendo que ele vai"), (145.12, 147.50, "abrir. Efeito o que?"),
    (147.66, 149.92, "Efeito Streisand é o que aconteceu"), (149.92, 151.60, "com a Barbara Streisand"),
    (151.60, 153.60, "quando tiraram foto"), (154.58, 156.02, "numa orla"),
    (156.02, 158.42, "de praia, assim, de várias mansões"), (158.42, 159.78, "que tinha ali por perto."),
    (160.00, 161.58, "E a Barbara Streisand,"), (161.76, 163.86, "ela tinha uma casa,"),
    (163.96, 165.94, "uma das mansões foi fotografada."), (166.16, 167.74, "E aí, ela pediu"),
    (167.74, 170.12, "pro fotógrafo tirar a foto"), (170.12, 171.72, "dela, da mansão ali."),
    (171.86, 173.42, "Até processou o fotógrafo."), (173.54, 176.18, "Só que nessa, ficou público."),
    (176.64, 177.68, "Agora sim,"), (177.90, 180.20, "sabendo que uma das mansões era dela."),
    (180.54, 182.10, "Então, ela querendo tirar"), (182.10, 183.30, "a foto do ar"),
    (183.30, 185.90, "pra que ninguém soubesse que a mansão"), (185.90, 188.18, "é dela, gerou"),
    (188.18, 189.56, "para que todo mundo"), (190.32, 191.98, "soubesse que a mansão"), (191.98, 192.56, "é dela."),
    (193.62, 195.84, "Aí sim, todo mundo viu a foto, sabia"),
    (195.84, 198.14, "qual era a mansão. Rolou absolutamente"), (198.14, 199.04, "a mesma coisa"),
    (200.21, 202.37, "com o bagulho do Alain. Isso faz tempo, tá?"), (202.59, 204.31, "Tanto é que o nome disso é"),
    (204.31, 206.41, "efeito Streisand, que é quando"), (206.41, 208.51, "você, tentando fazer com que"),
    (208.51, 210.43, "algo não tenha popularidade,"), (210.71, 212.59, "faz com que tenha absolutamente"),
    (212.59, 214.97, "mais. Absurdamente"), (214.97, 216.75, "mais. Esse"), (216.75, 218.47, "é o efeito Streisand,"),
    (218.67, 221.18, "entendeu? Que é o"), (221.18, 223.50, "sobrenome dela, né? Levou o nome dela."),
]


def test_replacing_the_mark_cut_keeps_its_ending(monkeypatch):
    """claude-v3, corte 10: a janela do Claude (147,7–202,4) trocou o corte 9 (159,83–213,73) e terminou em "Isso faz
    tempo, tá?", sem a definição "Tanto é que o nome disso é efeito Streisand... absolutamente mais.", e o motivo
    dizia "Pega o lance inteiro". Agora o corte vai até o fecho do antigo, começando numa frase que diz quem é
    "ela", e cabe em 59 s."""
    tr = _tr(STREISAND_PART, 400.0)
    _fake_claude(monkeypatch, clips=[_prop(4, 30, 4, 29, 147.7, 202.4, 82.0, "A origem do efeito Streisand")])
    old = {"id": 9, "start": 159.83, "end": 213.73, "score": 35.0, "replaceable": True, "kind": "mark",
           "quality": 53.7, "start_kind": "oracao+nome", "end_kind": "frase"}
    chosen, info = select_clips(tr, _signals(400.0), SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                                own=(0.0, 345.0), existing=[old], talk=True, live_kind="segment")
    assert len(chosen) == 1
    c = chosen[0]
    text = tr.text_between(c.start, c.end)
    assert text.startswith("E a Barbara Streisand") and "efeito Streisand, que é quando" in text
    assert text.endswith("absolutamente mais.") and c.duration <= 59.0
    assert c.replaces == [9] and c.whole and "Pega o lance inteiro" in c.reason


def test_the_cut_that_reaches_the_ending_stays_in_either_order():
    """Espelho do teste acima: a parte foi refeita antes (o corte dela termina em "Isso faz tempo, tá?") e a marca
    vem depois com a janela até a definição. Antes ganhava a maior qualidade (a da parte) e o resultado dependia da
    ordem; agora fica a janela que chega ao fecho, nas duas ordens."""
    tr = _tr(STREISAND_PART, 400.0)
    edges = Edges(tr, 400.0, 15.0, 59.0)
    part = {"id": 10, "start": 147.56, "end": 202.53, "score": 70.2, "replaceable": True, "kind": "segment",
            "quality": 72.7, "start_kind": "frase+nome", "end_kind": "frase"}
    mark = Candidate(start=159.65, end=213.0, kind="historia", score=50.0, source="marca", base_score=40.0,
                     edge_pts=5.0, edge_kinds=("frase+nome", "frase_colada"), anchor=200.0)
    verdict = selection._against_existing(mark, [part], SelectionPrefs(max_duration=59.0), 400.0, live_kind="mark",
                                          edges=edges)
    assert verdict == "merged" and mark.replaces == [10]
    # sem chegar ao fecho e com qualidade menor, a marca continua perdendo
    short = Candidate(start=160.0, end=201.0, kind="historia", score=50.0, source="marca", base_score=40.0,
                      edge_pts=0.0, edge_kinds=("frase+nome", "frase"), anchor=200.0)
    assert selection._against_existing(short, [part], SelectionPrefs(max_duration=59.0), 400.0, live_kind="mark",
                                       edges=edges) == "drop"


# ----------------------------------------------------------------------------- CNN: começo no meio da frase
# recorte de 80 s da marca 2 da CNN (tecla em 60 s): a fala ja vinha de 10 s antes do recorte
FRACASSO_MARK = [
    (0.00, 3.94, "Mas o desafio é como trazer essas famílias, né?"),
    (4.34, 10.48, "E eu diria que a gente precisa fazer com que a educação seja uma prioridade para o país."),
    (12.18, 23.74, "A gente precisa desnaturalizar o fracasso escolar, porque muitas vezes a gente não se comove,"),
    (23.88, 28.06, "a gente não se indigna diante de um resultado educacional pífio."),
    (28.06, 38.28, "A gente não se constrange muitas vezes, inclusive, de estar entregando um resultado educacional "
                   "ruim."),
    (38.66, 41.52, "Isso faz com que a gente valorize pouco a educação."),
    (41.60, 45.72, "Os pais também acabam achando que é isso mesmo, meu filho não dá para coisa."),
    (46.28, 53.90, "Eu também não tive condição, o que eu vou fazer ali ajudando se a minha escolaridade também foi "
                   "comprometida."),
    (54.08, 56.60, "Eu também não tive acesso a boas escolas."),
    (56.60, 71.32, "Então, eu diria que as famílias virão à medida que isso se tornar um valor para a nossa sociedade e "
                   "a gente precisa de todo mundo dando esse exemplo, todo mundo ficando indignado, todo mundo se "
                   "importando."),
    (71.54, 79.96, "A questão do se importar é muito séria. Quando o professor se importar, o diretor se importar"),
]


def test_speech_in_progress_at_the_start_of_the_clip_never_opens_a_cut():
    """claude-v3, corte 12: a janela do Claude (linha 0) começava em "Mas o desafio é como trazer essas famílias,
    né?", que continua uma frase de 10 s antes do recorte (borda "fala_em_andamento", só -14 pontos). Agora essa
    fala nunca abre um corte: o contexto pedido passa para o primeiro começo de frase depois dela."""
    tr = _tr(FRACASSO_MARK, 80.0)
    e = Edges(tr, 80.0, 15.0, 59.0)
    assert all(s.t > 3.9 for s in e.starts)
    res = e.fit((0.0, 56.6), (0.0, 56.6))
    assert res is not None and res.start_kind.startswith("frase")
    assert tr.text_between(res.start, res.end).startswith("E eu diria que")


def test_a_cut_starts_at_a_sentence_when_one_fits():
    """claude-v3, ordem inversa: o corte da marca começava em "porque muitas vezes a gente não se comove" (borda
    "oração", -6) porque a frase inteira não cabia com o fim; agora vale o começo de frase que caiba."""
    tr = _tr(FRACASSO_MARK, 80.0)
    e = Edges(tr, 80.0, 15.0, 59.0)
    res = e.fit((11.83, 68.0), (55.0, 58.6))
    text = tr.text_between(res.start, res.end)
    assert start_kind_ok(res.start_kind) and end_kind_ok(res.end_kind)
    assert not text.startswith(("porque", "a gente não se indigna")) and text[0].isupper()


def test_a_start_outside_a_sentence_never_beats_one_inside_a_sentence():
    good = {"id": 1, "start": 10.0, "end": 60.0, "score": 50.0, "replaceable": True, "kind": "segment",
            "quality": 56.1, "start_kind": "frase", "end_kind": "frase"}
    mid = Candidate(start=15.0, end=62.0, kind="historia", score=61.2, source="marca", base_score=61.2,
                    edge_kinds=("oracao", "frase"))
    assert not selection._wins(mid, good, "mark")
    bad = {**good, "quality": 70.0, "start_kind": "oracao"}
    fine = Candidate(start=15.0, end=62.0, kind="historia", score=40.0, source="ia", base_score=40.0,
                     edge_kinds=("frase", "frase"))
    assert selection._wins(fine, bad, "segment")
    # sem o registro das bordas (corte antigo), vale a qualidade
    assert not selection._wins(fine, {**bad, "start_kind": ""}, "segment")


def test_mark_window_is_not_swapped_for_an_ai_window_with_a_worse_start():
    mark = Candidate(start=16.0, end=71.48, kind="historia", score=60.0, source="marca", anchor=60.0,
                     edge_kinds=("frase", "frase"), reason="Você marcou este momento.")
    ai = Candidate(start=0.0, end=56.6, kind="historia", score=70.0, source="ia", proposed=(0.0, 56.6),
                   edge_kinds=("fala_em_andamento", "frase"), title="Outro")
    out = selection._absorb_ai(mark, ai)
    assert out is mark and (mark.start, mark.end) == (16.0, 71.48) and "borda pior" in ai.fate


# ----------------------------------------------------------------------------- CNN: ponto colado na palavra seguinte
EXEMPLO = [
    (118.40, 128.14, "Então, eu diria que a gente precisa de todo mundo dando esse exemplo.",
     [("Então,", 118.40, 118.72), ("eu", 118.88, 119.62), ("diria", 119.62, 119.88), ("que", 119.88, 120.02),
      ("a", 120.02, 120.16), ("gente", 120.16, 120.72), ("precisa", 126.00, 126.36), ("de", 126.36, 126.52),
      ("todo", 126.52, 126.78), ("mundo", 126.78, 127.04), ("dando", 127.04, 127.32), ("esse", 127.32, 127.58),
      ("exemplo.", 127.58, 128.14)]),
    (128.38, 133.12, "Todo mundo ficando indignado, todo mundo se importando.",
     [("Todo", 128.38, 128.96), ("mundo", 128.96, 129.42), ("ficando", 129.42, 130.48),
      ("indignado,", 130.48, 131.34), ("todo", 131.54, 131.70), ("mundo", 131.70, 132.00), ("se", 132.00, 132.30),
      ("importando.", 132.30, 133.12)]),
]


def test_a_period_glued_to_the_next_word_ends_in_the_middle_of_the_breath():
    """claude-v3, corte 13: "exemplo." em 128,14 s e "Todo" em 128,38 s (na outra transcrição a mesma fala vem com
    vírgula). O corte terminava 0,06 s antes de "Todo"; agora a borda é "frase_colada" (vale menos que um fim com
    pausa de verdade) e o corte termina no meio do respiro."""
    tr = _tr(EXEMPLO, 140.0)
    e = Edges(tr, 140.0, 5.0, 59.0)
    edge = next(x for x in e.ends if abs(x.t - 128.14) < 0.01)
    assert edge.kind == "frase_colada" and edge.ok and edge.pad <= 0.12 + 1e-6
    res = e.fit((118.0, 128.3), (118.4, 128.1))
    assert res.end <= 128.38 - 0.1 and res.end_kind == "frase_colada"


# ----------------------------------------------------------------------------- legenda: maiúscula de frase
def test_sentence_after_a_period_starts_with_a_capital_letter():
    """claude-v3, SRT do corte 11: "...faz com que a escola funcione." / "claro que não isoladamente"."""
    tr = _tr([(13.0, 21.0, "é ela que faz com que a escola funcione. claro que não isoladamente,"),
              (21.0, 24.0, "e aí a grande habilidade... das lideranças é saber construir.")], 30.0)
    tr.mark_sentence_ends()
    text = tr.text_between(13.0, 24.0)
    assert "funcione. Claro que não" in text and "habilidade... das" in text
    assert tr.segments[0]["text"].endswith("Claro que não isoladamente,")


def test_cut_starting_in_lowercase_gets_a_capital_in_the_srt_and_captions():
    """claude-v3, SRT do corte 9: "e a Barbara Streisand ela tinha uma casa"."""
    words = [Word(0.0, 0.3, "e"), Word(0.3, 0.5, "a"), Word(0.5, 1.0, "Barbara"), Word(1.0, 1.6, "Streisand"),
             Word(1.6, 2.0, "tinha."), Word(2.1, 2.4, "então"), Word(2.4, 2.8, "foi")]
    srt = build_srt(words)
    assert "E a Barbara Streisand" in srt and "Então foi" in srt
    assert [w.text for w in sentence_case(words)][:2] == ["E", "a"]


# ----------------------------------------------------------------------------- ordem do "Refazer com IA" (CNN)
FRACASSO_PART = [
    (48.10, 51.78, "E indo além de inteligência artificial, mas participação física mesmo."),
    (51.78, 65.56, "A participação das famílias é fundamental, acho que você já traz isso como muito mais uma defesa "
                   "do que uma pergunta, mas o desafio é como trazer essas famílias."),
    (65.56, 72.28, "E eu diria que a gente precisa fazer com que a educação seja uma prioridade para o país."),
    (73.88, 84.94, "A gente precisa desnaturalizar o fracasso escolar, porque muitas vezes a gente não se comove,"),
    (85.66, 89.86, "a gente não se indigna diante de um resultado educacional pífio."),
    (89.86, 100.08, "A gente não se constrange muitas vezes, inclusive, de estar entregando um resultado educacional "
                    "ruim."),
    (100.46, 103.32, "Isso faz com que a gente valorize pouco a educação."),
    (103.42, 107.52, "Os pais também acabam achando que é isso mesmo, meu filho não dá para coisa."),
    (108.12, 115.70, "Eu também não tive condição, o que eu vou fazer ali ajudando se a minha escolaridade também foi "
                     "comprometida."),
    (116.20, 118.40, "Eu também não tive acesso a boas escolas."),
    (118.40, 128.14, "Então, eu diria que as famílias virão à medida que isso se tornar um valor para a nossa sociedade "
                     "e a gente precisa de todo mundo dando esse exemplo."),
    (128.38, 133.12, "Todo mundo ficando indignado, todo mundo se importando."),
    (133.34, 136.14, "A questão do se importar é muito séria."),
]
MARK_OFF, PART_OFF = 301.67, 239.833


_IDS = iter(range(1, 1000))


def _run(monkeypatch, video: str, existing: list[dict]) -> list[dict]:
    """Seleciona o vídeo da marca ou da parte com a proposta do Claude da rodada; devolve os cortes em segundos
    da live."""
    if video == "mark":
        tr, off = _tr(FRACASSO_MARK, 80.0), MARK_OFF
        _fake_claude(monkeypatch, clips=[_prop(0, 8, 0, 8, 0.0, 56.6, 55.0, "Famílias")])
        kw = dict(marks=[60.0], mark_meta=[{"source": "key"}], live_kind="mark")
        prefs = SelectionPrefs(min_duration=15, max_duration=59, max_clips=1)
    else:
        tr, off = _tr(FRACASSO_PART, 240.76), PART_OFF
        _fake_claude(monkeypatch, clips=[_prop(3, 10, 3, 10, 73.73, 127.93, 78.0, "Fracasso escolar")])
        kw = dict(own=(45.0, 240.76), live_kind="segment")
        prefs = SelectionPrefs(min_duration=15, max_duration=59, max_clips=1, burst_clips=1)
    ex = [{**e, "start": e["start"] - off, "end": e["end"] - off} for e in existing]
    chosen, _ = select_clips(tr, _signals(tr.duration), prefs, existing=ex, live_offset=off, talk=True, **kw)
    out = []
    for c in chosen:
        out.append({"id": next(_IDS), "start": round(c.start + off, 2), "end": round(c.end + off, 2),
                    "score": c.score, "replaceable": True, "kind": "mark" if video == "mark" else "segment",
                    "quality": selection.quality(c), "start_kind": c.edge_kinds[0], "end_kind": c.edge_kinds[1],
                    "replaces": list(c.replaces), "text": tr.text_between(c.start, c.end)})
    return out


def _alive(first: list[dict], second: list[dict]) -> list[dict]:
    gone = {r for c in second for r in c["replaces"]}
    return [c for c in first if c["id"] not in gone] + second


def test_redo_order_gives_the_same_cut_of_the_failure_at_school(monkeypatch):
    """claude-v3: na ordem direta ficou o corte da parte (313,36–368,15) e na inversa o da marca (317,67–373,15,
    começando em "porque muitas vezes"). Com as mesmas respostas do Claude, as duas ordens agora dão o mesmo corte,
    começando e terminando numa frase."""
    mark_first = _run(monkeypatch, "mark", [])
    direct = _alive(mark_first, _run(monkeypatch, "segment", mark_first))
    part_first = _run(monkeypatch, "segment", [])
    inverse = _alive(part_first, _run(monkeypatch, "mark", part_first))
    win = lambda cuts: [(c["start"], c["end"]) for c in cuts if c["start"] < 330 and c["end"] > 340]  # noqa: E731
    assert win(direct) == win(inverse) and len(win(direct)) == 1
    final = next(c for c in direct if c["start"] < 330 and c["end"] > 340)
    assert final["text"].startswith("A gente precisa desnaturalizar") and final["text"].endswith("esse exemplo.")


# ----------------------------------------------------------------------------- "Refazer com IA" no vídeo da marca
def _live_setup(mark_clips: list[dict], mark_status: str = "clip_ready") -> dict:
    from clipador.db import session_scope
    from clipador.models import Clip, LiveSession, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        row = LiveSession(project_id=p.id, title="L", segment_seconds=600, overlap_seconds=90, marks=[])
        db.add(row)
        db.flush()
        part = Video(project_id=p.id, title="parte 2", source_type="live", status="ready", stage="done",
                     duration=301.0, summary={"live": {"session_id": row.id, "kind": "segment", "index": 1,
                                                       "offset": 300.0, "own_from": 45.0, "own_to": None}})
        mark_v = Video(project_id=p.id, title="momento", source_type="live", status="ready", stage="done",
                       summary={"live": {"session_id": row.id, "kind": "mark", "mark": 3, "offset": 371.68,
                                         "marks": [60.0]}})
        db.add_all([part, mark_v])
        db.flush()
        for kw in mark_clips:
            db.add(Clip(video_id=mark_v.id, project_id=p.id, start=0.0, end=19.85, **kw))
        row.marks = [{"n": 3, "t": 431.68, "status": mark_status, "video_id": mark_v.id}]
        return {"session": row.id, "part": part.id, "mark": mark_v.id, "project": p.id}


def _part_ctx(ids: dict) -> dict:
    from clipador import live as live_mod

    return live_mod.select_context({"live": {"session_id": ids["session"], "kind": "segment", "offset": 300.0,
                                             "own_from": 45.0, "own_to": None}}, 301.0, {})


def test_clip_ready_mark_without_a_clip_is_redone_by_the_owner_part():
    """claude-v3, felps marca 3: "clip_ready" só com o corte rejeitado (trocado por um corte que depois sumiu). A
    parte excluía a janela dela como "já cortada" e a "Linha Internacional de Data" sumiu das duas partes."""
    ids = _live_setup([dict(status="rendered", approval="rejected", signals={"substituido_por": 4})])
    ctx = _part_ctx(ids)
    assert ctx["exclude"] == [] and ctx["marks"] == [131.68]
    # com o corte do momento na lista (ou recusado pelo usuário), continua cortada à parte
    for kw in (dict(status="rendered"), dict(status="rendered", approval="rejected")):
        ids = _live_setup([kw])
        ctx = _part_ctx(ids)
        assert ctx["exclude"] == [(71.68, 151.68)] and ctx["marks"] == []


def test_new_selection_of_the_mark_without_a_clip_fails_the_mark_and_reselects_the_part():
    """claude-v3, CNN marca 1: a nova seleção do vídeo da marca vetou a janela ("complicar ela ainda") mas a marca
    continuou "clip_ready" (mark_video_result só mexia numa marca "extracted"), e a parte nunca refez o momento."""
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import Job, LiveSession

    ids = _live_setup([])
    live_mod.mark_video_result(ids["mark"], ok=False, reopen=True, error="corta a fala no meio")
    with session_scope() as db:
        m = db.get(LiveSession, ids["session"]).marks[0]
        assert m["status"] == "failed"
        assert db.scalars(select(Job).where(Job.type == "video.select", Job.video_id == ids["part"])).one()
    # o vídeo da marca ainda tem o corte do momento (aprovado): nada muda
    ids = _live_setup([dict(status="rendered", approval="approved")])
    live_mod.mark_video_result(ids["mark"], ok=False, reopen=True)
    with session_scope() as db:
        assert db.get(LiveSession, ids["session"]).marks[0]["status"] == "clip_ready"


def test_redo_with_ai_on_a_mark_video_reopens_the_mark(logged, monkeypatch, tmp_path):
    from clipador.api import ia as ia_mod
    from clipador.db import session_scope
    from clipador.models import LiveSession, Video

    from clipador.config import get_settings

    ids = _live_setup([dict(status="rendered")])
    vdir = get_settings().videos_dir / str(ids["mark"])
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "source.mp4").write_bytes(b"x")
    _tr(FRACASSO_MARK, 80.0).save(vdir / "transcript.json")
    (vdir / "signals.npz").write_bytes(b"x")  # so a existencia importa para a rota
    with session_scope() as db:
        v = db.get(Video, ids["mark"])
        v.path, v.duration = str(vdir / "source.mp4"), 80.0
    monkeypatch.setattr(ia_mod.llm, "resolve", lambda vision=False: LLMInfo("anthropic", "claude-teste", False))
    r = logged.post(f"/api/videos/{ids['mark']}/ai-redo", json={"replace_pending": True})
    assert r.status_code == 200, r.text
    with session_scope() as db:
        assert db.get(LiveSession, ids["session"]).marks[0]["status"] == "extracted"


def test_superseded_note_only_says_whole_moment_when_it_is_true():
    from clipador import pipeline
    from clipador.db import session_scope
    from clipador.models import Clip

    ids = _live_setup([dict(status="rendered"), dict(status="rendered")])
    with session_scope() as db:
        a, b = db.scalars(select(Clip).where(Clip.video_id == ids["mark"])).all()
        pipeline._supersede(db, [a.id], 77, whole=True)
        pipeline._supersede(db, [b.id], 78, whole=False)
        assert "pega o lance inteiro" in a.reason and "pega o lance inteiro" not in b.reason
        assert a.approval == b.approval == "rejected" and b.signals["substituido_por"] == 78
