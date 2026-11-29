"""Bordas dos cortes, revisao com contexto, legenda e "Refazer com IA" (defeitos da rodada claude-v2).

Os tempos e as falas imitam as transcricoes reais da rodada (felps: efeito Streisand e o corte do Alan; CNN Brasil:
"complicar ela ainda mais" e a pergunta sobre o Japao). Tudo com cliente falso do Claude: nenhum teste chama a rede.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import numpy as np

from clipador.ai import bordas, llm, selection
from clipador.ai.bordas import Edges
from clipador.ai.llm import LLMInfo
from clipador.ai.selection import Candidate, SelectionPrefs, select_clips
from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals
from clipador.media.captions import Word, build_srt, phrase_pages

RATE = 4


def _signals(total: float, events: list[tuple[float, float]] = ()) -> Signals:
    n = int(total * RATE)
    rng = np.random.default_rng(5)
    sig = Signals(rate=RATE, rms_db=(-40.0 + rng.normal(0, 0.3, n)).astype(np.float32),
                  motion=(2.0 + rng.normal(0, 0.15, n)).astype(np.float32),
                  cols=np.zeros((n, 32), np.float32), brightness=np.full(n, 90, np.float32),
                  cuts=np.zeros(0, np.float32))
    for a, b in events:
        sig.rms_db[int(a * RATE):int(b * RATE)] = -8.0
        sig.motion[int(a * RATE):int(b * RATE)] = 12.0
    return sig


def _tr(segments: list[tuple[float, float, str]], total: float) -> Transcript:
    """Transcricao com os tempos reais de cada segmento; as palavras dividem o segmento por igual (coladas, como o
    reconhecimento de fala entrega numa fala corrida)."""
    segs = []
    for i, (a, b, text) in enumerate(segments):
        ws = text.split()
        step = (b - a) / len(ws)
        words = [{"t0": round(a + k * step, 2), "t1": round(a + (k + 1) * step, 2), "text": w, "p": 1.0}
                 for k, w in enumerate(ws)]
        segs.append({"id": i, "start": a, "end": b, "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


# recorte de 80 s da marca do felps (tecla em 60 s): a transcricao do recorte nao tem pontuacao entre 14 e 32 s
STREISAND_MARK = [
    (0.00, 3.19, "do Alan"), (3.19, 4.91, "sabendo que ele vai abrir"), (5.36, 6.82, "efeito o que?"),
    (7.00, 9.24, "efeito Streisand é o que aconteceu"), (9.24, 10.92, "com a Barbara Streisand"),
    (10.92, 12.92, "quando tiraram foto"), (14.06, 15.34, "numa orla"), (15.34, 17.12, "de praia assim, de várias"),
    (17.12, 19.10, "mansões que tinha ali por perto"), (19.10, 20.90, "e a Barbara Streisand"),
    (20.90, 23.18, "ela tinha uma casa"), (23.18, 25.26, "uma das mansões foi fotografada"),
    (25.26, 27.04, "e aí ela pediu"), (27.04, 29.44, "o fotógrafo tirar a foto"),
    (29.44, 37.82, "dela, da mansão ali, até processou o fotógrafo. Só que nessa ficou público, agora sim sabendo"),
    (37.82, 44.02, "que uma das mansões era dela. Então ela querendo tirar a foto do ar para que ninguém"),
    (44.02, 51.88, "soubesse que a mansão é dela, gerou para que todo mundo soubesse que a mansão é dela."),
    (52.84, 57.88, "Aí sim todo mundo viu a foto e sabia qual era a mansão. Rolou absolutamente a mesma"),
    (57.88, 60.55, "coisa com o bagulho"), (60.55, 62.33, "do álbum. Isso faz tempo, tá? Tanto é que"),
    (62.33, 64.67, "o nome disso é efeito Streisand."), (64.85, 66.17, "Que é quando você"),
    (66.17, 68.43, "tentando fazer com que algo não"), (68.43, 70.49, "tenha popularidade, faz"),
    (70.49, 72.55, "com que tenha absolutamente mais."), (73.69, 74.65, "Absurdamente mais."),
    (75.47, 76.47, "Esse é"), (76.47, 78.29, "o efeito Streisand, entendeu?"),
]


def _fake_claude(monkeypatch, *, clips: list[dict] | None = None, judge=None, calls: list | None = None):
    def fake(system, user, schema, **kw):
        purpose = kw.get("purpose")
        if calls is not None:
            calls.append((purpose, user))
        if purpose == "selecao_cortes":
            return {"clips": clips or []}
        if purpose == "avaliar_cortes":
            return judge(user) if judge else {"items": []}
        return {"items": []}

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("anthropic", "claude-teste", False))
    monkeypatch.setattr(selection.llm, "complete_json", fake)


def _clip(first, last, ctx, pay, start, end, score=75.0) -> dict:
    return {"first_line": first, "last_line": last, "context_line": ctx, "payoff_line": pay, "start": start,
            "end": end, "kind": "historia", "title": "O efeito Streisand", "hook_text": "Ela quis esconder a casa",
            "reason": "Explica o efeito Streisand do começo ao fim.", "score": score}


# ----------------------------------------------------------------------------- 1) efeito Streisand (felps)
def test_streisand_mark_starts_where_she_is_named_and_ends_at_the_end_of_a_sentence(monkeypatch):
    """claude-v2, corte 9: o aparo dos 59 s tirava frase inteira pelo comeco e o corte comecava em "Só que nessa
    ficou público"; com pontos de corte menores que a frase e o contexto do Claude, ele comeca em "e a Barbara
    Streisand" e termina num fim de frase."""
    tr = _tr(STREISAND_MARK, 80.0)
    sig = _signals(80.0, [(53.5, 55.0), (70.5, 72.0)])
    _fake_claude(monkeypatch, clips=[_clip(2, 27, 9, 24, 5.36, 78.29)])
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                                marks=[60.0], mark_meta=[{"source": "key"}], live_offset=140.73, talk=True,
                                live_kind="mark")
    assert len(chosen) == 1
    c = chosen[0]
    text = tr.text_between(c.start, c.end)
    assert text.startswith("e a Barbara Streisand") and not text.startswith("Só que")
    assert text.endswith("mais.") and c.duration <= 59.0
    assert c.source == "marca" and c.reason.startswith("Você marcou")
    # a janela proposta pelo Claude fica registrada para auditoria (resumo da selecao e sinais do corte)
    prop = info["propostas_ia"][0]
    assert prop["janela"] == [5.36, 78.29] and prop["janela_live"] == [146.09, 219.02]
    assert prop["linha_contexto"] == 9 and prop["linha_fecho"] == 24
    assert prop["destino"].startswith("virou corte") and prop["janela_final"] == [c.start, c.end]
    assert c.signals["janela_ia"] == [5.36, 78.29] and c.signals["origem_janela"] == "marca"
    assert c.signals["qualidade"] == selection.quality(c) and c.signals["borda_fim"] == "frase"
    json.dumps(info)  # o resumo vai para o banco como JSON


