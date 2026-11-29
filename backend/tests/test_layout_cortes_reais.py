"""Regressoes vistas em cortes de lives reais (estudio multicamera da Twitch, novembro de 2026).

- programa de cameras (podcast/estudio) tratado como streamer + jogo: a faixa de cima virava queixo, microfone ou
  parede, ampliada ate 7,8x, e repetia a cena de baixo; o recorte de baixo cortava as pessoas da mesa;
- legenda em "frase" picotada em palavras soltas que piscavam por 0,12 s e SRT com cues sobrepostos;
- cortes mudos (programa da live mudo no Mixer) entregues como prontos;
- corte terminando seco, no meio do som.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from clipador.media import analysis, reframe
from clipador.media.analysis import Signals, black_clip, classify_facecam, silent_clip
from clipador.media.captions import Word, build_ass, build_srt, clean_words, phrase_pages, phrase_timing
from clipador.media.ffmpeg import MediaInfo, probe


def _info(w: int = 1280, h: int = 720, dur: float = 80.0) -> MediaInfo:
    return MediaInfo(duration=dur, width=w, height=h, fps=30.0, has_video=True, has_audio=True, video_codec="h264",
                     audio_codec="aac", size_bytes=1, format_name="mp4")


def _smooth_image(rng: np.random.Generator, h: int = 180, w: int = 320) -> np.ndarray:
    """Imagem natural de mentira: manchas grandes (pixels vizinhos parecidos)."""
    import cv2

    small = rng.uniform(20, 235, (9, 16)).astype(np.float32)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC).clip(0, 255)


# ----------------------------------------------------------------------------- deteccao da webcam
def _overlay_case(rect=(0.72, 0.62, 0.26, 0.34), n: int = 14):
    """Jogo mudando a cada amostra + webcam colada por cima (quarto com variacao propria de exposicao)."""
    rng = np.random.default_rng(7)
    h, w = 180, 320
    x0, y0 = int(rect[0] * w), int(rect[1] * h)
    x1, y1 = int((rect[0] + rect[2]) * w), int((rect[1] + rect[3]) * h)
    room = _smooth_image(np.random.default_rng(99), y1 - y0, x1 - x0)
    face = (rect[0] + rect[2] * 0.3, rect[1] + rect[3] * 0.18, rect[2] * 0.32, rect[3] * 0.45)
    grays, found = [], []
    for _ in range(n):
        frame = _smooth_image(rng)
        frame[y0:y1, x0:x1] = (room + rng.uniform(-18, 18)).clip(0, 255)
        grays.append(frame.astype(np.uint8))
        jitter = rng.uniform(-0.004, 0.004, 2)
        found.append([(face[0] + jitter[0], face[1] + jitter[1], face[2], face[3])])
    return grays, found


def test_webcam_over_changing_game_is_found_with_its_real_rectangle():
    grays, found = _overlay_case()
    cam = classify_facecam(found, grays, (1280, 720))
    assert cam and "x" in cam, cam
    assert abs(cam["x"] - 0.72) < 0.03 and abs(cam["y"] - 0.62) < 0.04
    assert cam["x"] + cam["w"] > 0.95 and cam["y"] + cam["h"] > 0.93
    assert cam["hits"] <= cam["samples"]


def test_studio_with_fixed_guests_and_camera_cuts_is_not_a_webcam():
    """Estudio multicamera: plano aberto (convidados sempre no mesmo lugar) intercalado com closes. O convidado
    "fixo" nao e webcam: nao ha borda que separe duas imagens independentes."""
    rng = np.random.default_rng(3)
    wide, close_a, close_b = (_smooth_image(np.random.default_rng(s)) for s in (1, 2, 3))
    guests = [(0.17, 0.52, 0.035, 0.1), (0.28, 0.47, 0.045, 0.11), (0.46, 0.4, 0.04, 0.09),
              (0.66, 0.44, 0.04, 0.1), (0.73, 0.5, 0.045, 0.11)]
    grays, found = [], []
    for i in range(14):
        kind = i % 3
        base = wide if kind != 2 else (close_a if i % 2 else close_b)
        grays.append((base + rng.normal(0, 2, base.shape)).clip(0, 255).astype(np.uint8))
        found.append(list(guests) if kind != 2 else [(0.4, 0.22, 0.17, 0.42)])
    cam = classify_facecam(found, grays, (1280, 720))
    assert cam is not None and cam.get("talking_head") and "x" not in cam


def test_two_guests_side_by_side_count_once_per_frame():
    """O mesmo quadro nao conta duas vezes (antes: hits=17 com 14 amostras)."""
    pair = [(0.65, 0.44, 0.04, 0.1), (0.70, 0.45, 0.04, 0.1)]
    track = analysis._face_track([pair] * 6, pair[0])
    assert sum(t is not None for t in track) == 6


def test_centered_or_tiny_detected_camera_is_refused_but_a_marked_one_is_kept():
    info = _info()
    centered = {"x": 0.294, "y": 0.2267, "w": 0.4158, "h": 0.48}
    tiny = {"x": 0.653, "y": 0.4411, "w": 0.1083, "h": 0.1386}  # 139x100 px: 7,8x na faixa de cima
    assert "meio do quadro" in reframe.facecam_problem(centered, info, 730)
    assert "pequena demais" in reframe.facecam_problem(tiny, info, 730)
    assert reframe.cam_upscale(tiny, info, 730) > 7
    assert reframe.facecam_problem({**tiny, "manual": True}, info, 730) == ""
    assert reframe.facecam_problem({**centered, "project": True}, info, 730) == ""
    corner = {"x": 0.73, "y": 0.72, "w": 0.26, "h": 0.27}  # webcam comum de canto numa gravacao 720p
    assert reframe.facecam_problem(corner, info, 730) == ""
    # live real da CNN Brasil (painel): a "camera" achada era a cabeca da convidada no alto e no meio do quadro
    painel = {"x": 0.4672, "y": 0.0, "w": 0.1375, "h": 0.3583}
    assert "pessoa em cena" in reframe.facecam_problem(painel, info, 730)
    top_left = {"x": 0.0, "y": 0.0, "w": 0.25, "h": 0.3}
    assert reframe.facecam_problem(top_left, info, 730) == ""


# ----------------------------------------------------------------------------- programa de cameras
WIDE = [(0.17, 0.52, 0.035, 0.1), (0.46, 0.4, 0.04, 0.09), (0.7, 0.45, 0.045, 0.11)]
CLOSE = [(0.40, 0.22, 0.17, 0.42)]


def test_people_shots_wide_full_frame_close_follows_face_and_jumps_on_cut():
    # 2 amostras/s: 0-4 s plano aberto, 4-10 s close
    samples = [WIDE] * 8 + [CLOSE] * 12
    out = reframe.people_shots(Path("x"), 0.0, 10.0, [4.0], samples=samples)
    assert out["windows"] == [(0.0, 4.0)]
    assert out["close"] == pytest.approx(6.0)
    kf = out["keyframes"]
    before = [x for t, x in kf if t < 3.9]
    after = [x for t, x in kf if t >= 4.0]
    assert after and all(abs(x - 0.485) < 0.01 for x in after)  # centro do rosto do close, sem deslizar
    assert any(abs(t - (4.0 - reframe.CUT_HOLD)) < 1e-6 for t, _ in kf) or before[-1] == pytest.approx(after[0])


def test_two_people_medium_shot_is_not_a_close():
    assert not reframe.is_close([(0.22, 0.31, 0.095, 0.26), (0.72, 0.30, 0.096, 0.22)])
    assert reframe.is_close(CLOSE)
    assert not reframe.is_close(WIDE)


def test_cam_absent_windows_show_full_frame_in_scenes_without_the_camera():
    cam = {"x": 0.0, "y": 0.42, "w": 0.26, "h": 0.25}
    in_cam = [(0.08, 0.47, 0.05, 0.11)]
    samples = [in_cam] * 8 + [[]] * 8 + [in_cam] * 4  # 0-4 s camera, 4-8 s vinheta, 8-10 s camera
    assert reframe.cam_absent_windows(Path("x"), 0, 10, cam, [4.0, 8.0], samples=samples) == [(4.0, 8.0)]
    # ninguem na camera o corte inteiro: mantem o layout (nao da para afirmar que a cena mudou)
    assert reframe.cam_absent_windows(Path("x"), 0, 10, cam, [4.0, 8.0], samples=[[]] * 20) == []


@pytest.fixture(scope="module")
def two_shot_video(tmp_path_factory) -> Path:
    """10 s, troca de cena em 4 s (fundo muda de cor)."""
    out = tmp_path_factory.mktemp("estudio") / "estudio.mp4"
    vf = ("color=c=0x203040:s=640x360:r=30:d=10,"
          "drawbox=x=0:y=0:w=640:h=360:color=0x806040:t=fill:enable='gte(t,4)',format=yuv420p[v];"
          "sine=f=220:d=10[a]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", vf, "-map", "[v]",
                    "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-t", "10", str(out)],
                   check=True)
    return out


def _fake_faces(monkeypatch, samples):
    monkeypatch.setattr(reframe, "face_samples", lambda src, start, end, fps=reframe.FACE_FPS: samples)


def test_studio_clip_gets_face_crop_with_full_frame_wide_shots(two_shot_video, monkeypatch):
    _fake_faces(monkeypatch, [WIDE] * 8 + [CLOSE] * 12)
    info = probe(two_shot_video)
    fr = reframe.analyze_framing(two_shot_video, info, 0.0, 10.0, facecam={"talking_head": True, "multicam": True})
    assert fr.layout == "interview" and "planos abertos" in fr.reason
    assert len(fr.full_frame) == 1 and fr.full_frame[0][0] == 0.0 and 3.5 < fr.full_frame[0][1] < 4.5
    assert fr.full_frame_plan()["layout"] == "interview"
    assert fr.face_keyframes


def test_studio_clip_only_in_wide_shots_keeps_the_whole_table(two_shot_video, monkeypatch):
    _fake_faces(monkeypatch, [WIDE] * 20)
    info = probe(two_shot_video)
    fr = reframe.analyze_framing(two_shot_video, info, 0.0, 10.0, facecam={"talking_head": True})
    assert fr.layout == "fit" and not fr.full_frame


def test_old_detected_box_in_the_middle_does_not_become_camera_plus_game(two_shot_video, monkeypatch):
    """Plano salvo com a caixa antiga (0,29 x 0,48 no meio do quadro): nada de camera + jogo duplicado."""
    _fake_faces(monkeypatch, [WIDE] * 8 + [CLOSE] * 12)
    info = probe(two_shot_video)
    old = {"x": 0.294, "y": 0.2267, "w": 0.4158, "h": 0.48, "hits": 10, "samples": 14}
    fr = reframe.analyze_framing(two_shot_video, info, 0.0, 10.0, facecam=old, split_cam_h=730)
    assert fr.layout == "interview" and "meio do quadro" in fr.reason


def test_split_shows_full_frame_in_scene_without_the_webcam(two_shot_video, monkeypatch):
    cam = {"x": 0.0, "y": 0.6, "w": 0.3, "h": 0.4, "project": True}
    _fake_faces(monkeypatch, [[(0.1, 0.7, 0.06, 0.12)]] * 8 + [[]] * 12)
    info = probe(two_shot_video)
    fr = reframe.analyze_framing(two_shot_video, info, 0.0, 10.0, facecam=cam)
    assert fr.layout == "facecam_split"
    assert len(fr.full_frame) == 1 and 3.5 < fr.full_frame[0][0] < 4.5 and fr.full_frame[0][1] == 10.0
    assert "sem a câmera" in fr.reason


def test_render_interview_with_full_frame_windows(tiny_video, tmp_path):
    from clipador.media.render import render_clip

    plan = {"layout": "interview", "crop": {"keyframes": [[0, 0.5]]}, "captions": {"enabled": False},
            "full_frame": {"layout": "interview", "windows": [[3.0, 6.0]]}, "audio": {"normalize": False}}
    out = render_clip(tiny_video, 0.0, 6.0, plan, tmp_path / "o", basename="ff", quality="preview").output
    assert abs(probe(out).duration - 6.0) < 0.3

    def luma(t: float) -> float:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t}", "-i", str(out), "-frames:v", "1",
                              "-vf", "crop=200:60:440:60,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        return float(np.frombuffer(raw, np.uint8).mean())

    # em cima do quadro inteiro aparece o fundo desfocado e escurecido; no recorte, a propria imagem
    assert luma(1.5) - luma(4.5) > 8


def test_full_frame_only_applies_to_the_layout_it_was_computed_for():
    from clipador.media.render import full_frame_windows
    from clipador.media.timeline import OutTimeline, TimeMap

    otl = OutTimeline(TimeMap.full(10.0))
    plan = {"full_frame": {"layout": "interview", "windows": [[0.0, 4.0], [5.0, 5.1]]}}
    assert full_frame_windows(plan, "interview", otl, 10.0) == [(0.0, 4.0)]
    assert full_frame_windows(plan, "fill", otl, 10.0) == []  # layout trocado a mao
    assert full_frame_windows({"full_frame": None}, "interview", otl, 10.0) == []


def test_relayout_moves_captions_and_hook_out_of_the_split_seam():
    from clipador.editing import relayout_texts

    plan = {"layout": "interview", "split": {"cam_h": 730}, "edit_style": "cortes",
            "captions": {"position": 0.479, "size": 128, "font": "Poppins ExtraBold"},
            "hook": {"text": "x", "position": 0.38, "style": "outline"}, "facecam": {"x": 0.3}}
    relayout_texts(plan, _info(), "facecam_split")
    assert plan["captions"]["position"] == 0.68 and plan["captions"]["size"] == 118
    assert plan["hook"]["position"] == 0.15 and plan["facecam"] is None


# ----------------------------------------------------------------------------- legenda em frases
CLIP1 = [(0.23, 0.35, "É..."), (0.35, 1.15, "É"), (1.15, 1.93, "os"), (1.93, 2.35, "nabos."), (2.85, 3.07, "Aqui"),
         (3.07, 3.15, "a"), (3.15, 3.45, "gente"), (3.45, 3.57, "tinha,"), (3.75, 3.79, "né,"), (4.33, 4.37, "o"),
         (4.37, 4.55, "crente"), (4.55, 4.91, "corpo"), (4.91, 5.45, "ia"), (5.45, 5.59, "se"),
         (5.59, 5.91, "destruindo"), (5.91, 6.07, "quanto"), (6.07, 6.53, "mais..."), (6.53, 6.93, "Acabou"),
         (6.93, 7.01, "que"), (7.01, 7.37, "vocês"), (7.37, 7.51, "nem"), (7.51, 7.77, "acabaram"),
         (7.77, 7.95, "vendo"), (7.95, 8.15, "essas"), (8.15, 8.53, "artes,"), (8.55, 8.71, "porque..."),
         (8.71, 9.25, "Já"), (9.25, 9.61, "atacaram,"), (9.75, 10.05, "deixou"), (10.05, 10.43, "explodir"),
         (10.43, 10.59, "ele."), (10.85, 11.25, "Mas"), (11.25, 13.27, "tinha...")]


def test_phrase_captions_do_not_flash_single_words():
    words = [Word(a, b, t) for a, b, t in CLIP1]
    pages = phrase_pages(words, max_words=5)
    timing = phrase_timing(pages)
    texts = [" ".join(w.text for w in p.words) for p in pages]
    assert all(len(p.words) >= 2 for p in pages), texts
    assert all(t1 - t0 >= 0.7 for t0, t1 in timing), timing
    assert all(timing[i][1] <= timing[i + 1][0] + 1e-9 for i in range(len(timing) - 1))
    assert texts[0] == "É os nabos."  # a hesitacao "É... É" vira uma palavra so
    assert not any(t in ("né,", "porque...", "ele.") for t in texts)
    ass = build_ass(words, {"style": "frase", "max_words": 5, "font": "Poppins ExtraBold", "size": 118},
                    duration=14.0)
    shown = [line.rsplit("}", 1)[-1] for line in ass.splitlines() if line.startswith("Dialogue: 1")]
    assert len(shown) == len(pages) and all(" " in s or "\\N" in s for s in shown)


def test_merged_phrase_keeps_every_word_on_two_lines():
    words = [Word(0.0, 0.3, "Acabou"), Word(0.3, 0.5, "que"), Word(0.5, 0.8, "vocês"), Word(0.8, 1.0, "nem"),
             Word(1.0, 1.3, "acabaram"), Word(1.32, 1.4, "porque...")]
    ass = build_ass(words, {"style": "frase", "max_words": 5, "uppercase": False}, duration=3.0)
    text = " ".join(line.rsplit("}", 1)[-1].replace("\\N", " ") for line in ass.splitlines()
                    if line.startswith("Dialogue: 1"))
    for w in ("Acabou", "vocês", "acabaram", "porque"):
        assert w in text


def test_srt_cues_never_overlap_and_hesitation_is_merged():
    words = [Word(a, b, t) for a, b, t in CLIP1]
    srt = build_srt(words)
    assert "É...\n" not in srt and "É os nabos." in srt
    cues = []
    for block in srt.strip().split("\n\n"):
        a, b = block.split("\n")[1].split(" --> ")

        def sec(x: str) -> float:
            h, m, rest = x.split(":")
            s, ms = rest.split(",")
            return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

        cues.append((sec(a), sec(b)))
    assert all(cues[i][1] <= cues[i + 1][0] for i in range(len(cues) - 1))


def test_clean_words_keeps_real_repetition():
    words = [Word(0.0, 0.3, "não"), Word(1.5, 1.8, "não")]  # "não... (pausa) não": duas falas, fica
    assert len(clean_words(words)) == 2


def test_zero_length_word_is_not_dropped_from_the_captions(tiny_video, tmp_path):
    from clipador.media.render import render_clip

    plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]}, "audio": {"normalize": False},
            "captions": {"style": "frase", "max_words": 5, "uppercase": False},
            "words": [{"t0": 0.5, "t1": 0.9, "text": "performance"}, {"t0": 0.9, "t1": 0.9, "text": "da"},
                      {"t0": 0.9, "t1": 1.6, "text": "RS7"}]}
    res = render_clip(tiny_video, 0.0, 3.0, plan, tmp_path / "o", basename="z", quality="preview")
    # a primeira palavra do corte sai com maiuscula (claude-v3): o que importa aqui e nao perder a palavra
    assert "Performance da RS7" in (tmp_path / "o" / "z.ass").read_text(encoding="utf-8").replace("\\N", " ")
    assert res.output.exists()


# ----------------------------------------------------------------------------- audio: corte mudo e fim seco
def _sig(rms: np.ndarray, bright: float = 90.0, motion: float = 4.0) -> Signals:
    n = len(rms)
    return Signals(rate=4, rms_db=rms.astype(np.float32), motion=np.full(n, motion, np.float32),
                   cols=np.zeros((n, 32), np.float32), brightness=np.full(n, bright, np.float32),
                   cuts=np.zeros(0, np.float32))


def test_silent_and_black_clip_detection_from_the_signals():
    assert silent_clip(_sig(np.full(200, -72.0)), 5, 45)  # programa da live mudo no Mixer
    assert silent_clip(_sig(np.r_[np.full(100, -58.0), np.full(100, -90.0)]), 0, 50)  # ruido baixo e depois zero
    assert not silent_clip(_sig(np.full(200, -24.0)), 5, 45)  # fala normal
    quiet_talk = np.full(200, -62.0)
    quiet_talk[::4] = -30.0  # fala com pausas
    assert not silent_clip(_sig(quiet_talk), 0, 50)
    assert black_clip(_sig(np.full(200, -20.0), bright=16.0, motion=0.0), 0, 50)  # janela minimizada
    assert not black_clip(_sig(np.full(200, -20.0), bright=16.0, motion=6.0), 0, 50)  # cena escura com acao


@pytest.fixture(scope="module")
def muted_video(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("mudo") / "mudo.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=30:d=5", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "5",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(out)], check=True)
    return out


def test_silent_clip_is_refused_instead_of_delivered_as_ready(muted_video, tmp_path):
    from clipador.jobs.queue import PermanentError
    from clipador.media.render import SilentClipError, clip_loudness, render_clip

    assert clip_loudness(muted_video, 0, 5) < -60
    plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]}, "audio": {"silent": True}}
    with pytest.raises(SilentClipError) as exc:
        render_clip(muted_video, 0.0, 5.0, plan, tmp_path / "o", basename="m", quality="preview")
    assert isinstance(exc.value, PermanentError) and "sem som" in str(exc.value)
    assert not (tmp_path / "o" / "m.mp4").exists()
    # quem quiser o corte mesmo assim (editor), libera
    plan["audio"]["allow_silent"] = True
    assert render_clip(muted_video, 0.0, 5.0, plan, tmp_path / "o", basename="m", quality="preview").output.exists()


def test_flag_is_rechecked_against_the_real_audio(tiny_video, tmp_path):
    """Plano marcado como mudo, mas o trecho tem som (ex.: o inicio mudou): renderiza normalmente."""
    from clipador.media.render import render_clip

    plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]}, "audio": {"silent": True}}
    assert render_clip(tiny_video, 4.0, 12.0, plan, tmp_path / "o", basename="s", quality="preview").output.exists()


def test_build_plan_marks_a_muted_stretch(tiny_video):
    from clipador.ai.transcribe import Transcript
    from clipador.editing import build_plan

    info = probe(tiny_video)
    sig = _sig(np.r_[np.full(28, -24.0), np.full(28, -80.0)])  # 7 s com som, 7 s mudos
    common = dict(src=tiny_video, info=info, kind="reacao", profile_key="funny", profile={}, sig=sig,
                  tr=Transcript(language="pt", duration=14.0), peaks=[], layout_pref="fill")
    assert build_plan(start=7.0, end=14.0, **common)["audio"]["silent"] is True
    assert build_plan(start=0.0, end=7.0, **common)["audio"]["silent"] is False


def test_clip_ends_with_a_short_audio_fade(tiny_video, tmp_path):
    """O corte que termina no meio do som (tom alto de 5 a 6 s) nao acaba com um estalo."""
    from clipador.media.render import render_clip

    plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]}, "audio": {"normalize": False}}
    out = render_clip(tiny_video, 3.0, 5.8, plan, tmp_path / "o", basename="f", quality="preview").output
    pcm = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-ac", "1", "-ar", "48000", "-f", "s16le", "-"],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(pcm, np.int16).astype(np.float64) / 32768

    def rms(x: np.ndarray) -> float:
        return float(np.sqrt((x ** 2).mean()) + 1e-9)

    assert rms(a[-480:]) < 0.35 * rms(a[-9600:-4800])  # ultimos 10 ms bem abaixo de 100-200 ms antes do fim
