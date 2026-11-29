"""Marca do operador (F8 ou rotulo) e intencao humana: sempre fica um corte ativo com o momento marcado.

Casos da rodada r2 do GTA 6 (18/11): a marca "Reação" (corte 31, 193,22-213,73 s da live, tecla em 200,7 s) foi
trocada pelo corte 33 (202,43-242,43), que nao tem o momento marcado; o corte 32, aparado no inicio do 31, ficou
sem a virada quando o 31 saiu. Sem rede: nada aqui chama a IA."""
from types import SimpleNamespace

from clipador import pipeline
from clipador.ai.selection import Candidate, SelectionPrefs, _against_existing

PREFS = SelectionPrefs(min_duration=12.0, max_duration=40.0, max_clips=3)
MARK_31 = {"id": 31, "start": 193.22, "end": 213.73, "score": 60.0, "replaceable": True, "kind": "mark",
           "quality": 54.2, "start_kind": "frase", "end_kind": "frase", "mark_t": 200.7, "label": "Reação"}


def _cand(start, end, source="ia", score=70.0, anchor=None):
    c = Candidate(start=start, end=end, kind="story", score=score, source=source, anchor=anchor)
    c.edge_kinds = ("frase", "frase")
    return c


def test_corte_sem_o_momento_marcado_nao_substitui_a_marca():
    c = _cand(202.43, 242.43)
    verdict = _against_existing(c, [dict(MARK_31)], PREFS, 600.0, live_kind="segment")
    assert 31 not in c.replaces
    assert verdict == "ok"
    assert c.start >= 213.73 - 0.01  # fica fora do corte da marca
    assert c.signals.get("aparado_por") == 31


def test_corte_com_o_momento_marcado_inteiro_substitui_e_leva_o_rotulo():
    c = _cand(190.0, 228.0, score=80.0)
    verdict = _against_existing(c, [dict(MARK_31)], PREFS, 600.0, live_kind="segment")
    assert verdict == "merged" and 31 in c.replaces
    assert c.label == "Reação"


def test_vizinho_colado_nao_junta_com_a_marca():
    c = _cand(214.5, 240.0, score=90.0)
    _against_existing(c, [dict(MARK_31)], PREFS, 600.0, live_kind="segment")
    assert 31 not in c.replaces


def test_marca_nova_nao_some_por_corte_que_nao_tem_o_momento():
    # o corte da parte (feito antes) tem o lance com nota maior, mas nao a tecla (200,7 s)
    seg = {"id": 40, "start": 202.43, "end": 242.43, "score": 80.0, "replaceable": True, "kind": "segment",
           "quality": 90.0, "start_kind": "frase", "end_kind": "frase"}
    m = _cand(193.22, 213.73, source="marca", score=40.0, anchor=200.7)
    m.edge_kinds = ("pausa", "pausa")
    verdict = _against_existing(m, [seg], PREFS, 600.0, live_kind="mark")
    assert verdict != "drop"
    assert m.start <= 195.7 + 0.05 and m.end >= 202.7 - 0.05
    assert any("marca do operador" in t for t in m.trail)


def test_marca_nova_sai_quando_outro_corte_ja_tem_o_momento_inteiro():
    seg = {"id": 41, "start": 185.0, "end": 225.0, "score": 80.0, "replaceable": False, "kind": "segment",
           "quality": 90.0, "start_kind": "frase", "end_kind": "frase"}
    m = _cand(193.22, 213.73, source="marca", score=40.0, anchor=200.7)
    assert _against_existing(m, [seg], PREFS, 600.0, live_kind="mark") == "drop"


def test_vizinho_aparado_grava_a_janela_de_antes():
    seg = {"id": 50, "start": 193.22, "end": 213.73, "score": 90.0, "replaceable": False, "kind": "mark",
           "quality": 90.0, "start_kind": "frase", "end_kind": "frase"}
    c = _cand(160.0, 198.1, score=50.0)
    assert _against_existing(c, [seg], PREFS, 600.0, live_kind="segment") == "ok"
    assert c.end <= 193.23
    assert c.signals["aparado_por"] == 50
    assert c.signals["janela_antes_do_aparo"] == [160.0, 198.1]


class _FakeDB:
    def __init__(self, clips):
        self.clips = {c.id: c for c in clips}

    def get(self, _model, cid):
        return self.clips.get(int(cid))

    def scalars(self, _query):
        return SimpleNamespace(all=lambda: [c for c in self.clips.values() if c.approval != "rejected"])


def test_substituir_corte_avisa_o_vizinho_aparado_por_ele():
    old = SimpleNamespace(id=31, project_id=1, approval="pending", reason="Marca.", signals={})
    nb = SimpleNamespace(id=32, project_id=1, approval="pending", reason="Conta a história.",
                         signals={"aparado_por": 31, "janela_antes_do_aparo": [160.0, 198.1]})
    other = SimpleNamespace(id=34, project_id=1, approval="pending", reason="Outro.", signals={})
    db = _FakeDB([old, nb, other])
    pipeline._supersede(db, [31], 33, whole=False)
    assert old.approval == "rejected"
    assert "a virada pode ter ficado de fora" in nb.reason and "confira" in nb.reason
    assert nb.signals["aviso_aparo"]
    assert other.reason == "Outro."


def test_clip_mark_le_a_tecla_e_o_rotulo():
    clip = SimpleNamespace(start=52.49, end=73.0, signals={"fonte": "marca", "marca_t": 60.0})
    marks = [{"n": 1, "t": 200.7, "label": "Reação"}]
    t, label = pipeline._clip_mark(clip, 140.73, 0.0, marks)
    assert abs(t - 200.73) < 0.01 and label == "Reação"
    # corte antigo sem o instante gravado: a marca da sessao mais perto
    clip2 = SimpleNamespace(start=52.49, end=73.0, signals={"fonte": "marca"})
    t2, _ = pipeline._clip_mark(clip2, 140.73, 0.0, marks)
    assert abs(t2 - 200.7) < 0.01
    assert pipeline._clip_mark(SimpleNamespace(start=0, end=10, signals={"fonte": "ia"}), 0, 0, marks) == (None, "")


def test_tecla_fora_do_corte_da_marca_protege_a_janela_inteira():
    # r3 do GTA 6, marca "Bug": o corte da marca (7,9-43,9 s) termina 16 s antes da tecla (60 s). Antes o trecho
    # protegido saia invertido (55..43,9) e qualquer candidato passava por "contem o momento marcado"
    from clipador.ai.selection import _mark_need

    assert _mark_need(60.0, 7.86, 43.85) == (7.86, 43.85)
    assert _mark_need(200.7, 193.22, 213.73) == (195.7, 202.7)