def test_mark_alone_without_the_ai_also_keeps_who_she_is():
    tr = _tr(STREISAND_MARK, 80.0)
    sig = _signals(80.0, [(53.5, 55.0), (70.5, 72.0)])
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                             marks=[60.0], talk=True, live_kind="mark")
    c = chosen[0]
    text = tr.text_between(c.start, c.end)
    assert "Barbara Streisand ela tinha uma casa" in text and not text.startswith(("Só que", "ela", "dela"))
    assert text.rstrip().endswith((".", "?")) and c.duration <= 59.0


def test_ai_proposal_whose_context_and_payoff_do_not_fit_is_vetoed_and_the_reason_is_recorded(monkeypatch):
    """Do contexto (L3, 7 s) ao fecho (L27, 78 s) sao 71 s: nao cabe em 59 s. A proposta e vetada nas bordas (sem
    cortar o contexto nem o fecho), e o motivo fica no resumo."""
    tr = _tr(STREISAND_MARK, 80.0)
    sig = _signals(80.0, [(53.5, 55.0), (70.5, 72.0)])
    _fake_claude(monkeypatch, clips=[_clip(3, 27, 3, 27, 7.0, 78.29)])
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                                marks=[60.0], talk=True, live_kind="mark")
    prop = info["propostas_ia"][0]
    assert prop["destino"].startswith("vetado nas bordas") and "núcleo" in prop["destino"]
    assert info["vetados_pelas_bordas"] >= 1
    assert all(c.signals.get("janela_ia") is None for c in chosen)


