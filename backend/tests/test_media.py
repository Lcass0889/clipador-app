"""Processamento real de video com FFmpeg: analise, enquadramento, legendas e render."""

from __future__ import annotations

import pytest

from clipador.jobs.queue import PermanentError
from clipador.media.analysis import analyze_signals, excitement_curve, find_peaks
from clipador.media.captions import Word, ass_color, build_ass, build_pages, build_srt
from clipador.media.ffmpeg import probe
from clipador.media.reframe import analyze_framing
from clipador.media.render import caption_position_for, render_clip
from clipador.media.timeline import TimeMap, build_keep_segments
from clipador.storage import validate_video_file


def test_timemap_maps_removed_gaps_to_next_segment():
    tm = TimeMap([(0.0, 4.0), (6.0, 10.0)])
    assert tm.duration == 8.0
    assert tm.to_output(3.0) == 3.0
    assert tm.to_output(5.0) == 4.0  # dentro do trecho removido: cola no proximo
    assert tm.to_output(7.0) == 5.0
    assert tm.is_kept(7.0) and not tm.is_kept(5.0)


def test_keep_segments_shorten_only_long_unprotected_pauses():
    keep = build_keep_segments(20.0, [(3.0, 6.0), (10.0, 10.5), (14.0, 17.0)], max_pause=0.6,
                               protect=[(13.0, 18.0)])
    assert len(keep) == 2  # so a primeira pausa foi encurtada
    removed = keep[1][0] - keep[0][1]
    assert 1.5 < removed < 3.0  # sobra um respiro de ~0,6 s
    assert keep[-1][1] == 20.0
    assert build_keep_segments(10.0, [], max_pause=0.6) == [(0.0, 10.0)]


def test_caption_pages_break_on_pause_and_punctuation():
    words = [Word(0.0, 0.3, "Meu"), Word(0.3, 0.6, "Deus,"), Word(0.6, 0.9, "olha"), Word(0.9, 1.2, "isso!"),
             Word(3.0, 3.4, "Três"), Word(3.4, 3.7, "de"), Word(3.7, 4.0, "uma")]
    pages = build_pages(words, max_words=3)
    assert [len(p.words) for p in pages] == [3, 1, 3]
    assert all(pages[i].t1 <= pages[i + 1].t0 for i in range(len(pages) - 1))


def test_ass_has_highlight_safe_position_and_pt_br_text():
    words = [Word(0.2, 0.6, "Não"), Word(0.6, 1.0, "acredito!")]
    ass = build_ass(words, {"highlight": "#FFE45E", "position": 0.99}, duration=5.0,
                    hook={"text": "Três de uma vez?", "start": 0, "end": 2.5}, cta={"text": "Segue aí", "duration": 2})
    assert "NÃO" in ass and "ACREDITO!" in ass
    assert ass_color("#FFE45E") in ass
    assert "\\pos(540,1478)" in ass  # 0.99 foi limitado a area segura (0.77 * 1920)
    assert "Style: Hook" in ass and "SEGUE AÍ" in ass
    srt = build_srt(words)
    assert "00:00:00,200 -->" in srt and "Não acredito!" in srt


def test_rejects_file_that_is_not_a_video(tmp_path):
    fake = tmp_path / "falso.mp4"
    fake.write_bytes(b"isto nao e um video" * 200)
    with pytest.raises(PermanentError) as exc:
        validate_video_file(fake)
    assert "ler o vídeo" in str(exc.value) or "válid" in str(exc.value)
    txt = tmp_path / "nota.txt"
    txt.write_text("x" * 5000)
    with pytest.raises(PermanentError):
        validate_video_file(txt)


def test_signals_find_the_loud_moments(tiny_video, tmp_path):
    info = validate_video_file(tiny_video)
    sig = analyze_signals(tiny_video, info, tmp_path / "work")
    assert abs(sig.duration - 14.0) < 0.6
    peaks = [p["t"] for p in find_peaks(excitement_curve(sig), sig.rate, min_gap_s=3, limit=4)]
    assert any(4.0 <= t <= 7.0 for t in peaks) and any(9.0 <= t <= 12.0 for t in peaks)


