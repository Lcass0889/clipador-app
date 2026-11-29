"""Fala que o Whisper pula na transcrição do bloco inteiro volta numa segunda passada (bistecone, GTA 6, 20/11/2026).

No áudio real, a parte 5 ficou sem nada entre 15 s e 68 s e entre 200 s e 220 s, com o streamer falando ("não tem
gasolina aqui... GG", "e agora você não vai fugir... acabou"), e o corte daquele trecho saiu sem legenda nenhuma. O
mesmo trecho transcrito sozinho saía certo. Aqui um modelo falso faz o mesmo: pula a fala no bloco inteiro e acerta
quando recebe só o pedaço.
"""

from __future__ import annotations

import types

import numpy as np
import pytest

from clipador.ai import transcribe as T

SR = T.SAMPLE_RATE


def _seg(start, end, text, no_speech=0.0, logprob=-0.3):
    words = text.split()
    step = (end - start) / len(words)
    return types.SimpleNamespace(
        start=start, end=end, text=text, no_speech_prob=no_speech, avg_logprob=logprob,
        words=[types.SimpleNamespace(start=start + i * step, end=start + (i + 1) * step, word=" " + w, probability=0.9)
               for i, w in enumerate(words)])


class _Model:
    """Transcreve um pedaço curto (como no áudio real): devolve a fala que existe nele, em tempo relativo."""

    def __init__(self, speech):
        self.speech = speech  # [(inicio_s, fim_s, texto)] no tempo do bloco
        self.calls = []

    def transcribe(self, audio, **kw):
        # o pedaço chega com um marcador do seu inicio no primeiro valor de amostra (ver _audio)
        start = float(audio[0])
        dur = len(audio) / SR
        self.calls.append((round(start, 2), round(dur, 2)))
        # como no Whisper real, a fala que passa um pouco da borda da janela também volta
        out = [_seg(a - start, b - start, t) for a, b, t in self.speech if b > start and a < start + dur]
        return iter(out), types.SimpleNamespace(language="pt")


def _audio(seconds):
    a = np.zeros(int(seconds * SR), dtype=np.float32)
    # cada amostra guarda o seu tempo, para o modelo falso saber de onde veio o pedaço
    a[:] = np.arange(len(a), dtype=np.float32) / SR
    return a


@pytest.fixture
def vad(monkeypatch):
    def use(stamps):
        import faster_whisper.vad as V

        monkeypatch.setattr(V, "get_speech_timestamps",
                            lambda audio, opts=None: [{"start": int(a * SR), "end": int(b * SR)} for a, b in stamps])
    return use


def test_regiao_de_fala_sem_trecho_e_achada_e_juntada():
    # o VAD da parte 5 do bistecone (0 a 60 s); só "Caralho... fugiu, mano" e "Beleza" tinham trecho transcrito
    stamps = [(0.9, 12.0), (14.5, 16.3), (18.9, 21.1), (23.7, 25.5), (26.3, 28.0), (29.5, 31.4), (32.9, 34.6),
              (36.1, 38.8), (39.6, 41.2), (42.1, 43.3), (58.9, 60.2)]
    covered = [(0.9, 11.4), (59.0, 60.2)]
    assert T.speech_gaps(stamps, covered) == [(14.5, 43.3)]


def test_borda_e_fala_curta_nao_contam_como_buraco():
    # a borda do VAD passa um pouco do trecho transcrito; fala solta de 0,5 s também não vale nova passada
    assert T.speech_gaps([(10.0, 11.0)], [(10.2, 10.9)]) == []
    assert T.speech_gaps([(30.0, 30.5)], []) == []
    assert T.speech_gaps([(10.0, 12.0)], []) == [(10.0, 12.0)]


def test_fala_pulada_volta_com_o_tempo_certo_e_na_ordem(vad):
    vad([(1.0, 3.0), (26.0, 27.5), (29.5, 31.0), (60.0, 61.0)])
    model = _Model([(26.2, 27.4, "Não tem gasolina aqui."), (29.6, 30.9, "Deixou o cara escapar.")])
    segments = [{"id": 0, "start": 101.0, "end": 103.0, "text": "Caralho, velho.", "words": []},
                {"id": 1, "start": 160.0, "end": 161.0, "text": "Beleza.", "words": []}]
    n = T.fill_speech_gaps(model, _audio(70), segments, 100.0, language="pt")
    assert n == 2
    assert [s["text"] for s in segments] == ["Caralho, velho.", "Não tem gasolina aqui.", "Deixou o cara escapar.",
                                             "Beleza."]
    novo = segments[1]
    assert novo["start"] == pytest.approx(126.2, abs=0.01)
    assert novo["words"][0]["text"] == "Não" and novo["words"][0]["t0"] == pytest.approx(126.2, abs=0.01)
    # só a região perdida foi transcrita de novo (com meio segundo de folga), não o bloco todo
    assert model.calls == [(25.5, 6.0)]