def test_edges_cut_the_tail_after_the_payoff_before_the_context():
    """Aparo dos 59 s: primeiro as folgas, depois o que vem depois do fecho; o contexto nunca sai."""
    tr = _tr(STREISAND_MARK, 80.0)
    e = Edges(tr, 80.0, 15.0, 59.0)
    res = e.fit((5.36, 78.74), (19.10, 72.55))
    assert res is not None and res.start <= 19.10 and res.end >= 72.55 and res.duration <= 59.0
    assert tr.text_between(res.start, res.end).startswith("e a Barbara Streisand")
    assert e.fit((5.36, 78.74), (7.0, 78.29)) is None  # contexto e fecho nao cabem: veto


# ----------------------------------------------------------------------------- 2) CNN 13: fala colada na borda
CNN_MARK = [
    (0.00, 3.88, "de cada CMEI para superar essa condição de complexidade."),
    (4.16, 9.90, "Agora, eu vou te contar uma coisa, você falou, há 30 anos atrás eu já pensava assim, já,"),
    (10.20, 15.48, "e eu acho que tenho a honra de voltar a dirigir a Secretaria Municipal de Curitiba,"),
    (15.72, 24.26, "a partir do convite que o prefeito me fez, também por isso, porque Curitiba entendeu,"),
    (24.60, 29.62, "e o prefeito entendeu, que era a hora de a gente recuperar essas coisas."),
    (30.06, 39.36, "Eu não estaria aqui se eu não tivesse apoio de todas essas pessoas que estão aqui entendendo que "
                   "isso é um momento importante para nós."),
    (39.50, 46.16, "É um momento de conversa, de reflexão, de superação de dificuldades, mas é um momento acima de "
                   "tudo."),
    (46.34, 48.70, "Eu sempre uso duas palavras para definir isso."),
    (48.94, 57.86, "De respeito, o respeito é o que nós temos desde o nosso primeiro minuto de contato, desde o "
                   "nosso primeiro minuto de conversa e de confiança,"),
    (57.86, 72.26, "que é o que a gente constrói ao longo do tempo, a confiança leva tempo para ser produzida, mas a "
                   "conversa, a forma democrática de a gente trazer os problemas,"),
    (72.42, 79.88, "de a gente buscar as soluções e de construir caminhos, a sociedade já é muito complexa para a "
                   "gente querer complicar ela ainda."),
]


def test_speech_glued_to_the_end_of_the_mark_clip_is_not_an_ending():
    """claude-v2, corte 13: o recorte de 80 s acaba em "complicar ela ainda" (o "mais" ficou fora) e o
    reconhecimento pos ponto em "ainda." porque o audio acabou. Isso nao e fim de frase: a marca e vetada (sem
    corte), e a parte dona da live refaz o momento com a fala inteira."""
    tr = _tr(CNN_MARK, 80.0)
    e = Edges(tr, 80.0, 15.0, 59.0)
    assert all(edge.t < 79.5 for edge in e.ends)
    chosen, info = select_clips(tr, _signals(80.0), SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                                marks=[60.0], talk=True, live_kind="mark")
    assert chosen == [] and info["marca_vetada"].startswith("vetado nas bordas")


def test_the_part_redoes_the_mark_with_the_whole_sentence():
    off = 90.48
    segs = [(a + off, b + off, t) for a, b, t in CNN_MARK[:-1]]
    segs += [(72.42 + off, 80.17 + off, "de a gente buscar as soluções e de construir caminhos, a sociedade já é "
                                        "muito complexa para a gente querer complicar ela ainda mais."),
             (81.2 + off, 86.0 + off, "Obrigado, secretário, pela participação aqui no painel de hoje."),
             (87.0 + off, 95.0 + off, "A gente segue agora com a próxima convidada para falar de educação.")]
    total = 300.0
    tr = _tr(segs, total)
    chosen, _ = select_clips(tr, _signals(total), SelectionPrefs(min_duration=15, max_duration=59, max_clips=1),
                             marks=[150.48], own=(0.0, 285.0), talk=True, live_kind="segment")
    mark = next(c for c in chosen if c.source == "marca")
    assert tr.text_between(mark.start, mark.end).endswith("complicar ela ainda mais.")


