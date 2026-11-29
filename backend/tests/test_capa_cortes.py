"""Capa dos cortes de live (V8): a capa não pode sair preta, borrada, no meio da fusão de transição, perto de uma
troca de câmera nem com o rosto cortado (só o queixo) no painel da câmera."""

from __future__ import annotations

import subprocess

import numpy as np
import pytest

from clipador.live import (COVER_FPS, best_cover_time, cover_roi, cover_window, face_quality, in_dissolve,
                           score_cover_frames, sharpness)

H, W = 120, 200


def textured(seed: int, h: int = H, w: int = W) -> np.ndarray:
    """Imagem com detalhe fino (nítida) e brilho médio."""
    rng = np.random.default_rng(seed)
    base = rng.integers(40, 215, size=(h // 4, w // 4), dtype=np.uint8)
    img = np.kron(base, np.ones((4, 4), np.uint8))
    img = img + rng.integers(0, 30, size=(h, w)).astype(np.uint8)
    return img.astype(np.uint8)


def blurred(img: np.ndarray) -> np.ndarray:
    import cv2

    return cv2.GaussianBlur(img, (0, 0), 6)


def bgr(gray: np.ndarray) -> np.ndarray:
    return np.repeat(gray[:, :, None], 3, axis=2)


def face(x=0.3, y=0.2, w=0.4, h=0.5, *, frontal=True, cut_top=False) -> tuple:
    """Rosto normalizado com os 5 pontos do YuNet (olho, olho, nariz, canto da boca, canto da boca)."""
    if cut_top:  # só o queixo aparece: olhos acima da imagem
        y = -0.35
    cx = x + w / 2
    gap = 0.2 * w if frontal else 0.05 * w
    nose = cx if frontal else cx + 0.15 * w
    ey, my = y + 0.38 * h, y + 0.75 * h
    return (x, y, w, h, cx - gap, ey, cx + gap, ey, nose, y + 0.55 * h, cx - 0.15 * w, my, cx + 0.15 * w, my)


# ----------------------------------------------------------------------------- geometria
def test_cover_roi_e_o_que_o_painel_da_camera_mostra():
    cam = {"x": 0.3, "y": 0.2, "w": 0.42, "h": 0.48}
    roi = cover_roi("facecam_split", cam, (1280, 720), cam_h=730)
    x, y, w, h = roi
    # dentro do retângulo da câmera e com a proporção do painel (1080 x 730)
    assert x >= 0.3 - 1e-6 and y >= 0.2 - 1e-6 and x + w <= 0.72 + 1e-6 and y + h <= 0.68 + 1e-6
    assert abs((w * 1280) / (h * 720) - 1080 / 730) < 0.01
    # retângulo da câmera em pé (webcam estreita): o painel largo corta em cima e embaixo
    tall = cover_roi("facecam_split", {"x": 0.65, "y": 0.44, "w": 0.108, "h": 0.139}, (1280, 720), cam_h=730)
    assert tall[2] == pytest.approx(0.108, abs=1e-3) and tall[3] < 0.139
    assert cover_roi("focus", cam, (1280, 720)) is None
    assert cover_roi("facecam_split", None, (1280, 720)) is None
    assert cover_roi("facecam_split", {"talking_head": True}, (1280, 720)) is None


def test_cover_window_segue_o_recorte_do_plano():
    x0, wf = cover_window("focus", [[0.0, 0.5]], 1.0, (1280, 720))
    assert wf == pytest.approx(720 / 1280) and x0 == pytest.approx(0.5 - wf / 2)
    x0, wf = cover_window("fill", [[0.0, 0.2], [10.0, 0.8]], 5.0, (1920, 1080))
    assert wf == pytest.approx(9 / 16 * 1080 / 1920) and x0 == pytest.approx(0.5 - wf / 2)
    assert cover_window("fill", [[0.0, 0.0]], 0.0, (1920, 1080))[0] == 0.0  # não sai do quadro
    assert cover_window("fit", None, 0.0, (1920, 1080)) == (0.0, 1.0)


# ----------------------------------------------------------------------------- critérios
def test_rosto_inteiro_de_frente_vale_mais_que_queixo_ou_perfil():
    inteiro = face_quality([face()], with_cam=True)
    assert inteiro > 0.8
    assert face_quality([face(cut_top=True)], with_cam=True) < 0.25  # só o queixo no painel
    assert face_quality([face(frontal=False)], with_cam=True) < inteiro - 0.2
    assert face_quality([face(w=0.1, h=0.12)], with_cam=True) < 0.4  # rosto pequeno longe
    assert face_quality([], with_cam=True) == 0.0
    assert face_quality([(0.3, 0.2, 0.4, 0.5)], with_cam=True) > 0.5  # caixa sem os pontos também serve


def test_nitidez_separa_parede_borrada_de_quadro_nitido():
    img = textured(1)
    assert sharpness(img) > 0.9
    assert sharpness(blurred(img)) < 0.2
    assert sharpness(np.full((H, W), 128, np.uint8)) == 0.0


def test_fusao_de_transicao_e_diferente_de_corte_seco_e_de_movimento():
    a, b = textured(1).astype(np.float32), textured(2).astype(np.float32)
    meio = (0.5 * a + 0.5 * b).astype(np.uint8)
    assert in_dissolve(a, meio, b)
    assert not in_dissolve(a, a.astype(np.uint8), b)  # corte seco: o quadro é igual a um dos lados
    assert not in_dissolve(a, a.astype(np.uint8), a)  # parado
    pan = textured(3, w=W + 40)
    assert not in_dissolve(pan[:, :W], pan[:, 20:W + 20], pan[:, 40:])  # câmera andando


# ----------------------------------------------------------------------------- escolha
def _clip(shots: list[tuple[str, int]]) -> tuple[list, list, list[float]]:
    """Monta quadros a 4 por segundo: ("preto"|"borrado"|"nitido"|"fusao", amostras)."""
    full, times = [], []
    seed = 10
    prev = None
    for kind, count in shots:
        for j in range(count):
            if kind == "preto":
                img = np.zeros((H, W), np.uint8)
                img[50:60, 90:110] = 230  # uma palavra da legenda sobre o preto
            elif kind == "borrado":
                img = blurred(textured(5))
            elif kind == "fusao":
                a = (j + 1) / (count + 1)  # fusão progressiva da tomada anterior para a próxima
                img = ((1 - a) * prev.astype(np.float32) + a * textured(seed).astype(np.float32)).astype(np.uint8)
            else:
                img = textured(seed)
            full.append(img)
            times.append(len(times) / COVER_FPS)
        if kind == "nitido":
            prev = full[-1]
            seed += 1
    return full, [bgr(f) for f in full], times


def test_capa_foge_do_preto_e_vai_para_o_rosto_nitido():
    full, views, times = _clip([("preto", 12), ("borrado", 12), ("nitido", 16)])
    rosto = {id(v): [face()] for v in views[24:]}
    t, notes = score_cover_frames(full, views, times, hint=1.0, faces=lambda img: rosto.get(id(img), []),
                                  with_cam=True)
    assert 6.0 <= t <= times[-1] - 0.4
    assert all(n["dark"] for n in notes[:12]) and not any(n["dark"] for n in notes[12:])


def test_capa_nao_cai_no_meio_da_fusao_nem_colada_na_troca_de_camera():
    # tomada A (com rosto) -> fusão -> tomada B (com rosto); o pico apontava para o meio da fusão
    full, views, times = _clip([("nitido", 16), ("fusao", 3), ("nitido", 16)])
    rosto = {id(v): [face()] for v in views}
    hint = times[17]
    t, notes = score_cover_frames(full, views, times, hint=hint, faces=lambda img: rosto.get(id(img), []),
                                  with_cam=True)
    assert notes[17]["transition"]
    assert not (times[15] <= t <= times[19])  # nem a fusão nem os quadros que encostam nela
    # corte seco entre duas tomadas: o pico em cima da troca não vira capa (1 quadro de diferença muda a tomada)
    full, views, times = _clip([("nitido", 16), ("nitido", 16)])
    t, notes = score_cover_frames(full, views, times, hint=times[16], faces=None)
    assert notes[16]["cut"] and notes[15]["cut"]
    assert t not in (times[15], times[16])


def test_capa_prefere_o_quadro_com_rosto_inteiro_ao_queixo():
    full, views, times = _clip([("nitido", 40)])
    faces = {}
    for i, v in enumerate(views):
        faces[id(v)] = [face(cut_top=True)] if i < 30 else [face()]
    # o pico está no trecho do queixo; o rosto inteiro aparece 3 s depois
    t, _ = score_cover_frames(full, views, times, hint=times[10], faces=lambda img: faces.get(id(img), []),
                              with_cam=True)
    assert t >= times[30]


def test_capa_respeita_pausas_cortadas_e_as_pontas():
    full, views, times = _clip([("nitido", 40)])
    keep = [[0.0, 3.0], [6.0, 10.0]]
    t, _ = score_cover_frames(full, views, times, hint=4.5, keep=keep, duration=10.0)
    assert any(a + 0.2 <= t <= b - 0.2 for a, b in keep) and 0.4 <= t <= 9.6
    # nada aproveitável (tudo preto): fica o instante pedido, como antes
    full, views, times = _clip([("preto", 20)])
    t, _ = score_cover_frames(full, views, times, hint=2.3, duration=5.0)
    assert t == 2.3


def test_sem_camera_e_sem_rosto_ainda_escolhe_quadro_nitido_perto_do_pico():
    full, views, times = _clip([("borrado", 20), ("nitido", 20)])
    t, _ = score_cover_frames(full, views, times, hint=4.0, faces=None)
    assert t >= 5.0  # o borrado perde para o nítido mesmo com o pico nele


# ----------------------------------------------------------------------------- vídeo de verdade (FFmpeg)
def test_best_cover_time_em_video_com_comeco_preto(tmp_path):
    src = tmp_path / "live.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=640x360:r=30:d=3",
                    "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)], check=True)
    notes: list = []
    t = best_cover_time(src, 0.0, 7.0, hint=1.0, layout="focus", keyframes=[[0.0, 0.5]], notes=notes)
    assert 3.2 <= t <= 6.6
    assert notes and all(n["dark"] for n in notes if n["t"] < 2.9)
    # trecho que começa depois do zero: o instante volta relativo ao começo do corte
    t2 = best_cover_time(src, 2.0, 7.0, hint=0.5, layout="fill")
    assert 1.2 <= t2 <= 4.6
    cam = {"x": 0.0, "y": 0.0, "w": 0.4, "h": 0.4}
    t3 = best_cover_time(src, 0.0, 7.0, hint=1.0, layout="facecam_split", facecam=cam, cam_h=730)
    assert 3.2 <= t3 <= 6.6


def test_best_cover_time_sem_arquivo_ou_curto_devolve_o_pico(tmp_path):
    assert best_cover_time(tmp_path / "nao-existe.mp4", 0.0, 30.0, hint=4.2) == 4.2
    assert best_cover_time(tmp_path / "nao-existe.mp4", 0.0, 1.0, hint=0.5) == 0.5
    assert best_cover_time(tmp_path / "nao-existe.mp4", 0.0, 30.0, hint=99.0) == 29.8  # dentro do corte
