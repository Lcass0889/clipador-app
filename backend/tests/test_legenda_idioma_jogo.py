"""Fala do jogo em outro idioma não vira legenda do streamer (live de GTA 6 do alanzoka, 20/11/2026).

Dois defeitos vistos nos cortes reais:
1. A parte da live começava numa cutscene em inglês, o Whisper (que só olha os primeiros 30 s) decidia "inglês" e a
   fala do alanzoka saía traduzida para o inglês na parte inteira.
2. Com o idioma certo, a fala das cutscenes (inglês) entrava na legenda como se fosse o streamer ("FUCK IS THIS").
O idioma de cada trecho é medido no áudio; aqui um modelo falso devolve o idioma pelo "som" (valor das amostras).
"""

from __future__ import annotations

import json
import types

import numpy as np
import pytest

SR = 16000
EN, PT, CURTO_EN = 0.1, 0.2, 0.3  # "som" de cada tipo de fala no áudio falso

PROBS = {
    EN: [("en", 0.97), ("es", 0.01), ("pt", 0.0)],
    PT: [("pt", 1.0), ("en", 0.0)],
    # trecho curto do streamer que o detector erra ("Opa, velho", 0,7 s, saiu en 0,94 no áudio real)
    CURTO_EN: [("en", 0.94), ("pt", 0.01)],
}


class _Model:
    feature_extractor = types.SimpleNamespace(n_samples=30 * SR)

    def __init__(self):
        self.calls = 0

    def detect_language(self, audio=None, **kwargs):
        self.calls += 1
        probs = PROBS[round(float(np.mean(audio)), 1)]
        return probs[0][0], probs[0][1], probs


def _audio(parts: list[tuple[float, float]]) -> np.ndarray:
    return np.concatenate([np.full(int(sec * SR), val, dtype=np.float32) for val, sec in parts])


def _seg(start: float, end: float, text: str) -> dict:
    return {"id": 0, "start": start, "end": end, "text": text,
            "words": [{"t0": start, "t1": end, "text": text, "p": 0.9}]}


def test_fala_do_jogo_em_ingles_sai_marcada_e_a_do_streamer_fica():
    from clipador.ai.transcribe import mark_foreign_segments

    # 0-2 s streamer | 2-5 s jogo | 5.2-5.6 "Sorry." do jogo (curto) | 6-8 s jogo | 8.3-10.5 streamer
    # | 12.5-13.2 "Opa, velho" (curto, longe da cena, o detector erra) | 13.5-16 streamer
    audio = _audio([(PT, 2), (EN, 3), (0.0, 0.2), (EN, 0.4), (0.0, 0.4), (EN, 2), (0.0, 0.3), (PT, 2.2),
                    (0.0, 2.0), (CURTO_EN, 0.7), (0.0, 0.3), (PT, 2.5)])
    segs = [_seg(0, 2, "Cara, olha isso"), _seg(2, 5, "Fuck is this"), _seg(5.2, 5.6, "Sorry."),
            _seg(6, 8, "Okay how does it look"), _seg(8.3, 10.5, "Nossa, mano"), _seg(12.5, 13.2, "Opa, velho"),
            _seg(13.5, 16, "Vamos vender, chat")]
    assert mark_foreign_segments(_Model(), audio, segs, 0.0, "pt") == 3
    assert [s.get("lang", "") for s in segs] == ["", "en", "en", "en", "", "", ""]


def test_cena_do_jogo_leva_os_curtos_em_sequencia_e_para_na_fala_do_streamer():
    """Parte 2 do alanzoka: "She shorty?", "Wow.", "Hey, bruh." seguidos, colados na fala do NPC."""
    from clipador.ai.transcribe import mark_foreign_segments

    audio = _audio([(EN, 3), (0.0, 0.2), (CURTO_EN, 0.5), (0.0, 0.2), (CURTO_EN, 0.5), (0.0, 0.2),
                    (CURTO_EN, 0.5), (0.0, 0.4), (PT, 0.8), (0.0, 0.2), (CURTO_EN, 0.5)])
    segs = [_seg(0, 3, "We ain't got no fish and chips"), _seg(3.2, 3.7, "She shorty?"), _seg(3.9, 4.4, "Wow."),
            _seg(4.6, 5.1, "Hey, bruh."), _seg(5.5, 6.3, "Kkkk, mano"), _seg(6.5, 7.0, "Nice")]
    mark_foreign_segments(_Model(), audio, segs, 0.0, "pt")
    # "Nice" depois da fala do streamer não é da cena: a propagação para em "Kkkk, mano"
    assert [s.get("lang", "") for s in segs] == ["en", "en", "en", "en", "", ""]


def test_sem_idioma_principal_nada_e_marcado():
    from clipador.ai.transcribe import mark_foreign_segments

    segs = [_seg(0, 3, "Fuck is this")]
    assert mark_foreign_segments(_Model(), _audio([(EN, 3)]), segs, 0.0, "") == 0
    assert "lang" not in segs[0]


def test_bloco_vale_o_tempo_todo_mesmo_com_o_audio_em_outra_posicao():
    """O deslocamento do bloco (blocos de 20 min) é descontado ao recortar o áudio do trecho."""
    from clipador.ai.transcribe import mark_foreign_segments

    segs = [_seg(1200.0, 1202.0, "Cara"), _seg(1202.0, 1205.0, "Fuck is this")]
    mark_foreign_segments(_Model(), _audio([(PT, 2), (EN, 3)]), segs, 1200.0, "pt")
    assert [s.get("lang", "") for s in segs] == ["", "en"]