# ----------------------------------------------------------------------------- 3) CNN 14: pergunta sem resposta
JAPAN = [
    (247.99, 252.01, "a evolução da educação e não conseguem perceber se aquela criança está aprendendo ou não."),
    (252.27, 255.73, "Eu pergunto qual é a importância, e a gente tem agora dois minutos, Ana."),
    (256.03, 257.81, "Desculpa te dar um tempo para responder nisso."),
    (258.01, 262.07, "Mas qual é a importância de a gente tentar trazer esses pais para dentro da escola também?"),
    (262.07, 268.19, "Eu morei no Japão e eu via muito isso, a participação, e sei que você estudou no Japão, você "
                     "passou pelo Japão também, não foi?"),
    (269.67, 278.15, "A gente viu os pais japoneses dentro da escola, participando da vida escolar, nas festas, nos "
                     "eventos, na arrumação das salas."),
    (278.83, 281.65, "Depois de um evento como esse, os pais arrumam o salão."),
    (282.07, 288.03, "Eu pergunto para você qual é a importância de ter esses pais na escola para a gente falar de "
                     "avanço na educação."),
    (288.13, 291.81, "Indo além de inteligência artificial, mas participação física mesmo."),
    (292.07, 305.57, "A participação das famílias é fundamental, acho que você já traz isso como muito mais uma "
                     "defesa do que uma pergunta, mas o desafio é como trazer essas famílias."),
    (305.57, 312.29, "E eu diria que a gente precisa fazer com que a educação seja uma prioridade para o país."),
    (313.94, 324.96, "A gente precisa desnaturalizar o fracasso escolar, porque muitas vezes a gente não se comove."),
]


def test_question_without_the_answer_is_extended_to_the_answer():
    """claude-v2, corte 14: o corte dos sinais (262-278 s) era a preparacao da pergunta, sem a resposta. A janela
    vai ate o fim da resposta (312 s), que cabe em 59 s."""
    tr = _tr(JAPAN, 330.0)
    e = Edges(tr, 330.0, 15.0, 59.0)
    res, why = e.fit_window((261.72, 278.6), (271.75, 273.35))
    assert res is not None and why == "" and res.question
    text = tr.text_between(res.start, res.end)
    assert "Eu pergunto para você" in text and text.endswith("prioridade para o país.")
    assert res.duration <= 59.0
    # sem caber em 40 s: a pergunta sem resposta e vetada
    res, why = e.fit_window((261.72, 278.6), (271.75, 273.35), max_duration=40.0)
    assert res is None and "pergunta sem a resposta" in why


def test_tag_questions_are_not_questions_waiting_for_an_answer():
    """"Esse é o efeito Streisand, entendeu?" e "..., não foi?" nao pedem resposta: o corte nao cresce."""
    tr = _tr(STREISAND_MARK, 80.0)
    e = Edges(tr, 80.0, 15.0, 59.0)
    res, _ = e.fit_window((19.0, 78.74), (19.10, 72.55))
    assert res is not None and not res.question


def test_signal_cut_of_the_japan_question_comes_out_with_the_answer():
    tr = _tr(JAPAN, 330.0)
    sig = _signals(330.0, [(272.0, 273.5)])
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1), talk=True)
    c = next(c for c in chosen if c.start <= 272.75 <= c.end)
    assert tr.text_between(c.start, c.end).endswith("prioridade para o país.") and c.duration <= 59.0