def test_camera_follows_the_moving_object(tiny_video):
    """O quadrado vai de x~11% a x~85% em 14 s; o recorte vertical precisa acompanhar."""
    info = probe(tiny_video)
    framing = analyze_framing(tiny_video, info, 0.0, 14.0, preferred="fill")
    keys = framing.keyframes
    assert keys[-1][1] - keys[0][1] > 0.35, keys  # a camera andou para a direita
    for t, x in keys[1:]:
        target = (40 + 36 * t + 30) / 640
        assert abs(x - target) < 0.2, (t, x, target)  # o alvo fica dentro da janela (largura ~0,32)
    assert framing.coverage["fill"] > 0.8
    auto = analyze_framing(tiny_video, info, 0.0, 14.0)
    assert auto.layout == "fill" and "acompanha" in auto.reason


def test_render_produces_valid_vertical_file_for_each_layout(tiny_video, tmp_path):
    info = probe(tiny_video)
    framing = analyze_framing(tiny_video, info, 2.0, 12.0)
    assert framing.layout in ("fill", "focus", "wide", "fit")
    base_plan = {
        "crop": {"keyframes": framing.to_dict()["keyframes"]},
        "words": [{"t0": 0.5, "t1": 1.0, "text": "Olha"}, {"t0": 1.0, "t1": 1.6, "text": "isso!"}],
        "hook": {"text": "Teste", "start": 0, "end": 2},
        "zooms": [{"t": 3.0, "duration": 1.2, "scale": 1.2, "ease": "punch"}],
        "sfx": [{"t": 3.0, "name": "impact", "gain_db": -8}],
        "silence": {"enabled": True, "max_pause": 0.6, "keep": [[0.0, 4.0], [5.0, 10.0]]},
        "transitions": {"intro": "zoom_in", "outro": "fade"}, "audio": {"normalize": True}, "cover_t": 3.0,
    }
    for layout in ("fill", "focus", "fit"):
        plan = {**base_plan, "layout": layout,
                "captions": {"position": caption_position_for(layout, info, 0.68)}}
        result = render_clip(tiny_video, 2.0, 12.0, plan, tmp_path / layout, brand={"cta_text": "Segue!"},
                             basename="t")
        out = probe(result.output)
        assert (out.width, out.height) == (1080, 1920)
        assert out.video_codec == "h264" and out.has_audio and out.audio_codec == "aac"
        assert abs(out.duration - 9.0) < 0.35  # 10 s menos 1 s de pausa removida
        assert result.cover.exists() and result.cover.stat().st_size > 2000
        assert "Olha isso!" in result.srt.read_text(encoding="utf-8")


def test_render_facecam_split_and_cancel(tiny_video, tmp_path):
    from clipador.media.ffmpeg import Cancelled

    plan = {"layout": "facecam_split", "facecam": {"x": 0.0, "y": 0.6, "w": 0.3, "h": 0.4},
            "crop": {"keyframes": [[0, 0.5]]}, "words": [], "captions": {"enabled": False}}
    result = render_clip(tiny_video, 0.0, 6.0, plan, tmp_path / "split", basename="s")
    assert probe(result.output).display_size == (1080, 1920)
    with pytest.raises(Cancelled):
        render_clip(tiny_video, 0.0, 12.0, {"layout": "fill", "words": []}, tmp_path / "cancel", basename="c",
                    is_cancelled=lambda: True)
    assert not (tmp_path / "cancel" / "c.mp4").exists()  # nada pela metade fica no destino


