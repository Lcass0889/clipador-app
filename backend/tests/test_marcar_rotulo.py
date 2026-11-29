"""Marcar e rotular de uma vez (playbook GTA 6, 5B item 6): os botões rápidos da tela de gravação e as teclas F9/F10
mandam a marca já com o rótulo ("Bug", "Polícia"...). O rótulo fica na marca e chega ao Claude como dica do lance."""

from __future__ import annotations

import numpy as np

from clipador.ai import selection
from clipador.ai.selection import SelectionPrefs, select_clips
from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals

RATE = 4
QUICK = ("Primeira vez", "Bug", "Polícia", "Reação", "Engraçado", "Desabafo", "Aparição")


def _new_live(client) -> dict:
    pid = client.post("/api/projects", json={"name": "GTA 6 do amigo"}).json()["id"]
    r = client.post("/api/lives", json={"project_id": pid, "title": "GTA 6 lançamento", "source_label": "Tela 1",
                                        "segment_seconds": 600, "rights_confirmed": True})
    assert r.status_code == 200, r.text
    return r.json()


def test_marca_rapida_guarda_o_rotulo_de_cada_botao(logged):
    sid = _new_live(logged)["id"]
    # longe uma da outra (não se juntam); a origem do botão é "panel", a do F9/F10 é "key"
    for i, label in enumerate(QUICK):
        r = logged.post(f"/api/lives/{sid}/marks", json={"t": 100 + 200 * i, "label": label,
                                                          "source": "key" if label in ("Bug", "Polícia") else "panel"})
        assert r.status_code == 200, r.text
        assert r.json()["mark"]["label"] == label
    got = {m["label"]: m for m in logged.get(f"/api/lives/{sid}").json()["marks"]}
    assert set(got) == set(QUICK)
    assert got["Bug"]["source"] == "key" and got["Reação"]["source"] == "panel"


def test_rotulo_rapido_nao_apaga_o_rotulo_de_uma_marca_juntada(logged):
    sid = _new_live(logged)["id"]
    first = logged.post(f"/api/lives/{sid}/marks", json={"t": 300, "label": "Polícia"}).json()
    again = logged.post(f"/api/lives/{sid}/marks", json={"t": 305, "label": "Bug"}).json()
    assert again["merged"] and again["mark"]["n"] == first["mark"]["n"]
    marks = logged.get(f"/api/lives/{sid}").json()["marks"]
    assert [m["label"] for m in marks] == ["Polícia"]  # o primeiro rótulo fica; nada some
    # marca sem rótulo continua igual ao F8 de sempre
    plain = logged.post(f"/api/lives/{sid}/marks", json={"t": 900}).json()
    assert plain["mark"]["label"] == ""


def _signals(total: float) -> Signals:
    n = int(total * RATE)
    rms = np.full(n, -40.0, np.float32)
    motion = np.full(n, 2.0, np.float32)
    rms[int(28 * RATE):int(31 * RATE)] = -6.0  # o lance logo antes da tecla
    motion[int(28 * RATE):int(31 * RATE)] = 13.0
    return Signals(rate=RATE, rms_db=rms, motion=motion, cols=np.zeros((n, 32), np.float32),
                   brightness=np.full(n, 90, np.float32), cuts=np.zeros(0, np.float32))


def _transcript(lines: list[tuple[float, str]], total: float) -> Transcript:
    segs = []
    for i, (start, text) in enumerate(lines):
        words, t = [], start
        for w in text.split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += 0.35
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


def test_rotulo_da_marca_chega_ao_claude_na_selecao_e_no_texto(monkeypatch):
    from clipador.ai.llm import LLMInfo

    total = 80.0
    tr = _transcript([(20.0, "Vou pegar esse carro aqui rapidinho."), (27.0, "Olha a polícia chegando do nada."),
                      (30.5, "Meu Deus, o carro saiu voando pelo prédio!"), (36.0, "Esse jogo tá bugado demais.")],
                     total)
    calls: dict[str, str] = {}

    def fake(system, user, schema, **kw):
        calls[kw.get("purpose")] = user
        # a IA não propõe nada: o corte sai da própria marca e o título/gancho é pedido à parte
        return {"clips": []} if kw.get("purpose") == "selecao_cortes" else {"items": []}

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    monkeypatch.setattr(selection.llm, "complete_json", fake)
    chosen, _info = select_clips(tr, _signals(total), SelectionPrefs(min_duration=8, max_duration=30, max_clips=2),
                                 marks=[32.0], mark_labels=["Bug"], live_kind="mark")
    assert chosen and any(c.label == "Bug" for c in chosen)
    # o pedido de seleção lista o momento marcado com o rótulo
    assert "“Bug”" in calls["selecao_cortes"] and "rótulo que ele deu" in calls["selecao_cortes"]
    # e o pedido de título/gancho também leva o rótulo como pista
    assert "rótulo de quem marcou na live: “Bug”" in calls.get("titulos_cortes", "")