# ----------------------------------------------------------------------------- 4) felps: o Alan sem contexto
ALAN = [
    (91.0, 96.0, "Pegaram um clipe de oito anos atrás chamando a Xbox de lixo e espalharam."),
    (193.62, 199.04, "Aí sim, todo mundo viu a foto, rolou absolutamente a mesma coisa"),
    (200.21, 202.37, "com o bagulho do Alain. Isso faz tempo, tá?"),
    (202.59, 216.75, "Tanto é que o nome disso é efeito Streisand, que é quando você esconde e todo mundo vê."),
    (225.12, 226.42, "E aí, mano,"), (226.56, 228.66, "eles fizeram isso querendo fazer com que"),
    (228.66, 230.76, "de certa forma o Alan, por exemplo,"), (231.12, 232.12, "sofresse algo"),
    (232.68, 234.38, "em streamar um dia"), (234.38, 236.44, "antes. O tanto"),
    (236.44, 238.06, "de gente que estourou pra"), (238.06, 240.26, "agora sim eu vou abrir a live do Alan"),
    (240.26, 242.18, "pra assistir porque agora eu sei."), (244.08, 245.14, "É absurdo."),
]


def _alan_cut(tr: Transcript) -> Candidate:
    c = Candidate(start=224.77, end=242.63, kind="reacao", score=60.0, source="sinais", peaks=[238.25],
                  signals={"palavras": len(tr.words(224.77, 242.63)), "pico": 0.6}, base_score=60.0)
    c.core = (237.25, 238.85)
    return c


def test_judge_vetoes_a_cut_whose_own_reason_says_the_context_is_missing(monkeypatch):
    """claude-v2, corte 10: o Claude respondeu keep=true com "apesar de faltar o contexto do que foi feito" e o
    corte de 18 s entrou. O motivo que admite a falta de contexto agora veta."""
    tr = _tr(ALAN, 400.0)
    c = _alan_cut(tr)
    seen = {}

    def judge(user):
        seen["user"] = user
        return {"items": [{"index": 0, "keep": True, "score": 70, "title": "O Alan", "hook_text": "",
                           "kind": "reacao", "reason": "Reação ao que fizeram com o Alan, apesar de faltar o "
                                                       "contexto do que foi feito."}]}

    _fake_claude(monkeypatch, judge=judge)
    stats: dict = {}
    out, judged, vetoed = selection._judge_signal_cuts([c], tr, "", SelectionPrefs(), stats=stats)
    assert (judged, vetoed) == (1, 1) and out == []
    assert stats["revisao"][0]["decisao"].startswith("vetado: falta contexto")
    # o juiz ve a fala de antes e de depois do corte, com as linhas marcadas
    assert "(antes do corte) Tanto é que o nome disso" in seen["user"]
    assert "(depois do corte) É absurdo." in seen["user"] and "(no corte) E aí, mano," in seen["user"]
    for field in ("self_contained", "missing", "context_line", "end_line"):
        assert field in selection.JUDGE_SCHEMA["properties"]["items"]["items"]["required"]


def test_missing_context_that_does_not_fit_is_vetoed_and_one_that_fits_is_added(monkeypatch):
    tr = _tr(ALAN, 400.0)
    edges = Edges(tr, 400.0, 15.0, 59.0)

    def refit(c, cs, ce):
        core = (min(cs, c.core[0]) if cs is not None else c.core[0],
                max(ce, c.core[1]) if ce is not None else c.core[1])
        res, _ = edges.fit_window((min(c.start, cs or c.start), max(c.end, ce or c.end)), core)
        if res is None:
            return False
        c.start, c.end = res.start, res.end
        return True

    # o contexto ("Pegaram um clipe de oito anos atrás...") esta a 2 min: nao cabe, veta
    far = _alan_cut(tr)
    _fake_claude(monkeypatch, judge=lambda user: {"items": [{
        "index": 0, "keep": True, "self_contained": False, "missing": "contexto", "context_line": 0,
        "end_line": -1, "score": 70, "title": "O Alan", "hook_text": "", "kind": "reacao",
        "reason": "Reação ao clipe espalhado."}]})
    out, _, vetoed = selection._judge_signal_cuts([far], tr, "", SelectionPrefs(), refit=refit)
    assert vetoed == 1 and out == []

    # o contexto logo antes (o efeito Streisand) cabe: a janela cresce ate ele...
    near = _alan_cut(tr)
    _fake_claude(monkeypatch, judge=lambda user: {"items": [{
        "index": 0, "keep": True, "self_contained": False, "missing": "contexto", "context_line": 3,
        "end_line": -1, "score": 70, "title": "O Alan", "hook_text": "", "kind": "reacao",
        "reason": "Reação ao clipe espalhado."}]})
    stats: dict = {}
    out, _, vetoed = selection._judge_signal_cuts([near], tr, "", SelectionPrefs(), refit=refit, stats=stats)
    assert vetoed == 0 and out == [near] and near.start <= 202.59
    assert tr.text_between(near.start, near.end).startswith("Tanto é que o nome disso")
    assert stats["revisao"][0]["decisao"].startswith("estendido")
    # ...mas se esse contexto ja e outro corte da live, o corte sai
    again = _alan_cut(tr)
    out, _, vetoed = selection._judge_signal_cuts([again], tr, "", SelectionPrefs(), refit=refit,
                                                  existing=[{"id": 9, "start": 173.55, "end": 219.47}])
    assert vetoed == 1 and out == []