def test_fit_layout_keeps_the_aspect_of_a_vertical_source(tmp_path):
    """"Quadro inteiro" numa origem vertical: a altura e limitada, entao a largura encolhe junto (sem achatar)."""
    import subprocess

    from PIL import Image

    from clipador.media.ffmpeg import MediaInfo
    from clipador.media.render import boxed_geometry

    def info(w: int, h: int) -> MediaInfo:
        return MediaInfo(duration=10, width=w, height=h, fps=30, has_video=True, has_audio=False,
                         video_codec="h264", audio_codec="", size_bytes=0, format_name="mp4")

    assert boxed_geometry("fit", info(1080, 1920)) == (1080, 1920, 856, 1520, 200)
    for w, h in ((1080, 1920), (1080, 2400), (720, 1280), (360, 640)):
        cw, ch, fw, fh, _ = boxed_geometry("fit", info(w, h))
        assert (cw, ch) == (w, h) and fh == 1520 and abs(fw / fh - w / h) < 0.005
    # onde a altura nao estoura, nada muda: o quadro continua ocupando a largura toda
    assert boxed_geometry("fit", info(640, 360)) == (640, 360, 1080, 608, 546)
    assert boxed_geometry("focus", info(1920, 1080))[2:4] == (1080, 1080)
    assert boxed_geometry("wide", info(1920, 1080))[2] == 1080

    src = tmp_path / "vertical_branco.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=white:s=360x640:r=30:d=4", "-an", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(src)], check=True)
    plan = {"layout": "fit", "words": [], "captions": {"enabled": False}, "cover_t": 1.0,
            "zooms": [{"t": 2.0, "duration": 1.0, "scale": 1.2, "ease": "punch"}]}
    result = render_clip(src, 0.0, 4.0, plan, tmp_path / "fit", basename="v")
    assert probe(result.output).display_size == (1080, 1920)
    with Image.open(result.cover) as cover:
        gray = cover.convert("L")
        inside, beside = gray.getpixel((540, 960)), gray.getpixel((40, 960))
    assert inside > 245  # o quadro branco, no centro
    assert beside < 240  # ao lado dele aparece o fundo desfocado e escurecido, nao a imagem esticada


def test_boxed_layouts_never_crop_beyond_an_odd_sized_source(tmp_path):
    """Gravacao de tela com largura/altura impar (ex.: 853x479): o recorte nao pode passar do quadro original."""
    import subprocess

    from clipador.media.ffmpeg import MediaInfo
    from clipador.media.render import boxed_geometry

    def info(w: int, h: int) -> MediaInfo:
        return MediaInfo(duration=10, width=w, height=h, fps=30, has_video=True, has_audio=False,
                         video_codec="vp9", audio_codec="", size_bytes=0, format_name="webm")

    for w, h in ((1279, 719), (853, 479), (1365, 767), (1919, 1079), (1280, 719), (1279, 720)):
        for layout in ("focus", "wide", "fit"):
            cw, ch, *_ = boxed_geometry(layout, info(w, h))
            assert cw <= w and ch <= h and cw % 2 == 0 and ch % 2 == 0, (w, h, layout, cw, ch)
    # origem par: nada muda
    assert boxed_geometry("focus", info(1920, 1080))[:2] == (1080, 1080)
    assert boxed_geometry("fit", info(1280, 720))[:2] == (1280, 720)

    src = tmp_path / "impar.mkv"  # 4:4:4 porque o libx264 em 4:2:0 nao aceita dimensao impar
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=854x480:r=30:d=3", "-vf", "scale=853:479", "-an", "-c:v", "libx264", "-preset",
                    "ultrafast", "-pix_fmt", "yuv444p", str(src)], check=True)
    assert probe(src).display_size == (853, 479)
    for layout in ("focus", "fit"):  # antes: "Invalid too big or non positive size for width '480' or height '480'"
        plan = {"layout": layout, "words": [], "captions": {"enabled": False}}
        result = render_clip(src, 0.0, 3.0, plan, tmp_path / layout, basename="i", quality="draft")
        assert probe(result.output).display_size == (1080, 1920)