@pytest.fixture()
def _vad_tudo_fala(monkeypatch):
    import faster_whisper.vad as vad

    monkeypatch.setattr(vad, "get_speech_timestamps", lambda audio, opts=None: [{"start": 0, "end": len(audio)}])


@pytest.mark.usefixtures("_vad_tudo_fala")
def test_live_que_comeca_na_cutscene_em_ingles_fica_em_portugues():
    from clipador.ai.transcribe import detect_block_language

    audio = _audio([(EN, 60), (PT, 90)])  # 1 min de cutscene, depois o streamer
    assert detect_block_language(_Model(), audio, "pt")[0] == "pt"
    assert detect_block_language(_Model(), audio)[0] == "pt"  # maioria da fala, mesmo sem o idioma do projeto


@pytest.mark.usefixtures("_vad_tudo_fala")
def test_idioma_do_projeto_vence_quando_e_boa_parte_da_fala():
    from clipador.ai.transcribe import detect_block_language

    audio = _audio([(EN, 180), (PT, 90)])  # mais cutscene que fala do streamer
    assert detect_block_language(_Model(), audio)[0] == "en"
    assert detect_block_language(_Model(), audio, "pt")[0] == "pt"


@pytest.mark.usefixtures("_vad_tudo_fala")
def test_video_todo_em_ingles_continua_ingles_num_projeto_em_portugues():
    from clipador.ai.transcribe import detect_block_language

    model = _Model()
    lang, p = detect_block_language(model, _audio([(EN, 300)]), "pt")
    assert (lang, round(p, 2)) == ("en", 0.97)
    assert model.calls == 8  # vota em várias janelas, não só nos primeiros 30 s


def test_bloco_sem_fala_nao_decide_idioma(monkeypatch):
    import faster_whisper.vad as vad

    from clipador.ai.transcribe import detect_block_language

    monkeypatch.setattr(vad, "get_speech_timestamps", lambda audio, opts=None: [])
    assert detect_block_language(_Model(), _audio([(0.0, 60)]), "pt") == ("", 0.0)


def test_legenda_selecao_e_textos_nao_veem_a_fala_do_jogo(tmp_path):
    from clipador.pipeline import load_transcript

    data = {"language": "pt", "language_probability": 0.9, "duration": 12.0, "model": "", "device": "",
            "segments": [_seg(0, 2, "Cara, olha isso"), {**_seg(2, 5, "Fuck is this"), "lang": "en"},
                         _seg(9.5, 12, "Vamos vender, chat")]}
    path = tmp_path / "transcript.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    tr = load_transcript(path, {})
    assert "Fuck" not in tr.text_between(0, 12)
    assert [w["text"].rstrip(".") for w in tr.words(0, 12)] == ["Cara, olha isso", "Vamos vender, chat"]
    assert len(json.loads(path.read_text(encoding="utf-8"))["segments"]) == 3  # a marca fica no arquivo


def test_transcricao_salva_nao_leva_os_trechos_do_jogo_guardados_na_memoria(tmp_path):
    from clipador.ai.transcribe import Transcript

    tr = Transcript(language="pt", segments=[_seg(0, 2, "Cara"), {**_seg(2, 6, "Fuck is this"), "lang": "en"}])
    tr.drop_foreign()
    assert tr.foreign_seconds(0, 10) == 4.0 and tr.foreign_seconds(3, 4) == 1.0
    tr.save(tmp_path / "t.json")
    assert Transcript.load(tmp_path / "t.json").foreign_seconds(0, 10) == 0.0  # carrega sem erro de campo


def test_selecao_nao_escolhe_cutscene_sem_reacao_do_streamer():
    """Alanzoka, GTA 6: sem o diálogo em inglês na legenda, a seleção pegava a cutscene (som alto, imagem mexendo)
    com a legenda vazia ("Momento engraçado", "A cara do jason k")."""
    import numpy as np

    from clipador.ai.selection import SelectionPrefs, select_clips
    from clipador.ai.transcribe import Transcript
    from clipador.media.analysis import Signals

    total, rate = 300.0, 4
    n = int(total * rate)
    sig = Signals(rate=rate, rms_db=np.full(n, -30.0, np.float32), motion=np.full(n, 5.0, np.float32),
                  cols=np.zeros((n, 32), np.float32), brightness=np.full(n, 90, np.float32),
                  cuts=np.zeros(0, np.float32))
    for a, b in ((110.0, 114.0), (220.0, 223.0)):  # dois lances fortes: um na cutscene, outro com o streamer
        sig.rms_db[int(a * rate):int(b * rate)] = -6.0
        sig.motion[int(a * rate):int(b * rate)] = 14.0
    segs = []
    for t in np.arange(1.0, total - 5, 4.0):
        words, w0 = [], float(t)
        game = 95.0 <= t <= 140.0
        text = "What the fuck is this man" if game else "a gente tá jogando aqui mano"
        for w in text.split():
            words.append({"t0": round(w0, 2), "t1": round(w0 + 0.3, 2), "text": w, "p": 1.0})
            w0 += 0.45
        seg = {"id": len(segs), "start": words[0]["t0"], "end": words[-1]["t1"], "text": text, "words": words}
        if game:
            seg["lang"] = "en"
        segs.append(seg)
    tr = Transcript(language="pt", duration=total, segments=segs)
    tr.drop_foreign()
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=40, max_clips=4))
    assert info["descartados_por_cutscene"] >= 1
    assert chosen and all(tr.foreign_seconds(c.start, c.end) < 0.4 * c.duration for c in chosen)
    assert any(c.start <= 221.0 <= c.end for c in chosen)