def test_judge_reads_signal_cuts_that_overlap_an_ai_window(monkeypatch):
    """claude-v2, CNN 14: o corte dos sinais que se sobrepunha a um trecho da IA nunca passava pela revisao."""
    tr = _tr(ALAN, 400.0)
    c = _alan_cut(tr)
    ai = Candidate(start=220.0, end=246.0, kind="historia", score=40.0, source="ia", proposed=(220.0, 246.0))
    seen = []
    _fake_claude(monkeypatch, judge=lambda user: seen.append(user) or {"items": []})
    selection._judge_signal_cuts([c, ai], tr, "", SelectionPrefs())
    assert seen and "[0] corte de 3:44.8" in seen[0]


# ----------------------------------------------------------------------------- 5) _pick: a IA antes da cota
def test_ai_window_is_absorbed_even_with_the_quota_full():
    """claude-v2, CNN 14: o corte dos sinais entrava primeiro, a cota (1) enchia e o laco parava antes de deixar o
    trecho da IA (com a resposta) passar a janela para ele."""
    sig = Candidate(start=262.07, end=278.6, kind="historia", score=58.8, source="sinais", peaks=[272.75])
    ai = Candidate(start=258.01, end=312.74, kind="historia", title="A escola e os pais", score=55.8, source="ia",
                   peaks=[272.75], proposed=(258.01, 312.29), reason="Pergunta e resposta.")
    chosen = selection._pick([sig, ai], max_clips=1)
    assert len(chosen) == 1 and (chosen[0].start, chosen[0].end) == (258.01, 312.74)
    assert chosen[0].source == "ia+sinais"


# ----------------------------------------------------------------------------- 6) legenda: maiuscula solta
def test_missing_period_between_segments_is_added_for_captions_and_srt():
    """claude-v2, corte 12: "Se você passa, você muda o dia Uma linha" (dois segmentos sem ponto, palavras
    coladas). O ponto entra na palavra anterior, e legenda, SRT e prompts usam o mesmo fim de frase."""
    tr = _tr([(58.46, 59.90, "O tempo no mundo é doido"), (59.90, 61.44, "Existe uma linha"),
              (61.44, 64.06, "Se você passa, você muda o dia"), (64.06, 66.90, "Uma linha no meio do oceano"),
              (66.90, 68.48, "e a Barbara Streisand pediu"), (68.48, 70.0, "Barbara tinha uma casa"),
              (70.0, 71.0, "Eu acho"), (71.0, 72.5, "muito doido isso.")], 80.0)
    assert tr.mark_sentence_ends() == 4
    assert "o dia. Uma linha" in tr.text_between(61.0, 66.0) and "é doido. Existe" in tr.text_between(58, 61)
    assert "pediu Barbara" in tr.text_between(66.9, 70.0)  # nome proprio (aparece no meio de outra frase)
    assert "casa. Eu acho" in tr.text_between(68.0, 72.5)  # "Eu" com maiuscula so vem no comeco da frase
    assert tr.segments[2]["text"].endswith("dia.")
    words = [Word(w["t0"] - 58.0, w["t1"] - 58.0, w["text"]) for w in tr.words(58.4, 67.0)]
    srt = build_srt(words)
    assert "dia Uma" not in srt and "dia." in srt
    for page in phrase_pages(words):
        text = " ".join(w.text for w in page.words)
        assert "dia Uma" not in text and "doido Existe" not in text