def test_hook_keeps_its_duration_when_a_pause_is_removed_under_it(tiny_video, tmp_path):
    """O gancho e um texto sobre o arquivo final: cortar uma pausa no comeco nao pode apaga-lo nem encurta-lo."""

    def hook_lines(name: str, keep: list[list[float]]) -> list[str]:
        plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]}, "words": [],
                "hook": {"text": "Teste", "start": 0.0, "end": 2.6},
                "silence": {"enabled": True, "max_pause": 0.6, "keep": keep}}
        render_clip(tiny_video, 2.0, 12.0, plan, tmp_path / name, basename="t", quality="draft")
        ass = (tmp_path / name / "t.ass").read_text(encoding="utf-8")
        return [line for line in ass.splitlines() if line.startswith("Dialogue:") and ",Hook," in line]

    # pausa inteira no comeco (antes o gancho sumia) e corte dentro dos primeiros segundos (antes durava 0,9 s)
    for name, keep in (("comeco", [[3.0, 8.0]]), ("meio", [[0.0, 0.9], [3.5, 8.0]])):
        lines = hook_lines(name, keep)
        assert len(lines) == 1 and lines[0].startswith("Dialogue: 3,0:00:00.00,0:00:02.60,Hook,"), (keep, lines)
    # sem pausa removida embaixo do gancho, os tempos continuam os do plano
    lines = hook_lines("sem_corte", [[0.0, 5.0], [6.0, 10.0]])
    assert len(lines) == 1 and lines[0].startswith("Dialogue: 3,0:00:00.00,0:00:02.60,Hook,"), lines


def test_face_detection_works_when_folders_have_accents(tiny_video, tmp_path, monkeypatch):
    """No Windows o OpenCV nao abre caminhos com acento: modelo e quadros sao lidos pelo Python."""
    import shutil

    from clipador.media import analysis
    from clipador.media.reframe import detect_face_path

    model = tmp_path / "José" / "models" / analysis.FACE_MODEL.name
    model.parent.mkdir(parents=True)
    shutil.copy(analysis.FACE_MODEL, model)
    monkeypatch.setattr(analysis, "FACE_MODEL", model)
    detector = analysis.FaceDetector()
    assert detector.ok and detector.detect(analysis.np.zeros((180, 320, 3), analysis.np.uint8)) == []

    frames = []
    real_detect = analysis.FaceDetector.detect

    def counting_detect(self, img):
        frames.append(img.shape)
        return real_detect(self, img)

    monkeypatch.setattr(analysis.FaceDetector, "detect", counting_detect)
    info = probe(tiny_video)
    assert analysis.detect_facecam(tiny_video, info, tmp_path / "João" / "work") is None  # nao ha rosto no video
    assert len(frames) == 14 and frames[0][1] == 960  # mas todos os quadros de sondagem foram lidos

    # modelo ilegivel: o detector se declara indisponivel e o plano segue com o enquadramento central
    model.write_bytes(b"isto nao e um modelo onnx")
    assert analysis.FaceDetector().ok is False
    path = detect_face_path(tiny_video, 0.0, 2.0)
    assert path and all(x == 0.5 for _, x in path)


def test_interview_path_starts_on_the_speaker_instead_of_the_center(tiny_video, monkeypatch):
    """Rosto parado fora do centro: o recorte ja abre nele, em vez de sair do meio e deslizar ate la."""
    from clipador.media import analysis
    from clipador.media.reframe import detect_face_path

    box = (0.20, 0.25, 0.20, 0.40)  # centro horizontal em 0,30
    monkeypatch.setattr(analysis.FaceDetector, "detect", lambda self, img: [box])
    path = detect_face_path(tiny_video, 0.0, 4.0)
    assert len(path) >= 6 and path[0][0] == 0.0
    assert all(abs(x - 0.30) < 0.01 for _, x in path), path  # antes: 0,44 -> 0,398 -> 0,369...

    # o rosto so e achado na terceira amostra: as anteriores repetem a primeira posicao encontrada
    calls = []

    def late_face(self, img):
        calls.append(1)
        return [] if len(calls) <= 2 else [box]

    monkeypatch.setattr(analysis.FaceDetector, "detect", late_face)
    path = detect_face_path(tiny_video, 0.0, 4.0)
    assert all(abs(x - 0.30) < 0.01 for _, x in path), path  # antes: 0,5 -> 0,5 -> 0,44...

    # depois da primeira deteccao o movimento continua suavizado (0,7 do anterior + 0,3 do novo)
    centers = iter([0.30] + [0.70] * 40)
    monkeypatch.setattr(analysis.FaceDetector, "detect",
                        lambda self, img: [(next(centers) - 0.10, 0.25, 0.20, 0.40)])
    path = detect_face_path(tiny_video, 0.0, 2.0)
    assert abs(path[0][1] - 0.30) < 0.01 and abs(path[1][1] - 0.42) < 0.01, path