def test_sem_buraco_nao_transcreve_de_novo(vad):
    vad([(1.0, 3.0), (10.0, 12.0)])
    model = _Model([])
    segments = [{"id": 0, "start": 1.0, "end": 3.0, "text": "a", "words": []},
                {"id": 1, "start": 10.0, "end": 12.0, "text": "b", "words": []}]
    assert T.fill_speech_gaps(model, _audio(20), segments, 0.0, language="pt") == 0
    assert model.calls == []


def test_regiao_longa_e_transcrita_em_janelas_curtas(vad):
    vad([(5.0 + 3 * i, 6.5 + 3 * i) for i in range(20)])  # 60 s de fala sem nenhum trecho
    model = _Model([(5.0 + 3 * i, 6.5 + 3 * i, f"fala {i}") for i in range(20)])
    segments: list[dict] = []
    T.fill_speech_gaps(model, _audio(80), segments, 0.0, language="pt")
    assert all(dur <= T.GAP_WINDOW_S + 0.01 for _, dur in model.calls)
    # a fala que caiu na emenda de duas janelas pode se perder; a maior parte volta
    assert len(segments) >= 17


def test_alucinacao_sobre_ruido_nao_entra(vad):
    vad([(10.0, 14.0)])

    class _Ruido(_Model):
        def transcribe(self, audio, **kw):
            start = float(audio[0])
            return iter([_seg(10.5 - start, 13.0 - start, "Legendas pela comunidade", no_speech=0.9, logprob=-1.4)]), None

    segments: list[dict] = []
    assert T.fill_speech_gaps(_Ruido([]), _audio(20), segments, 0.0, language="pt") == 0
    assert segments == []


def test_fala_ja_transcrita_no_meio_separa_as_regioes():
    # bistecone 200-228 s: "Caceta! Me ajuda, mulher!" (220-227) já estava transcrito; juntar tudo numa janela fazia
    # o Whisper devolver "Caceta!" de novo e a legenda saía "Caceta! Caceta!"
    stamps = [(201.0, 203.4), (204.7, 207.3), (211.8, 213.3), (214.6, 215.8), (217.0, 219.3), (220.5, 221.3),
              (221.8, 223.0), (224.0, 228.1)]
    covered = [(220.6, 221.2), (221.7, 222.8), (224.7, 226.4), (226.5, 227.3)]
    assert T.speech_gaps(stamps, covered) == [(201.0, 219.3)]


def test_palavra_repetida_de_um_trecho_ja_existente_nao_entra_de_novo(vad):
    vad([(10.0, 14.0)])
    model = _Model([(10.0, 13.0, "Agora ele não foge Caceta!")])
    # "Caceta!" (última palavra, 12,25-13,0) já está transcrita
    segments = [{"id": 0, "start": 12.3, "end": 13.0, "text": "Caceta!", "words": []}]
    assert T.fill_speech_gaps(model, _audio(20), segments, 0.0, language="pt") == 1
    assert [s["text"] for s in segments] == ["Agora ele não foge", "Caceta!"]


def test_mesmo_texto_curto_em_serie_fica_no_maximo_duas_vezes():
    segs = [{"start": float(t), "end": t + 0.8, "text": "What the hell?"} for t in range(10, 24, 2)]
    segs.insert(3, {"start": 15.0, "end": 16.0, "text": "Acabou, mano, que jogo bom demais"})
    assert T.drop_repeats(segs) == 5
    assert [s["text"] for s in segs].count("What the hell?") == 2
    # repetir depois de um tempo é fala de verdade ("Beleza." agora e "Beleza." 20 s depois)
    segs = [{"start": 0.0, "end": 1.0, "text": "Beleza."}, {"start": 3.0, "end": 4.0, "text": "Beleza."},
            {"start": 30.0, "end": 31.0, "text": "Beleza."}]
    assert T.drop_repeats(segs) == 0


class _Fixo(_Model):
    def __init__(self, segs):
        super().__init__([])
        self.segs = segs

    def transcribe(self, audio, **kw):
        start = float(audio[0])
        return iter([_seg(a - start, b - start, t, logprob=lp) for a, b, t, lp in self.segs]), None


def test_frase_fantasma_e_confianca_baixa_nao_entram(vad):
    vad([(10.0, 16.0)])
    segs = [(10.2, 11.0, "Sous-titrage ST' 501", -0.9), (12.0, 13.0, "Não vai rolar, fia", -0.5)]
    model = _Fixo(segs)
    real = T.fill_speech_gaps

    segments: list[dict] = []
    assert real(model, _audio(20), segments, 0.0, language="pt") == 1  # a frase-fantasma sai
    assert segments[0]["text"] == "Não vai rolar, fia"

    # palavras com confiança média abaixo de GAP_MIN_WORD_P (medido: inventado 0,28 a 0,46) não entram
    class _Fraco(_Fixo):
        def transcribe(self, audio, **kw):
            segs, info = super().transcribe(audio, **kw)
            segs = list(segs)
            for s in segs:
                for w in s.words:
                    w.probability = 0.3
            return iter(segs), info

    segments = []
    assert real(_Fraco(segs[1:]), _audio(20), segments, 0.0, language="pt") == 0