def test_load_transcript_marks_sentence_ends_and_keeps_glossary_names(tmp_path):
    from clipador.pipeline import load_transcript

    tr = _tr([(0.0, 2.0, "a gente falou do felps"), (2.0, 4.0, "Felps tinha razão"),
              (4.0, 6.0, "isso foi ontem"), (6.0, 8.0, "Depois ele saiu")], 10.0)
    path = tmp_path / "transcript.json"
    tr.save(path)
    loaded = load_transcript(path, {"glossary": [["felps", "Felps"]]})
    text = loaded.text_between(0, 10)
    assert "Felps Felps tinha" in text and "ontem. Depois" in text


# ----------------------------------------------------------------------------- 7) Refazer com IA sem depender da ordem
def _cand(source: str, start: float, end: float, base: float, edge: float, anchor: float | None = None) -> Candidate:
    c = Candidate(start=start, end=end, kind="historia", score=base + (15 if source == "marca" else 0),
                  source=source, base_score=base, edge_pts=edge, anchor=anchor)
    return c


def _existing(c: Candidate, cid: int, kind: str) -> dict:
    return {"id": cid, "start": c.start, "end": c.end, "score": c.score, "replaceable": True, "kind": kind,
            "quality": selection.quality(c)}


def _winner(first: tuple[Candidate, str], second: tuple[Candidate, str]) -> str:
    """O primeiro video ja fez o corte; o segundo e refeito depois. Devolve o tipo do video que fica com o lance."""
    (a, kind_a), (b, kind_b) = first, second
    b = Candidate(**{**b.__dict__, "replaces": []})
    verdict = selection._against_existing(b, [_existing(a, 1, kind_a)], SelectionPrefs(max_duration=59.0), 600.0,
                                          live_kind=kind_b)
    return kind_b if verdict == "merged" else kind_a


def test_redo_order_does_not_change_which_cut_of_the_same_moment_stays():
    """claude-v2: a marca refeita antes da parte trocava o corte da parte (bonus de 15 pontos e "forte" por ser
    marca); com a parte refeita antes, a marca saia "já cortada". Agora a regra e simetrica: fica o de melhor
    qualidade (nota sem o bonus + bordas) e, no empate, o da parte."""
    part = _cand("ia", 159.84, 215.84, base=65.7, edge=5.0)  # comeca em "E a Barbara Streisand"
    mark = _cand("marca", 173.55, 219.47, base=55.2, edge=-10.0, anchor=200.73)  # comeca em "Só que nessa"
    assert _winner((part, "segment"), (mark, "mark")) == "segment"
    assert _winner((mark, "mark"), (part, "segment")) == "segment"
    # marca com bordas melhores ganha nas duas ordens
    good_mark = _cand("marca", 160.0, 215.6, base=70.0, edge=5.0, anchor=200.73)
    weak_part = _cand("sinais", 173.5, 219.0, base=55.0, edge=-10.0)
    assert _winner((weak_part, "segment"), (good_mark, "mark")) == "mark"
    assert _winner((good_mark, "mark"), (weak_part, "segment")) == "mark"
    # empate: fica a parte, qualquer que seja a ordem
    tie_part = _cand("ia", 160.0, 215.0, base=60.0, edge=0.0)
    tie_mark = _cand("marca", 161.0, 216.0, base=60.0, edge=0.0, anchor=200.0)
    assert _winner((tie_part, "segment"), (tie_mark, "mark")) == "segment"
    assert _winner((tie_mark, "mark"), (tie_part, "segment")) == "segment"


def test_old_cuts_without_quality_lose_the_mark_bonus():
    from clipador.pipeline import _clip_quality

    old_mark = SimpleNamespace(signals={"fonte": "marca"}, score=70.2)
    assert _clip_quality(old_mark) == 55.2
    assert _clip_quality(SimpleNamespace(signals={"fonte": "ia", "qualidade": 68.2}, score=80.0)) == 68.2
    assert _clip_quality(SimpleNamespace(signals={"fonte": "sinais"}, score=48.0)) == 48.0


def test_edges_module_never_imports_the_network():
    assert not hasattr(bordas, "llm") and llm.LLMError