def test_changing_the_range_of_an_interview_clip_keeps_following_the_face(tiny_video, monkeypatch):
    """Mudar inicio/fim recalcula o recorte pelo rosto, como na criacao do corte (antes: pelo movimento)."""
    from clipador.editing import rebuild_for_range
    from clipador.media import analysis

    monkeypatch.setattr(analysis.FaceDetector, "detect", lambda self, img: [(0.20, 0.25, 0.20, 0.40)])
    plan = {"layout": "interview", "crop": {"keyframes": [[0, 0.5]]}, "words": [], "silence": {"enabled": False}}
    common = dict(src=tiny_video, info=probe(tiny_video), old_start=0.0, new_start=1.0, new_end=5.0, sig=None,
                  tr=None, profile={}, facecam={"talking_head": True})
    out = rebuild_for_range(plan, **common)
    assert out["layout"] == "interview"
    assert all(abs(x - 0.30) < 0.01 for _, x in out["crop"]["keyframes"]), out["crop"]
    # recorte ajustado a mao continua como o usuario deixou
    manual = rebuild_for_range({**plan, "crop_manual": True, "crop": {"keyframes": [[0, 0.8]]}}, **common)
    assert manual["crop"]["keyframes"] == [[0, 0.8]]
    # layout de entrevista escolhido a mao num video comum: tambem segue o rosto
    chosen = rebuild_for_range({**plan, "layout_manual": True}, **{**common, "facecam": None})
    assert chosen["layout"] == "interview"
    assert all(abs(x - 0.30) < 0.01 for _, x in chosen["crop"]["keyframes"]), chosen["crop"]


def test_vertical_video_without_audio_goes_through_selection_and_render(tmp_path):
    """Sem fala e sem som: a selecao usa so o movimento e o arquivo final ganha uma faixa de audio silenciosa."""
    import subprocess

    from clipador.ai.selection import SelectionPrefs, select_clips
    from clipador.ai.transcribe import Transcript
    from clipador.editing import build_plan
    from clipador.profiles import BASE_PROFILES

    src = tmp_path / "vertical_mudo.mp4"
    vf = ("color=c=0x101820:s=360x640:r=30:d=20[bg];testsrc2=s=360x640:r=30:d=20,format=yuva420p,"
          "colorchannelmixer=aa=0.8[fx];[bg][fx]overlay=enable='between(t,9,12)',format=yuv420p[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", vf, "-map", "[v]",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-t", "20", str(src)], check=True)
    info = validate_video_file(src)
    assert not info.has_audio and info.display_size == (360, 640)
    sig = analyze_signals(src, info, tmp_path / "w")
    tr = Transcript(language="", duration=info.duration)
    chosen, note = select_clips(tr, sig, SelectionPrefs(min_duration=6, max_duration=15, max_clips=2))
    assert len(chosen) == 1 and chosen[0].start < 9.5 < chosen[0].end
    assert chosen[0].signals["palavras"] == 0 and "sem fala" in chosen[0].reason
    c = chosen[0]
    plan = build_plan(src=src, info=info, start=c.start, end=c.end, kind=c.kind, profile_key=c.profile_key,
                      profile=BASE_PROFILES[c.profile_key], sig=sig, tr=tr, peaks=c.peaks)
    assert plan["layout"] == "fill" and "vertical" in plan["layout_reason"] and plan["words"] == []
    out = probe(render_clip(src, c.start, c.end, plan, tmp_path / "o", basename="v").output)
    assert out.display_size == (1080, 1920) and out.has_audio and abs(out.duration - c.duration) < 0.4
