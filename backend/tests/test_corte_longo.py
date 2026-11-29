"""Corte longo horizontal (16:9): tempo morto, plano, sessoes sugeridas, render 1920x1080 com centenas de trechos
(imagem e som juntos do comeco ao fim), miniatura do YouTube e API."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals
from tests.conftest import run_queue

RATE = 4


def _signals(duration: float, *, quiet=(), still=(), afk=(), action=()) -> Signals:
    """Live sintetica: fala/jogo a -20 dB com movimento ~6; `quiet` = audio a -70 dB, `still` = imagem parada,
    `afk` = tela parada com musica (audio alto), `action` = muito movimento."""
    n = int(duration * RATE)
    rng = np.random.default_rng(7)
    rms = (-20 + rng.normal(0, 0.5, n)).astype(np.float32)
    motion = (6 + rng.normal(0, 0.4, n)).astype(np.float32)
    for a, b in quiet:
        rms[int(a * RATE):int(b * RATE)] = -70.0
    for a, b in still:
        motion[int(a * RATE):int(b * RATE)] = 0.3
    for a, b in afk:
        motion[int(a * RATE):int(b * RATE)] = 0.2
    for a, b in action:
        motion[int(a * RATE):int(b * RATE)] = 12.0
    return Signals(rate=RATE, rms_db=rms, motion=motion, cols=np.zeros((n, 32), np.float32),
                   brightness=np.full(n, 90, np.float32), cuts=np.zeros(0, np.float32))


def _transcript(duration: float, speech) -> Transcript:
    """Uma palavra a cada 0,5 s nos trechos de fala."""
    segs = []
    vocab = ["a", "gente", "tá", "jogando", "agora", "olha", "isso", "que", "loucura", "mano"]
    for i, (a, b) in enumerate(speech):
        words = [{"t0": round(t, 2), "t1": round(t + 0.4, 2), "text": vocab[k % len(vocab)], "p": 1}
                 for k, t in enumerate(np.arange(a, b - 0.4, 0.5))]
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"],
                     "text": " ".join(w["text"] for w in words), "words": words})
    return Transcript(language="pt", duration=duration, segments=segs)


# fala; parado e em silencio (60-100); pausa curta (140-145); jogo sem fala (170-210, com silencio em 190-210 mas
# muita acao); AFK com musica (210-260); fala ate o fim
LIVE = 300.0
SPEECH = [(0, 60), (100, 140), (145, 170), (260, 300)]


def _live():
    sig = _signals(LIVE, quiet=[(60, 100), (140, 145), (190, 210)], still=[(60, 100), (140, 145)],
                   afk=[(210, 260)], action=[(170, 210)])
    return sig, _transcript(LIVE, SPEECH)


# ----------------------------------------------------------------------------- tempo morto e plano
def test_dead_time_is_silence_with_a_still_picture_or_afk_and_never_touches_speech():
    from clipador.longform import dead_spans

    sig, tr = _live()
    spans = dead_spans(sig, tr, 0.0, LIVE, 6.0)
    assert len(spans) == 2, spans
    (a1, b1), (a2, b2) = spans
    assert 60.5 <= a1 <= 61.6 and 98.4 <= b1 <= 99.5  # 0,5 s de respiro depois/antes da fala
    assert 210.0 <= a2 <= 211.6 and 258.4 <= b2 <= 259.5  # AFK com musica: sai mesmo com audio alto
    # jogo sem fala (com ou sem som) nunca e tempo morto; a pausa de 5 s fica com o minimo de 6 s
    assert not any(a < 200 and b > 175 for a, b in spans)
    assert not any(a < 145 and b > 140 for a, b in spans)
    assert any(140 <= a and b <= 145 for a, b in dead_spans(sig, tr, 0.0, LIVE, 3.0))
    for w in tr.words():
        assert all(w["t1"] + 0.5 <= a or w["t0"] - 0.5 >= b for a, b in spans), w
    # dentro de um trecho: tempos continuam sendo do video, recortados ao trecho
    inner = dead_spans(sig, tr, 80.0, 250.0, 6.0)
    assert inner[0][0] == pytest.approx(80.5) and inner[-1][1] <= 249.5
    assert dead_spans(None, tr, 0.0, LIVE) == []


def test_long_plan_follows_the_contract_and_keeps_only_live_parts():
    from clipador.longform import build_long_plan

    sig, tr = _live()
    cam = {"x": 0.7, "y": 0.6, "w": 0.25, "h": 0.3, "project": True}
    plan = build_long_plan(start=50.0, end=280.0, sig=sig, tr=tr, remove_dead=True, min_dead_s=6.0,
                           thumb_text="  caralho que virada absurda do time inteiro hoje ", facecam=cam)
    assert plan["format"] == "horizontal" and plan["layout"] == "horizontal" and plan["edit_style"] == "cortes"
    assert plan["captions"] == {"enabled": False, "style": "none"} and plan["hook"] is None
    assert plan["audio"] == {"normalize": True, "tame_peaks": True, "bleep": {"mode": "off", "until": 0}}
    assert plan["brand"] == {"logo": True, "cta": False} and plan["fade_in"] == 0.5 and plan["fps"] == 30
    assert plan["facecam"] == {"x": 0.7, "y": 0.6, "w": 0.25, "h": 0.3}
    # ate 6 palavras, caixa alta, palavrao mascarado (miniatura com palavrao perde anuncios)
    assert plan["thumb_text"] == "C*****O QUE VIRADA ABSURDA DO TIME"
    sil = plan["silence"]
    assert sil["enabled"] and len(sil["keep"]) == 3
    (k0, k1), (k2, k3), (k4, k5) = sil["keep"]
    assert k0 == 0 and 10.5 <= k1 <= 11.6 and 48.4 <= k2 <= 49.5 and k5 == pytest.approx(230.0)
    assert 160 <= k3 <= 161.6 and 208.4 <= k4 <= 209.5
    assert 70 <= sil["removed_s"] <= 90 and sil["cuts"] == 2
    # palavras relativas ao corte, todas dentro do que fica (o .srt opcional continua certo)
    assert plan["words"] and plan["words"][0]["t0"] >= 0 and plan["words"][-1]["t1"] <= 230
    assert all(any(a <= w["t0"] and w["t1"] <= b for a, b in sil["keep"]) for w in plan["words"])
    assert any(a <= plan["cover_t"] <= b for a, b in sil["keep"])

    raw = build_long_plan(start=0.0, end=60.0, sig=sig, tr=tr, remove_dead=False)
    assert raw["silence"]["enabled"] is False and raw["silence"]["keep"] == [] and raw["facecam"] is None
    # sem texto pedido: o que foi dito perto do momento da capa
    assert 3 <= len(raw["thumb_text"].split()) <= 6 and raw["thumb_text"] == raw["thumb_text"].upper()
    bare = build_long_plan(start=0.0, end=120.0)  # sem analise: corte inteiro, sem palavras
    assert bare["words"] == [] and bare["silence"]["enabled"] is False and bare["thumb_text"] == ""


def test_sessions_split_at_long_stops_and_short_ones_are_merged():
    from clipador.longform import suggest_sessions

    duration = 2400.0
    # 0-600 fala | 600-700 AFK | 700-820 fala (2 min) | 820-900 silencio com imagem | 900-2400 fala
    # | 1150-1200: so 50 s parado (nao separa sessao)
    sig = _signals(duration, afk=[(600, 700)], quiet=[(820, 900), (1150, 1200)], still=[(1150, 1200)])
    tr = _transcript(duration, [(0, 600), (700, 820), (900, 1150), (1200, 2400)])
    sessions = suggest_sessions(sig, tr, duration)
    assert len(sessions) == 2, sessions
    s1, s2 = sessions
    assert s1["start"] == 0 and 820 <= s1["end"] <= 822  # a sessao de 2 min foi junto com a vizinha menor
    assert 898 <= s2["start"] <= 900 and s2["end"] == duration
    assert all(s["end"] - s["start"] >= 300 for s in sessions)
    assert s1["label"].startswith("Sessão 1: 0:00 a 13:4") and "(14 min)" in s1["label"]
    assert s2["label"].startswith("Sessão 2:") and s1["preview"].startswith("a gente")
    parts = suggest_sessions(sig, tr, duration, max_session_s=600)  # acima do limite: partes iguais
    assert all(p["end"] - p["start"] <= 600.01 for p in parts) and parts[-1]["end"] == duration
    assert suggest_sessions(sig, tr, 50.0) == []


def test_keep_segments_become_frame_exact_chained_selects():
    from clipador.media.render import SELECT_TERMS, grid_keep, keep_select_exprs

    assert grid_keep([(0.0, 1.0), (0.98, 2.0), (5.01, 5.012), (9.5, 12.0)], 10.0, 30) == [(0, 60), (285, 300)]
    rng = np.random.default_rng(3)
    keep, t = [], 0.4
    for _ in range(250):
        length = float(rng.uniform(0.05, 0.5))
        keep.append((t, t + length))
        t += length + float(rng.uniform(0.05, 0.3))
    frames = grid_keep(keep, t + 1, 30)
    exprs = keep_select_exprs(frames, 30)
    assert len(exprs) == -(-(len(frames) + 1) // SELECT_TERMS) and all(len(e) < 3000 for e in exprs)

    def lt(a, b):
        return float(a < b)

    def gt(a, b):
        return float(a > b)

    code = [compile(e.replace("not(", "not_("), "<expr>", "eval") for e in exprs]
    env = {"lt": lt, "gt": gt, "not_": lambda x: float(x == 0)}
    kept = [k for k in range(int((t + 1) * 30)) if all(eval(c, {**env, "t": k / 30}) for c in code)]  # noqa: S307
    assert kept == [k for i, j in frames for k in range(i, j)]


def test_thousands_of_cuts_run_in_ffmpeg_frame_exact_for_picture_and_sound(tmp_path):
    """Corte de horas com milhares de trechos: os select encadeados passam no FFmpeg de verdade e deixam
    exatamente os quadros (e as amostras de som) dos trechos mantidos, na ordem."""
    from clipador.media.ffmpeg import run_ffmpeg
    from clipador.media.render import SELECT_TERMS, grid_keep, keep_chains

    fps = 30
    rng = np.random.default_rng(5)
    keep, t = [], 0.2
    while len(keep) < 1500:
        length = float(rng.uniform(0.04, 0.4))
        keep.append((t, t + length))
        t += length + float(rng.uniform(0.04, 0.3))
    dur = round(t + 1.0, 3)
    frames = grid_keep(keep, dur, fps)
    assert len(frames) > 1000
    vchain, achain = keep_chains(frames, fps, True)
    assert vchain.count("select=") > 1000 // SELECT_TERMS and len(vchain) > 40_000  # uma expressao so seria gigante
    # o brilho de cada quadro e o numero dele (mod 256): da para saber exatamente quais quadros sairam
    graph = (f"color=c=black:s=16x16:r={fps}:d={dur},format=yuv420p,geq=lum='mod(N,256)':cb=128:cr=128,"
             f"{vchain}[v];sine=f=440:sample_rate=48000:d={dur},{','.join(achain)}[a]")
    (tmp_path / "g.txt").write_text(graph, encoding="utf-8")
    run_ffmpeg(["-/filter_complex", "g.txt", "-map", "[v]", "-f", "rawvideo", "-pix_fmt", "yuv420p", "v.raw",
                "-map", "[a]", "-f", "s16le", "-ac", "1", "a.raw"], cwd=tmp_path)
    y = np.frombuffer((tmp_path / "v.raw").read_bytes(), np.uint8).reshape(-1, 384)[:, :256]
    expected = [k for i, j in frames for k in range(i, j)]
    assert len(y) == len(expected)
    assert (np.median(y, axis=1).astype(int) == np.array(expected) % 256).all()
    assert (tmp_path / "a.raw").stat().st_size == len(expected) * 1600 * 2  # 1600 amostras por quadro, sem deriva


def test_missing_audio_samples_never_count_as_silence():
    from clipador.longform import dead_spans

    sig, tr = _live()
    short = Signals(rate=sig.rate, rms_db=sig.rms_db[: 50 * RATE], motion=sig.motion, cols=sig.cols,
                    brightness=sig.brightness, cuts=sig.cuts)
    # a pausa curta de 140-145 s so sai porque o som e baixo; sem audio medido depois de 50 s, ela fica
    assert any(140 <= a and b <= 145 for a, b in dead_spans(sig, tr, 0.0, LIVE, 3.0))
    spans = dead_spans(short, tr, 0.0, LIVE, 3.0)
    assert not any(a < 145 and b > 140 for a, b in spans)
    # os AFK (imagem parada sem fala por 30 s ou mais) nao dependem do som e continuam saindo
    assert any(a < 70 and b > 90 for a, b in spans) and any(a < 220 and b > 250 for a, b in spans)


def test_speech_without_word_timestamps_is_never_dead_time():
    from clipador.longform import dead_spans

    sig = _signals(200.0, quiet=[(0, 200)], still=[(0, 200)])  # tudo parado e baixo: so a fala protege
    tr = Transcript(language="pt", duration=200.0, segments=[
        {"id": 0, "start": 20.0, "end": 120.0, "text": "falando sem o tempo das palavras", "words": []}])
    spans = dead_spans(sig, tr, 0.0, 200.0, 6.0)
    assert spans and not any(a < 120.3 and b > 19.7 for a, b in spans), spans
    assert any(b <= 19.7 for a, b in spans) and any(a >= 120.3 for a, b in spans)


# ----------------------------------------------------------------------------- render
def _toggling_source(path: Path, duration: float, size: str = "320x180") -> Path:
    """Imagem branca e tom de 440 Hz ligados juntos (0,2 s sim, 0,2 s nao): mostra se som e imagem andam juntos."""
    graph = (f"color=c=black:s={size}:r=30:d={duration},drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:"
             "enable='lt(mod(t+0.0001,0.4),0.2)',format=yuv420p[v];"
             f"aevalsrc='0.8*sin(2*PI*440*t)*lt(mod(t+0.0001,0.4),0.2)':s=48000:d={duration}[a]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", graph, "-map", "[v]",
                    "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-t", str(duration),
                    str(path)], check=True)
    return path


def _edges(path: Path) -> tuple[np.ndarray, np.ndarray, int]:
    """Instantes (ms) em que a imagem e o som ligam/desligam, e o numero de quadros."""
    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-vf",
                          "scale=16:9,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    lit = np.frombuffer(raw, np.uint8).reshape(-1, 144).mean(axis=1) > 128
    pcm = np.frombuffer(subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-ac", "1",
                                        "-ar", "48000", "-f", "s16le", "-"], capture_output=True, check=True).stdout,
                        np.int16)
    loud = np.abs(pcm[:len(pcm) // 48 * 48].astype(np.int32)).reshape(-1, 48).max(axis=1) > 3000
    v_edges = (np.flatnonzero(np.diff(lit.astype(int))) + 1) / 30 * 1000
    a_edges = np.flatnonzero(np.diff(loud.astype(int))) + 1
    return v_edges, a_edges, len(lit)


def test_render_with_hundreds_of_cuts_keeps_picture_and_sound_together(tmp_path):
    from clipador.media.ffmpeg import probe
    from clipador.media.render import render_clip

    src = _toggling_source(tmp_path / "toggle.mp4", 32.0)
    rng = np.random.default_rng(11)
    keep, t = [], 0.3
    while t < 31.5:
        length = float(rng.choice([0.067, 0.1]))
        keep.append([round(t, 3), round(t + length, 3)])
        t += length + float(rng.choice([0.033, 0.067, 0.1]))
    assert len(keep) >= 200
    plan = {"format": "horizontal", "silence": {"enabled": True, "keep": keep}, "words": [], "fade_in": 0.0,
            "audio": {"normalize": False, "tame_peaks": False}, "brand": {"logo": True}, "cover_t": 5.0,
            "thumb_text": "som e imagem juntos"}
    result = render_clip(src, 0.0, 32.0, plan, tmp_path / "out", quality="preview", basename="longo")
    info = probe(result.output)
    expected = sum(round(b * 30) - round(a * 30) for a, b in keep)
    assert (info.width, info.height) == (1920, 1080) and info.has_audio
    v_edges, a_edges, frames = _edges(result.output)
    assert frames == expected and abs(result.duration - expected / 30) < 0.05
    diffs = np.array([a_edges[np.argmin(np.abs(a_edges - e))] - e for e in v_edges])
    assert len(diffs) > 100
    # nenhuma deriva: no fim, depois de 200+ emendas, o som continua no mesmo quadro da imagem
    assert np.median(np.abs(diffs[:20])) < 15 and np.median(np.abs(diffs[-20:])) < 15, (diffs[:5], diffs[-5:])
    from PIL import Image

    with Image.open(result.cover) as cover:
        assert cover.format == "JPEG" and cover.size == (1280, 720)
    assert result.srt.exists() and not (tmp_path / "out" / "longo.ass").exists()  # nada queimado na tela


def test_other_aspects_get_a_blurred_fill_fade_in_and_only_requested_texts(tmp_path):
    from clipador.media.ffmpeg import probe
    from clipador.media.render import LANDSCAPE_PLAY_W, render_clip

    src = tmp_path / "quatro_tercos.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=0xD09050:s=480x360:r=30:d=4", "-f", "lavfi", "-i", "sine=f=330:d=4", "-c:v", "libx264",
                    "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src)], check=True)
    words = [{"t0": 1.0, "t1": 1.4, "text": "olha"}, {"t0": 1.4, "t1": 1.9, "text": "isso"}]
    plan = {"format": "horizontal", "words": words, "fade_in": 0.5, "cover_t": 2.0,
            "captions": {"enabled": True, "style": "frase"},
            "nametag": {"enabled": True, "text": "twitch.tv/teste", "position": "top_right"}}
    result = render_clip(src, 0.0, 4.0, plan, tmp_path / "o", quality="preview", basename="h")
    info = probe(result.output)
    assert (info.width, info.height) == (1920, 1080) and abs(info.duration - 4.0) < 0.1
    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(result.output), "-vf",
                          "scale=192:108,format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 108, 192)
    assert frames[0].mean() < 30 < frames[30].mean()  # entra do preto
    assert frames[60][:, :10].mean() > 40 and frames[60][:, -10:].mean() > 40  # laterais com o fundo desfocado
    ass = (tmp_path / "o" / "h.ass").read_text(encoding="utf-8")  # pedidos de proposito: legenda e @ do canal
    assert f"PlayResX: {LANDSCAPE_PLAY_W}" in ass and "twitch.tv/teste" in ass and "OLHA ISSO" in ass
    assert f"\\pos({540 + (LANDSCAPE_PLAY_W - 1080) // 2}," in ass  # a legenda continua no centro
    assert "\\pos(3365," in ass  # e o @ continua encostado na direita
    # mesmo corte renderizado de novo sem textos: o .ass do render anterior nao fica para tras
    plain = render_clip(src, 0.0, 4.0, {"format": "horizontal", "words": words, "hook": None}, tmp_path / "o",
                        quality="preview", basename="h")
    assert not (tmp_path / "o" / "h.ass").exists() and "olha" in plain.srt.read_text(encoding="utf-8").lower()


def test_only_explicitly_enabled_texts_are_burned_on_the_long_cut():
    from clipador.media.captions import Word
    from clipador.media.render import horizontal_overlays

    words = [Word(1.0, 1.4, "olha")]
    base = {"format": "horizontal", "captions": {"enabled": False, "style": "none"}, "hook": None,
            "nametag": {"enabled": False, "text": "twitch.tv/teste"}, "brand": {"logo": True, "cta": False}}
    brand = {"cta_text": "Inscreva-se"}
    assert horizontal_overlays(base, brand, words, 10.0) is None
    assert horizontal_overlays({**base, "captions": {"style": "frase"}}, brand, words, 10.0) is None  # sem "enabled"
    assert horizontal_overlays({**base, "hook": {"text": "VIRADA", "enabled": False}}, brand, words, 10.0) is None
    assert horizontal_overlays({**base, "hook": {"text": "  "}}, brand, words, 10.0) is None
    assert horizontal_overlays({**base, "brand": {"logo": True}}, brand, words, 10.0) is None  # chamada so com cta
    hooked = horizontal_overlays({**base, "hook": {"text": "A VIRADA", "start": 0, "end": 3}}, brand, words, 10.0)
    assert hooked and "A VIRADA" in hooked


# ----------------------------------------------------------------------------- miniatura
def test_thumbnail_enlarges_the_cam_and_writes_big_text_with_a_yellow_last_word(tmp_path):
    from PIL import Image, ImageDraw

    from clipador.config import get_settings
    from clipador.media.thumbnail import THUMB_H, THUMB_W, compose_thumbnail, make_thumbnail

    frame = Image.new("RGB", (1920, 1080), (40, 90, 160))
    ImageDraw.Draw(frame).rectangle((1400, 650, 1880, 1040), fill=(230, 20, 20))  # "camera" no canto
    cam = {"x": 1400 / 1920, "y": 650 / 1080, "w": 480 / 1920, "h": 390 / 1080}
    fonts = get_settings().fonts_dir
    img = np.asarray(compose_thumbnail(frame, text="ele não acreditou no que viu", cam_rect=cam, fonts_dir=fonts))
    assert img.shape == (THUMB_H, THUMB_W, 3)
    left = img[:, : int(THUMB_W * 0.43)]
    assert ((left[..., 0] > 200) & (left[..., 1] < 60)).mean() > 0.9  # o rosto ocupa a coluna da esquerda
    right = img[:, int(THUMB_W * 0.47):]
    yellow = (right[..., 0] > 230) & (right[..., 1] > 190) & (right[..., 2] < 60)
    white = (right[..., 0] > 240) & (right[..., 1] > 240) & (right[..., 2] > 240)
    assert yellow.mean() > 0.01 and white.mean() > 0.05  # texto grande, ultima palavra em amarelo
    corner = img[int(THUMB_H * 0.85):, int(THUMB_W * 0.8):]
    assert not ((corner > 235).all(axis=2)).any()  # canto da duracao do YouTube livre

    plain = np.asarray(compose_thumbnail(frame, text="o maior susto", fonts_dir=fonts))
    assert plain[5, 5].mean() < np.asarray(frame)[5, 5].mean()  # sem camera: quadro escurecido com o texto

    src = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=30:d=2", "-c:v", "libx264", "-preset", "ultrafast", str(src)], check=True)
    out = make_thumbnail(src, 1.0, tmp_path / "capa.jpg", text="teste", cam_rect=cam, fonts_dir=fonts)
    with Image.open(out) as im:
        assert im.format == "JPEG" and im.size == (THUMB_W, THUMB_H)
    assert out.stat().st_size < 2 * 1024 * 1024 and not list(tmp_path.glob("*_quadro.jpg"))


# ----------------------------------------------------------------------------- API
def test_long_cut_api_creates_renders_and_suggests(logged, tmp_path, monkeypatch):
    from PIL import Image

    from clipador.api.serializers import clip_out
    from clipador.config import get_settings
    from clipador.db import session_scope
    from clipador.media import render
    from clipador.media.ffmpeg import probe
    from clipador.models import Clip, Job, Video

    real_args = render.encoder_args
    monkeypatch.setattr(render, "encoder_args", lambda fps, quality="final": real_args(fps, "preview"))
    live = 150.0  # live sintetica de 2,5 min
    src = tmp_path / "live.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=s=320x180:r=30:d={live}", "-f", "lavfi", "-i", f"sine=f=300:d={live}", "-c:v",
                    "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(src)], check=True)
    cam = {"x": 0.7, "y": 0.6, "w": 0.25, "h": 0.3}
    pid = logged.post("/api/projects", json={"name": "Cortes", "prefs": {"cam_rect": cam}}).json()["id"]
    vid = logged.post("/api/videos/upload", content=src.read_bytes(), params={
        "project_id": pid, "filename": "live.mp4", "rights_confirmed": "true"}).json()["id"]
    with session_scope() as db:  # o pipeline nao roda aqui: a analise e escrita direto abaixo
        for job in db.query(Job).filter(Job.video_id == vid).all():
            db.delete(job)
        v = db.get(Video, vid)
        v.duration, v.width, v.height, v.status = probe(v.path).duration, 320, 180, "ready"

    body = {"start": 0.0, "end": live, "thumb_text": "virada histórica", "render": True}
    assert logged.post(f"/api/videos/{vid}/long-cuts", json=body).status_code == 409  # sem analise ainda
    assert logged.get(f"/api/videos/{vid}/long-cuts/suggest").status_code == 409
    no_dead = logged.post(f"/api/videos/{vid}/long-cuts", json={**body, "remove_dead": False, "render": False})
    assert no_dead.status_code == 200 and no_dead.json()["plan"]["silence"]["enabled"] is False
    assert logged.post(f"/api/videos/{vid}/long-cuts", json={**body, "end": 50.0}).status_code == 400  # < 1 min
    assert logged.post(f"/api/videos/{vid}/long-cuts", json={**body, "end": 200.0}).status_code == 400  # passa do fim
    assert logged.post(f"/api/videos/{vid}/long-cuts", json={**body, "start": 100.0}).status_code == 400  # < 1 min
    assert logged.post("/api/videos/999/long-cuts", json=body).status_code == 404
    with session_scope() as db:
        assert db.query(Job).filter(Job.type == "clip.render").count() == 0  # render=False nao enfileira

    # fala 0-10 | parado e em silencio 10-52 (42 s) | fala 52-62 | AFK com musica 62-140 (78 s) | fala 140-150
    vdir = get_settings().videos_dir / str(vid)
    _signals(live, quiet=[(10, 52)], still=[(10, 52)], afk=[(62, 140)]).save(vdir / "signals.npz")
    _transcript(live, [(0, 10), (52, 62), (140, 150)]).save(vdir / "transcript.json")
    sessions = logged.get(f"/api/videos/{vid}/long-cuts/suggest").json()["sessions"]
    # o AFK de 78 s separa duas sessoes curtas, que voltam a ser uma so (cada sessao tenta ter 5 min)
    assert len(sessions) == 1 and sessions[0]["start"] == 0 and sessions[0]["end"] == live
    assert sessions[0]["label"].startswith("Sessão 1")

    created = logged.post(f"/api/videos/{vid}/long-cuts", json={**body, "min_dead_s": 999})
    assert created.status_code == 200, created.text
    c = created.json()
    assert c["format"] == "horizontal" and c["kind"] == "historia" and c["profile_key"] == "story"
    assert c["status"] == "candidate" and c["approval"] == "pending" and c["title"].startswith("Corte longo de 2 min")
    plan = c["plan"]
    # minimo levado a 60 s: a parada de 42 s fica, so o AFK de 78 s sai
    assert plan["silence"]["min_dead_s"] == 60 and plan["silence"]["enabled"] and plan["silence"]["cuts"] == 1
    assert plan["facecam"] == cam and plan["thumb_text"] == "VIRADA HISTÓRICA"
    logged.delete(f"/api/clips/{c['id']}")
    with session_scope() as db:
        for job in db.query(Job).filter(Job.type == "clip.render").all():
            db.delete(job)

    c = logged.post(f"/api/videos/{vid}/long-cuts", json={**body, "title": "LIVE INTEIRA"}).json()
    keep = c["plan"]["silence"]["keep"]
    assert c["title"] == "LIVE INTEIRA" and len(keep) == 3 and c["plan"]["silence"]["cuts"] == 2
    with session_scope() as db:
        job = db.query(Job).filter(Job.type == "clip.render", Job.clip_id == c["id"]).one()
        assert job.dedupe_key == f"clip.render:{c['id']}" and job.video_id == vid
    assert run_queue() == [("clip.render", "succeeded")]
    done = logged.get(f"/api/clips/{c['id']}").json()
    assert done["status"] == "rendered" and done["has_output"] and done["has_cover"] and done["format"] == "horizontal"
    with session_scope() as db:
        row = db.get(Clip, c["id"])
        out = probe(row.output_path)
        kept = sum(b - a for a, b in keep)
        assert (out.width, out.height) == (1920, 1080) and 30 <= kept <= 36  # 150 s - ~117 s parados
        assert abs(out.duration - kept) < 0.15
        with Image.open(row.cover_path) as cover:
            assert cover.size == (1280, 720) and cover.format == "JPEG"
    listed = logged.get("/api/clips", params={"video_id": vid}).json()
    assert {x["format"] for x in listed} == {"horizontal"}
    assert clip_out(Clip(id=1, video_id=1, project_id=1, start=0.0, end=10.0, plan={}))["format"] == "vertical"
