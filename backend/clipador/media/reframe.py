"""Enquadramento vertical: analisa o trecho, escolhe o layout e calcula o caminho do recorte.

Layouts (saida 1080x1920):
- fill           : gameplay ocupa a tela toda; recorte 9:16 acompanha a acao.
- focus          : recorte 1:1 centralizado na acao, sobre fundo desfocado (mantem ~56% da largura em 16:9).
- wide           : recorte 4:3 sobre fundo desfocado (mantem 75% da largura).
- fit            : quadro inteiro sobre fundo desfocado (nada do HUD e perdido). Usado tambem para gravacao de tela.
- facecam_split  : webcam em cima, gameplay embaixo.
- interview      : recorte 9:16 seguindo o rosto de quem fala.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..config import get_settings
from .ffmpeg import CREATE_NO_WINDOW, MediaInfo

Box = tuple[float, float, float, float]

OUT_W, OUT_H = 1080, 1920
PW, PH = 240, 135
PASS_FPS = 5

LAYOUTS = {
    "fill": "Tela cheia (segue a ação)",
    "focus": "Foco 1:1 com fundo desfocado",
    "wide": "Amplo 4:3 com fundo desfocado",
    "fit": "Quadro inteiro com fundo desfocado",
    "facecam_split": "Facecam em cima + gameplay",
    "interview": "Entrevista (segue o rosto)",
}
# proporcao (largura/altura) da janela recortada do video original em cada layout
LAYOUT_ASPECT = {"fill": 9 / 16, "focus": 1.0, "wide": 4 / 3, "interview": 9 / 16}
# altura da faixa da camera no layout dividido. Nos cortes de live observados (Cortes do Gaules, Cellbit Lives,
# LOUD Coringa, clipes de CaseOh/Jynxzi) a faixa ocupa de 29% a 50% da altura, com mediana perto de 40%.
SPLIT_CAM_H = 768
SPLIT_CAM_MIN, SPLIT_CAM_MAX = 520, 960


def split_cam_h(plan: dict | None) -> int:
    """Altura da faixa da camera deste corte (par, dentro dos limites)."""
    raw = ((plan or {}).get("split") or {}).get("cam_h", SPLIT_CAM_H)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = SPLIT_CAM_H
    return max(SPLIT_CAM_MIN, min(SPLIT_CAM_MAX, value)) // 2 * 2


@dataclass
class Framing:
    layout: str
    reason: str
    keyframes: list[tuple[float, float]]  # (tempo relativo ao corte, centro x normalizado 0..1)
    coverage: dict[str, float]
    hud_outside: dict[str, float]
    # trechos (relativos ao corte) mostrados em quadro inteiro com fundo desfocado no meio de outro layout: planos
    # abertos de um programa de cameras, ou cenas sem a webcam (vinheta, arte) no layout camera + jogo
    full_frame: list[tuple[float, float]] = field(default_factory=list)
    # caminho do rosto (entrevista/podcast) ja calculado pela analise, para nao detectar os rostos de novo
    face_keyframes: list[tuple[float, float]] | None = None

    def to_dict(self) -> dict:
        return {"layout": self.layout, "reason": self.reason,
                "keyframes": [[round(t, 2), round(x, 4)] for t, x in self.keyframes],
                "coverage": {k: round(v, 3) for k, v in self.coverage.items()},
                "hud_outside": {k: round(v, 3) for k, v in self.hud_outside.items()}}

    def full_frame_plan(self) -> dict | None:
        """Bloco "full_frame" do plano: so vale para o layout em que foi calculado."""
        if not self.full_frame:
            return None
        return {"layout": self.layout, "windows": [[round(a, 2), round(b, 2)] for a, b in self.full_frame]}


def _read_frames(src: Path, start: float, end: float) -> np.ndarray:
    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-ss", f"{start:.3f}", "-t", f"{max(0.5, end - start):.3f}", "-i", str(src), "-an",
           "-vf", f"fps={PASS_FPS},scale={PW}:{PH}:flags=area,format=gray", "-f", "rawvideo", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=CREATE_NO_WINDOW)
    n = len(proc.stdout) // (PW * PH)
    if n == 0:
        return np.zeros((0, PH, PW), dtype=np.uint8)
    return np.frombuffer(proc.stdout[:n * PW * PH], dtype=np.uint8).reshape(n, PH, PW)


def window_fraction(aspect: float, info: MediaInfo) -> float:
    """Fracao da largura do video original coberta por uma janela com a proporcao dada."""
    w, h = info.display_size
    if not w or not h:
        return 1.0
    return min(1.0, aspect * h / w)


# troca de cena (cena do OBS, replay, tela de carregamento): diferenca media entre quadros vizinhos, em tons de cinza,
# muito acima da vizinhanca. Mesmo criterio de analysis._detect_cuts, aplicado aos quadros desta passada.
CUT_MIN_DIFF = 22.0
CUT_RATIO = 3.0
MIN_SHOT = 3  # amostras (0,6 s): tomada mais curta que isso nao reinicia a camera
CUT_HOLD = 0.05  # a camera segura a posicao da tomada anterior ate 0,05 s antes do quadro novo e salta


def detect_shot_starts(frame_change: np.ndarray) -> list[int]:
    """Indices (das diferencas entre quadros) onde comeca uma nova tomada.

    Ideia do AutoClip (github.com/artbyjazi/autoclip, MIT): o caminho do recorte nunca interpola atravessando um
    corte de cena. Deslizar a camera durante a troca de cena e o sinal mais obvio de enquadramento automatico.
    """
    n = len(frame_change)
    starts: list[int] = []
    for i in range(n):
        m = float(frame_change[i])
        if m < CUT_MIN_DIFF:
            continue
        neigh = np.concatenate([frame_change[max(0, i - 6):i], frame_change[i + 1:i + 7]])
        if len(neigh) and m > CUT_RATIO * (float(np.median(neigh)) + 1.0):
            if i >= MIN_SHOT and (not starts or i - starts[-1] >= MIN_SHOT) and n - i >= MIN_SHOT:
                starts.append(i)
    return starts


def _shots(n: int, starts: list[int]) -> list[tuple[int, int]]:
    edges = [0] + [s for s in starts if 0 < s < n] + [n]
    return [(a, b) for a, b in zip(edges, edges[1:]) if b > a]


def _smooth_shots(x: np.ndarray, shots: list[tuple[int, int]]) -> np.ndarray:
    """Suavizacao (Hanning de 2 s) feita dentro de cada tomada: nada vaza de um lado do corte para o outro."""
    k = np.hanning(PASS_FPS * 2 + 1)
    k /= k.sum()
    out = np.empty_like(x, dtype=np.float64)
    for a, b in shots:
        seg = x[a:b].astype(np.float64)
        out[a:b] = np.convolve(np.pad(seg, (len(k) // 2, len(k) // 2), mode="edge"), k, mode="valid")
    return out


def _camera_path(target: np.ndarray, confidence: np.ndarray, win: float,
                 shot_starts: list[int] | None = None) -> np.ndarray:
    """Camera virtual: so se move quando a acao sai da zona morta, com velocidade limitada.

    Em cada troca de cena a camera recomeca na posicao da acao da nova tomada (salto seco), em vez de deslizar.
    """
    n = len(target)
    shots = _shots(n, shot_starts or [])
    if len(shots) > 1:
        lo, hi = win / 2, 1 - win / 2
        if hi <= lo:
            return np.full(n, 0.5)
        out = np.empty(n, dtype=np.float64)
        for a, b in shots:
            out[a:b] = _camera_path(target[a:b], confidence[a:b], win)
        return out
    n = len(target)
    cam = np.empty(n, dtype=np.float64)
    lo, hi = win / 2, 1 - win / 2
    if hi <= lo:
        return np.full(n, 0.5)
    pos = float(np.clip(np.average(target[:max(1, PASS_FPS * 2)],
                                   weights=confidence[:max(1, PASS_FPS * 2)] + 1e-6), lo, hi))
    dead = win * 0.16
    max_step = 0.22 / PASS_FPS  # no maximo 22% da largura por segundo
    for i in range(n):
        if confidence[i] > 0.25:
            delta = target[i] - pos
            if abs(delta) > dead:
                goal = target[i] - np.sign(delta) * dead * 0.4
                step = np.clip((goal - pos) * 0.22, -max_step, max_step)
                pos = float(np.clip(pos + step, lo, hi))
        cam[i] = pos
    # suaviza para nao tremer
    k = np.hanning(PASS_FPS * 2 + 1)
    k /= k.sum()
    padded = np.pad(cam, (len(k) // 2, len(k) // 2), mode="edge")
    return np.clip(np.convolve(padded, k, mode="valid"), lo, hi)


def _simplify(times: np.ndarray, values: np.ndarray, tol: float) -> list[tuple[float, float]]:
    """Ramer-Douglas-Peucker: poucos pontos-chave para a expressao do FFmpeg ficar curta."""
    if len(times) == 0:
        return [(0.0, 0.5)]
    if len(times) <= 2:
        return [(float(t), float(v)) for t, v in zip(times, values)]
    keep = np.zeros(len(times), dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, len(times) - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        seg_t = times[a + 1:b]
        interp = values[a] + (values[b] - values[a]) * (seg_t - times[a]) / max(1e-9, times[b] - times[a])
        err = np.abs(values[a + 1:b] - interp)
        idx = int(np.argmax(err))
        if err[idx] > tol:
            mid = a + 1 + idx
            keep[mid] = True
            stack += [(a, mid), (mid, b)]
    return [(float(t), float(v)) for t, v in zip(times[keep], values[keep])]


def analyze_framing(
    src: Path,
    info: MediaInfo,
    start: float,
    end: float,
    *,
    facecam: dict | None = None,
    preferred: str = "auto",
    profile_key: str = "",
    split_cam_h: int = SPLIT_CAM_H,
) -> Framing:
    """Decide o layout e o caminho da camera para o trecho [start, end] do video original.

    `split_cam_h`: altura (px) da faixa da camera no layout camera + jogo, que define a largura da janela do jogo.
    """
    w, h = info.display_size
    aspect = (w / h) if h else 16 / 9
    talking_head = bool(facecam and facecam.get("talking_head"))
    if facecam and not all(k in facecam for k in ("x", "y", "w", "h")):
        facecam = None  # so um retangulo completo serve como facecam
    cam_note = ""
    if facecam and preferred not in LAYOUTS:
        problem = facecam_problem(facecam, info, split_cam_h)
        if problem:
            # retangulo detectado (de uma analise antiga, por exemplo) que nao e webcam ou nao aguenta a ampliacao:
            # sem camera + jogo; as pessoas da imagem sao o conteudo
            cam_note, facecam, talking_head = problem, None, True
    frames = _read_frames(src, start, end)
    n = len(frames)

    if n < 3:
        layout = preferred if preferred in LAYOUTS else ("fill" if aspect <= 1.0 else "focus")
        return Framing(layout, "Trecho curto demais para análise; usando o layout padrão.", [(0.0, 0.5)], {}, {})

    f = frames.astype(np.int16)
    diff = np.abs(np.diff(f, axis=0)).astype(np.float32)  # [n-1, PH, PW]
    shot_starts = detect_shot_starts(diff.mean(axis=(1, 2)))
    shots = _shots(n - 1, shot_starts)
    if facecam:
        # a webcam se mexe o tempo todo; nao deixa ela puxar a camera do gameplay
        x0, x1 = int(facecam["x"] * PW), int((facecam["x"] + facecam["w"]) * PW)
        y0, y1 = int(facecam["y"] * PH), int((facecam["y"] + facecam["h"]) * PH)
        diff[:, y0:y1, x0:x1] = 0
    col = diff.mean(axis=1)  # [n-1, PW]
    # remove o movimento global (camera do jogo girando) para destacar o que se move de forma localizada
    col_local = np.clip(col - np.median(col, axis=1, keepdims=True), 0, None)
    energy = col_local.sum(axis=1)
    xs = (np.arange(PW) + 0.5) / PW
    weights = col_local ** 2
    wsum = weights.sum(axis=1)
    target = np.where(wsum > 1e-6, (weights * xs).sum(axis=1) / np.maximum(wsum, 1e-6), 0.5)
    total = col.sum(axis=1) + 1e-6
    confidence = np.clip(energy / total * 2.0, 0, 1) * (total > 0.4 * PW * 0.5)
    # no quadro da troca de cena a "acao" e a tela inteira mudando: nao serve de alvo
    confidence[shot_starts] = 0.0
    # suaviza o alvo (dentro de cada tomada)
    target_s = _smooth_shots(target, shots)
    times = (np.arange(n - 1) + 1) / PASS_FPS

    coverage: dict[str, float] = {}
    paths: dict[str, np.ndarray] = {}
    for name, a in LAYOUT_ASPECT.items():
        win = window_fraction(a, info)
        path = _camera_path(target_s, confidence, win, shot_starts)
        paths[name] = path
        # quanto da atividade localizada fica dentro da janela
        left = np.clip(((path - win / 2) * PW).astype(int), 0, PW - 1)
        right = np.clip(((path + win / 2) * PW).astype(int), 1, PW)
        inside = sum(float(col_local[i, left[i]:right[i]].sum()) for i in range(n - 1))
        coverage[name] = inside / float(col_local.sum() + 1e-6) if col_local.sum() > 1e-3 else win

    # HUD estatico: nitido na media dos quadros e sem movimento
    mean_frame = frames.mean(axis=0).astype(np.float32)
    gx = np.abs(np.diff(mean_frame, axis=1, prepend=mean_frame[:, :1]))
    gy = np.abs(np.diff(mean_frame, axis=0, prepend=mean_frame[:1, :]))
    edges = gx + gy
    motion_map = diff.mean(axis=0)
    static = edges * (motion_map < np.percentile(motion_map, 60) + 0.5)
    static[edges < 18] = 0
    hud_cols = static.sum(axis=0)
    hud_total = float(hud_cols.sum())
    hud_outside: dict[str, float] = {}
    for name, a in LAYOUT_ASPECT.items():
        win = window_fraction(a, info)
        c = float(np.mean(paths[name]))
        l, r = int(max(0, (c - win / 2) * PW)), int(min(PW, (c + win / 2) * PW))
        hud_outside[name] = 1 - float(hud_cols[l:r].sum()) / hud_total if hud_total > 1 else 0.0
    hud_strength = hud_total / (PW * PH)  # quanta interface fixa existe na tela

    concentrated = float(np.mean(confidence)) > 0.3
    shot_times = [float(times[i]) for i in shot_starts]
    people: dict | None = None
    if aspect > 0.8 and ((talking_head and preferred not in LAYOUTS) or preferred == "interview"):
        people = people_shots(src, start, end, shot_times)

    def pick() -> tuple[str, str]:
        if preferred in LAYOUTS:
            return preferred, "Layout definido manualmente."
        if talking_head and aspect > 0.8:
            if people is not None and people["close"] <= 1.5:
                return "fit", (cam_note + "Programa de câmeras em plano aberto (várias pessoas ou cena sem rosto em "
                               "close): quadro inteiro com fundo desfocado, sem cortar ninguém.")
            if people is not None and people["windows"]:
                return "interview", (cam_note + "Programa de câmeras (podcast/estúdio): nos closes o recorte vertical "
                                     "segue o rosto; nos planos abertos aparece o quadro inteiro com fundo desfocado.")
            return "interview", cam_note + "Vídeo de câmera/entrevista: o recorte vertical segue o rosto de quem fala."
        if facecam:
            return "facecam_split", _split_reason(facecam)
        if aspect <= 0.8:
            return "fill", "O vídeo original já é vertical."
        if profile_key == "tutorial" and hud_strength > 0.6 and hud_outside["wide"] > 0.35:
            return "fit", "Dica/tutorial com interface importante nas bordas: quadro inteiro preservado."
        if concentrated and coverage["fill"] >= 0.58:
            return "fill", (f"A ação fica concentrada ({coverage['fill']:.0%} dentro do recorte vertical); "
                            "a câmera acompanha o movimento.")
        if hud_strength > 0.6 and hud_outside["focus"] > 0.45 and hud_outside["wide"] < 0.30:
            return "wide", "Há interface fixa relevante fora do recorte central; layout amplo preserva o HUD."
        if hud_strength > 1.2 and hud_outside["wide"] > 0.45:
            return "fit", "Muita interface nas bordas: o recorte vertical esconderia informação, então o quadro inteiro é mantido."
        if not concentrated or coverage["focus"] >= 0.5:
            return "focus", "Ação espalhada pela tela: recorte 1:1 centralizado mantém mira e contexto."
        return "wide", "A ação se espalha muito na horizontal; layout amplo evita cortar a jogada."

    layout, reason = pick()
    path_key = layout if layout in LAYOUT_ASPECT else ("fill" if layout == "facecam_split" else "focus")
    if layout == "facecam_split":
        # o gameplay do layout dividido usa uma janela mais larga (1080 x o que sobra abaixo da camera)
        cam_h = max(SPLIT_CAM_MIN, min(SPLIT_CAM_MAX, int(split_cam_h)))
        win = window_fraction(OUT_W / (OUT_H - cam_h), info)
        path = _camera_path(target_s, confidence, win, shot_starts)
        bounds = outside_rect(win, facecam) if facecam else None
        if bounds is not None:
            # a camera ja aparece inteira em cima: a janela do jogo fica do lado dela, sem mostrar a webcam de novo
            path = np.clip(path, bounds[0], bounds[1])
        elif facecam:
            reason += " A câmera fica no meio do quadro: parte dela pode aparecer também na área do jogo."
    elif layout == "fit":
        path = np.full(n - 1, 0.5)
    else:
        path = paths[path_key]
    keyframes = shot_keyframes(times, path, shots)
    if keyframes[0][0] > 0:
        keyframes.insert(0, (0.0, keyframes[0][1]))
    if len(shots) > 1:
        reason += f" A câmera recomeça a cada troca de cena ({len(shots) - 1} no trecho), sem deslizar entre elas."
    full: list[tuple[float, float]] = []
    face_kf: list[tuple[float, float]] | None = None
    if layout == "interview" and people is not None:
        full = [] if preferred in LAYOUTS else people["windows"]
        face_kf = people["keyframes"]
    elif layout == "facecam_split" and facecam and preferred not in LAYOUTS and len(shots) > 1:
        full = cam_absent_windows(src, start, end, facecam, shot_times)
        if full:
            reason += (f" Em {len(full)} cena(s) sem a câmera (vinheta, arte, troca de cena) o corte mostra o quadro "
                       "inteiro.")
    return Framing(layout, reason, keyframes, coverage, hud_outside, full_frame=full, face_keyframes=face_kf)


# ----------------------------------------------------------------------------- camera + jogo: o retangulo serve?
# Ampliacao maxima da webcam no layout dividido: acima disso a faixa de cima vira um borrao (um rosto de plano
# aberto de 139x100 px esticado para 1080x730 e 7,8x). Webcam comum numa gravacao de 720p fica entre 3x e 4x.
MAX_CAM_UPSCALE = 4.5


def cam_upscale(rect: dict, info: MediaInfo, cam_h: int = SPLIT_CAM_H) -> float:
    """Quanto o retangulo da camera e ampliado para encher a faixa de cima (1080 x cam_h)."""
    sw, sh = info.display_size
    rw, rh = float(rect.get("w", 0)) * sw, float(rect.get("h", 0)) * sh
    if rw < 1 or rh < 1:
        return float("inf")
    return max(OUT_W / rw, cam_h / rh)


def facecam_problem(facecam: dict, info: MediaInfo, cam_h: int = SPLIT_CAM_H) -> str:
    """Motivo para nao usar um retangulo de camera detectado automaticamente ("" = serve). Camera marcada a mao no
    video ou no projeto sempre vale: quem marcou sabe onde ela esta."""
    if facecam.get("manual") or facecam.get("project"):
        return ""
    from .analysis import centered_box

    if centered_box(facecam):
        return "A área detectada como câmera fica no meio do quadro: é a própria cena, não uma webcam. "
    x, w = float(facecam.get("x", 0)), float(facecam.get("w", 0))
    if abs(x + w / 2 - 0.5) < 0.12 and x > 0.05 and x + w < 0.95:
        # webcam sobreposta fica num canto ou encostada na lateral; no meio da largura e a cabeca de quem esta em
        # cena (painel, entrevista, telejornal), e ampliar so ela mostra um rosto borrado ou so o cabelo
        return "A área detectada como câmera fica no meio da largura do quadro: é a pessoa em cena, não uma webcam. "
    up = cam_upscale(facecam, info, cam_h)
    if up > MAX_CAM_UPSCALE:
        return (f"A área detectada como câmera é pequena demais para a faixa de cima (ampliaria {up:.1f}x e ficaria "
                "borrada). ")
    return ""


# ----------------------------------------------------------------------------- rostos ao longo do corte
FACE_FPS = 2
FACE_W, FACE_H = 480, 270
CLOSE_FACE_W = 0.11  # rosto principal com pelo menos essa fracao da largura = close (o recorte 9:16 mostra bem)
MIN_FULL_WINDOW = 0.8  # trecho de quadro inteiro mais curto que isso vira close (nao pisca)


def face_samples(src: Path, start: float, end: float, fps: int = FACE_FPS) -> list[list[Box]]:
    """Rostos (caixas normalizadas) em quadros a `fps` por segundo do trecho; a amostra i fica em i / fps s."""
    from .analysis import FaceDetector

    detector = FaceDetector(score=0.7)
    if not detector.ok:
        return []
    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-ss", f"{start:.3f}", "-t", f"{max(0.5, end - start):.3f}", "-i", str(src), "-an",
           "-vf", f"fps={fps},scale={FACE_W}:{FACE_H}:flags=area,format=bgr24", "-f", "rawvideo", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    size = FACE_W * FACE_H * 3
    out: list[list[Box]] = []
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            img = np.frombuffer(buf, dtype=np.uint8).reshape(FACE_H, FACE_W, 3)
            out.append(detector.detect(img))
    finally:
        proc.stdout.close()
        proc.wait()
    return out


def _shot_spans(duration: float, shot_times: list[float]) -> list[tuple[float, float]]:
    edges = [0.0] + [t for t in shot_times if 0.0 < t < duration] + [duration]
    return [(a, b) for a, b in zip(edges, edges[1:]) if b - a > 1e-3]


def is_close(faces: list[Box]) -> bool:
    """Close de uma pessoa: um rosto grande e nenhum outro do mesmo porte (dois lado a lado nao cabem em 9:16)."""
    if not faces:
        return False
    main = max(faces, key=lambda b: b[2] * b[3])
    if main[2] < CLOSE_FACE_W:
        return False
    return not any(f is not main and f[2] >= 0.6 * main[2] for f in faces)


def _merge_spans(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in spans:
        if out and abs(out[-1][1] - a) < 1e-3:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def people_shots(src: Path, start: float, end: float, shot_times: list[float],
                 samples: list[list[Box]] | None = None, fps: int = FACE_FPS) -> dict:
    """Programa de cameras (podcast, estudio): separa as tomadas em close (recorte 9:16 no rosto) e plano aberto ou
    sem rosto (quadro inteiro com fundo desfocado, sem cortar ninguem da mesa).

    Devolve {"close": segundos em close, "windows": [(a, b)] em quadro inteiro, "keyframes": [(t, x)] do rosto,
    que salta junto com a troca de camera em vez de deslizar}. Tempos relativos ao corte."""
    duration = max(0.0, end - start)
    if samples is None:
        samples = face_samples(src, start, end, fps)
    spans = _shot_spans(duration, shot_times)
    kinds: list[bool] = []
    centers: list[float | None] = []
    for a, b in spans:
        idx = [i for i in range(len(samples)) if a <= i / fps < b]
        if not idx:  # tomada mais curta que o intervalo das amostras: segue a anterior
            kinds.append(kinds[-1] if kinds else False)
            centers.append(None)
            continue
        close = [i for i in idx if is_close(samples[i])]
        kinds.append(len(close) >= 0.5 * len(idx))
        mains = [max(samples[i], key=lambda f: f[2] * f[3]) for i in close]
        centers.append(float(np.median([f[0] + f[2] / 2 for f in mains])) if mains else None)
    windows = _merge_spans([span for span, close in zip(spans, kinds) if not close])
    windows = [(a, b) for a, b in windows if b - a >= MIN_FULL_WINDOW]
    close_s = duration - sum(b - a for a, b in windows)
    # caminho do rosto: dentro de cada close segue o rosto (suave); na troca de camera salta
    keyframes: list[tuple[float, float]] = []
    fallback = next((c for c in centers if c is not None), 0.5)
    for (a, b), close, center in zip(spans, kinds, centers):
        last = center if center is not None else fallback
        pts: list[tuple[float, float]] = []
        for i in (i for i in range(len(samples)) if a <= i / fps < b):
            if close and samples[i]:
                main = max(samples[i], key=lambda f: f[2] * f[3])
                last = 0.7 * last + 0.3 * (main[0] + main[2] / 2)
            pts.append((i / fps, last))
        if not pts or pts[0][0] > a + 1e-3:
            pts.insert(0, (a, pts[0][1] if pts else last))
        if keyframes and abs(pts[0][1] - keyframes[-1][1]) > 1e-4 and a - CUT_HOLD > keyframes[-1][0] + 0.02:
            keyframes.append((a - CUT_HOLD, keyframes[-1][1]))
        keyframes += pts
        if center is not None:
            fallback = center
    return {"close": round(close_s, 2), "windows": windows, "keyframes": keyframes or [(0.0, 0.5)]}


def cam_absent_windows(src: Path, start: float, end: float, cam: dict, shot_times: list[float],
                       samples: list[list[Box]] | None = None, fps: int = FACE_FPS) -> list[tuple[float, float]]:
    """Camera + jogo: tomadas (entre trocas de cena) sem rosto nenhum dentro do retangulo da camera, enquanto em
    outras tomadas do mesmo corte ha. E a vinheta, a arte ou outra cena da live: em vez de ampliar um pedaco dela
    na faixa de cima, o corte mostra o quadro inteiro."""
    duration = max(0.0, end - start)
    spans = _shot_spans(duration, shot_times)
    if len(spans) < 2:
        return []
    if samples is None:
        samples = face_samples(src, start, end, fps)
    if not samples:
        return []
    x0, y0 = float(cam["x"]), float(cam["y"])
    x1, y1 = x0 + float(cam["w"]), y0 + float(cam["h"])

    def in_cam(f: Box) -> bool:
        cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
        return x0 <= cx <= x1 and y0 <= cy <= y1

    state: list[bool | None] = []  # True = rosto na camera; False = nenhum; None = amostras de menos
    for a, b in spans:
        idx = [i for i in range(len(samples)) if a <= i / fps < b]
        state.append(None if len(idx) < 2 else any(in_cam(f) for i in idx for f in samples[i]))
    if not any(st is True for st in state):
        return []  # ninguem na camera o corte inteiro (ou o rosto nao e detectavel): mantem o layout
    out = _merge_spans([span for span, st in zip(spans, state) if st is False])
    return [(a, b) for a, b in out if b - a >= MIN_FULL_WINDOW]


# Camera + jogo imposto pelo perfil do jogo (GTA VI): se o rosto aparece dentro do retangulo marcado em menos que
# isso das amostras do corte, o streamer trocou de cena (intervalo, mapa em tela cheia, camera grande em outro
# lugar) e o corte sairia torto (um pedaco do mapa ampliado em cima).
CAM_FACE_MIN_SHARE = 0.35


def cam_face_share(src: Path, start: float, end: float, cam: dict, samples: list[list[Box]] | None = None,
                   fps: int = 1) -> dict | None:
    """Em quantas amostras do corte ha rosto dentro do retangulo da camera. Devolve {"share": 0..1, "elsewhere":
    amostras com rosto so fora do retangulo, "n": amostras}; None se o detector nao estiver disponivel."""
    if samples is None:
        samples = face_samples(src, start, end, fps)
    if not samples:
        return None
    x0, y0 = float(cam["x"]), float(cam["y"])
    x1, y1 = x0 + float(cam["w"]), y0 + float(cam["h"])

    def in_cam(f: Box) -> bool:
        cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
        return x0 <= cx <= x1 and y0 <= cy <= y1

    inside = sum(1 for faces in samples if any(in_cam(f) for f in faces))
    elsewhere = sum(1 for faces in samples if faces and not any(in_cam(f) for f in faces))
    return {"share": inside / len(samples), "elsewhere": elsewhere, "n": len(samples)}


def cam_scene_changed(stats: dict | None) -> bool:
    """O rosto quase nunca esta na camera marcada, mas aparece em outro lugar do quadro (ou nunca aparece em
    corte algum ja e outra conversa: avatar, camera sem rosto reconhecivel - ai o layout fica)."""
    if not stats or not stats.get("n"):
        return False
    return stats["share"] < CAM_FACE_MIN_SHARE and (stats["elsewhere"] > 0 or stats["share"] > 0)


def _split_reason(facecam: dict) -> str:
    if facecam.get("manual"):
        return "Câmera marcada neste vídeo: rosto em cima e gameplay embaixo."
    if facecam.get("project"):
        return "Câmera marcada no projeto: rosto em cima e gameplay embaixo."
    return "Facecam detectada: rosto em cima e gameplay embaixo."


def outside_rect(win: float, rect: dict) -> tuple[float, float] | None:
    """Faixa de centros (0..1) em que uma janela de largura `win` (fracao da largura) fica toda fora das colunas do
    retangulo. Escolhe o lado com mais espaco livre; None se a janela nao cabe em nenhum dos lados."""
    x0 = max(0.0, float(rect.get("x", 0.0)))
    x1 = min(1.0, x0 + float(rect.get("w", 0.0)))
    left, right = x0, 1.0 - x1
    options = []
    if left >= win:
        options.append((left, (win / 2, x0 - win / 2)))
    if right >= win:
        options.append((right, (x1 + win / 2, 1.0 - win / 2)))
    if not options:
        return None
    return max(options)[1]


def shot_keyframes(times: np.ndarray, path: np.ndarray, shots: list[tuple[int, int]],
                   tol: float = 0.012) -> list[tuple[float, float]]:
    """Pontos-chave por tomada. Na troca de cena a posicao anterior e mantida ate CUT_HOLD antes do primeiro quadro
    da tomada nova, e dali salta: o renderizador interpola linearmente, entao sem esse ponto a camera deslizaria."""
    out: list[tuple[float, float]] = []
    for a, b in shots:
        pts = _simplify(times[a:b], path[a:b], tol)
        if out and pts:
            hold = pts[0][0] - CUT_HOLD
            if hold > out[-1][0] + 0.02 and abs(pts[0][1] - out[-1][1]) > 1e-4:
                out.append((hold, out[-1][1]))
        out += pts
    return out or [(0.0, 0.5)]


def detect_face_path(src: Path, start: float, end: float) -> list[tuple[float, float]]:
    """Para entrevistas: centro horizontal do maior rosto ao longo do trecho."""
    from .analysis import FaceDetector

    detector = FaceDetector(score=0.7)
    fw_, fh_ = 480, 270
    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src), "-an",
           "-vf", f"fps=2,scale={fw_}:{fh_}:flags=area,format=bgr24", "-f", "rawvideo", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=CREATE_NO_WINDOW)
    size = fw_ * fh_ * 3
    n = len(proc.stdout) // size
    raw: list[float | None] = []
    last: float | None = None
    for i in range(n):
        img = np.frombuffer(proc.stdout[i * size:(i + 1) * size], dtype=np.uint8).reshape(fh_, fw_, 3)
        faces = detector.detect(img)
        if faces:
            x, _, w, _ = max(faces, key=lambda b: b[2] * b[3])
            center = x + w / 2
            # a suavizacao parte da primeira deteccao (partindo do centro, todo corte abria deslizando ate o rosto)
            last = center if last is None else 0.7 * last + 0.3 * center
        raw.append(last)
    # amostras antes do primeiro rosto repetem a posicao dele; sem rosto nenhum, o recorte fica no centro
    first = next((v for v in raw if v is not None), 0.5)
    return [(i / 2, first if v is None else v) for i, v in enumerate(raw)] or [(0.0, 0.5)]
