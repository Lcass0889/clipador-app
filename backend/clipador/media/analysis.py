"""Analise de sinais do video inteiro: energia do audio, movimento, cortes de cena e facecam.

Um unico passe de decodificacao do FFmpeg alimenta audio (PCM 16 kHz) e video (160x90 cinza, 4 qps).
O resultado e um conjunto de curvas alinhadas em 4 amostras por segundo, usadas para achar momentos
fortes mesmo quando ninguem esta falando.
"""

from __future__ import annotations

import subprocess
import threading
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..config import get_settings
from .ffmpeg import CREATE_NO_WINDOW, Cancelled, FFmpegError, MediaInfo, extract_frame

RATE = 4  # amostras por segundo das curvas
AW, AH = 160, 90
BANDS = 32
AUDIO_SR = 16000


@dataclass
class Signals:
    rate: int
    rms_db: np.ndarray  # volume por janela (dBFS)
    motion: np.ndarray  # diferenca media entre quadros (0..255)
    cols: np.ndarray  # [T, BANDS] atividade por faixa horizontal
    brightness: np.ndarray
    cuts: np.ndarray  # tempos (s) de cortes de cena

    def save(self, path: Path) -> None:
        np.savez_compressed(path, rate=self.rate, rms_db=self.rms_db, motion=self.motion, cols=self.cols,
                            brightness=self.brightness, cuts=self.cuts)

    @classmethod
    def load(cls, path: Path) -> Signals:
        z = np.load(path)
        return cls(rate=int(z["rate"]), rms_db=z["rms_db"], motion=z["motion"], cols=z["cols"],
                   brightness=z["brightness"], cuts=z["cuts"])

    @property
    def duration(self) -> float:
        return len(self.motion) / self.rate


def analyze_signals(
    src: Path,
    info: MediaInfo,
    workdir: Path,
    *,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> Signals:
    workdir.mkdir(parents=True, exist_ok=True)
    audio_raw = workdir / "analysis_audio.s16le"
    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
           "-hwaccel", "auto", "-i", str(src)]
    if info.has_audio:
        cmd += ["-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(AUDIO_SR), "-f", "s16le", str(audio_raw)]
    cmd += ["-map", "0:v:0", "-an", "-vf", f"fps={RATE},scale={AW}:{AH}:flags=area,format=gray",
            "-f", "rawvideo", "pipe:1"]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=CREATE_NO_WINDOW)
    err_chunks: list[bytes] = []

    def _drain() -> None:
        assert proc.stderr is not None
        for chunk in iter(lambda: proc.stderr.read(4096), b""):
            err_chunks.append(chunk)

    threading.Thread(target=_drain, daemon=True).start()

    frame_bytes = AW * AH
    expected = max(1, int(info.duration * RATE))
    motion: list[float] = []
    cols: list[np.ndarray] = []
    bright: list[float] = []
    prev: np.ndarray | None = None
    band_w = AW // BANDS
    n = 0
    assert proc.stdout is not None
    try:
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape(AH, AW).astype(np.int16)
            if prev is None:
                motion.append(0.0)
                cols.append(np.zeros(BANDS, dtype=np.float32))
            else:
                diff = np.abs(frame - prev)
                motion.append(float(diff.mean()))
                cols.append(diff.reshape(AH, BANDS, band_w).mean(axis=(0, 2)).astype(np.float32))
            bright.append(float(frame.mean()))
            prev = frame
            n += 1
            if n % 40 == 0:
                if is_cancelled and is_cancelled():
                    raise Cancelled()
                if on_progress:
                    on_progress(min(0.99, n / expected))
    except Cancelled:
        proc.kill()
        proc.wait()
        raise
    proc.wait()
    if proc.returncode != 0 and n == 0:
        raise FFmpegError("não foi possível decodificar o vídeo para análise.",
                          b"".join(err_chunks).decode("utf-8", "replace")[-2000:])

    motion_a = np.asarray(motion, dtype=np.float32)
    cols_a = np.stack(cols) if cols else np.zeros((0, BANDS), dtype=np.float32)
    bright_a = np.asarray(bright, dtype=np.float32)
    rms = _audio_rms(audio_raw, len(motion_a)) if info.has_audio else np.full(len(motion_a), -90.0, np.float32)
    audio_raw.unlink(missing_ok=True)
    return Signals(rate=RATE, rms_db=rms, motion=motion_a, cols=cols_a, brightness=bright_a,
                   cuts=_detect_cuts(motion_a))


def _audio_rms(raw: Path, n_frames: int) -> np.ndarray:
    hop = AUDIO_SR // RATE
    out = np.full(n_frames, -90.0, dtype=np.float32)
    if not raw.exists():
        return out
    data = np.memmap(raw, dtype=np.int16, mode="r")
    total = len(data) // hop
    block = 4000  # janelas por bloco
    for i in range(0, min(total, n_frames), block):
        j = min(i + block, total, n_frames)
        chunk = np.asarray(data[i * hop:j * hop], dtype=np.float32).reshape(j - i, hop) / 32768.0
        rms = np.sqrt((chunk ** 2).mean(axis=1) + 1e-12)
        out[i:j] = 20 * np.log10(rms + 1e-9)
    del data
    return out


def _detect_cuts(motion: np.ndarray) -> np.ndarray:
    """Corte de cena = salto isolado de diferenca entre quadros, muito acima da vizinhanca."""
    if len(motion) < 5:
        return np.zeros(0, dtype=np.float32)
    cuts = []
    for i in range(2, len(motion) - 2):
        m = motion[i]
        if m < 22:
            continue
        neigh = np.concatenate([motion[max(0, i - 6):i], motion[i + 1:i + 7]])
        if m > 3.0 * (np.median(neigh) + 1.0):
            cuts.append(i / RATE)
    return np.asarray(cuts, dtype=np.float32)


def zscore(x: np.ndarray) -> np.ndarray:
    if len(x) == 0:
        return x
    med = np.median(x)
    mad = np.median(np.abs(x - med)) * 1.4826
    if mad < 1e-6:
        mad = x.std() + 1e-6
    return (x - med) / mad


def smooth(x: np.ndarray, win: int) -> np.ndarray:
    if win <= 1 or len(x) == 0:
        return x
    kernel = np.hanning(win + 2)[1:-1]
    kernel /= kernel.sum()
    return np.convolve(x, kernel, mode="same")


def excess(x: np.ndarray, base_pct: float = 70, top_pct: float = 97) -> np.ndarray:
    """Quanto o sinal passa do nivel habitual do proprio video (0 = habitual, 1 = entre os mais fortes)."""
    if len(x) == 0:
        return x
    base, top = np.percentile(x, base_pct), np.percentile(x, top_pct)
    scale = max(float(top - base), 1e-3, 0.15 * float(np.std(x)))
    return np.clip((x - base) / scale, -0.5, 2.5)


def excitement_curve(sig: Signals) -> np.ndarray:
    """Curva combinada (por amostra) de quao 'forte' e o momento. E uma heuristica, nao uma medida de qualidade.

    Usa o excesso sobre o nivel habitual do video: fala calma ou musica constante nao viram pico;
    gritos, explosoes e acao repentina, sim.
    """
    if len(sig.motion) == 0:
        return np.zeros(0, dtype=np.float32)
    level = sig.rms_db
    muted = level <= MUTED_DB
    if muted.any() and int((~muted).sum()) >= sig.rate:
        # som zerado (trecho mutado pela plataforma, silencio digital) vira o nivel normal do video: senao a volta
        # do som parece um ataque forte e o nivel habitual cai, inflando a fala comum
        level = np.where(muted, np.float32(np.median(level[~muted])), level).astype(np.float32)
    loud = excess(level)
    onset = excess(np.maximum(0, np.diff(level, prepend=level[0])), 80, 99)
    move = excess(sig.motion)
    cut_density = np.zeros(len(sig.motion), dtype=np.float32)
    for t in sig.cuts:
        idx = int(t * sig.rate)
        cut_density[max(0, idx - sig.rate * 2):idx + sig.rate * 2] += 0.4
    raw = 0.42 * loud + 0.18 * onset + 0.34 * move + 0.06 * np.clip(cut_density, 0, 2)
    return smooth(raw.astype(np.float32), sig.rate * 2)


def find_peaks(curve: np.ndarray, rate: int, *, min_gap_s: float = 20.0, limit: int = 40,
               min_z: float = 0.25) -> list[dict]:
    """Picos locais mais altos, separados por pelo menos `min_gap_s`."""
    if len(curve) < 3:
        return []
    order = np.argsort(curve)[::-1]
    taken: list[int] = []
    gap = int(min_gap_s * rate)
    for idx in order:
        if curve[idx] < min_z or len(taken) >= limit:
            break
        if all(abs(idx - t) >= gap for t in taken):
            lo, hi = max(0, idx - 1), min(len(curve) - 1, idx + 1)
            if curve[idx] >= curve[lo] and curve[idx] >= curve[hi]:
                taken.append(int(idx))
    return [{"t": round(i / rate, 2), "strength": round(float(curve[i]), 2)} for i in sorted(taken)]


def silence_spans(sig: Signals, start: float, end: float, *, floor_db: float | None = None,
                  min_len: float = 0.5) -> list[tuple[float, float]]:
    """Trechos de silencio (relativos ao video) dentro de [start, end]."""
    a, b = int(start * sig.rate), int(end * sig.rate)
    seg = sig.rms_db[a:b]
    if len(seg) == 0:
        return []
    if floor_db is None:
        floor_db = max(-50.0, float(np.percentile(sig.rms_db, 20)) - 3.0)
        floor_db = min(floor_db, float(np.percentile(seg, 60)) - 8.0)
    quiet = seg < floor_db
    spans: list[tuple[float, float]] = []
    i = 0
    while i < len(quiet):
        if quiet[i]:
            j = i
            while j < len(quiet) and quiet[j]:
                j += 1
            if (j - i) / sig.rate >= min_len:
                spans.append((start + i / sig.rate, start + j / sig.rate))
            i = j
        else:
            i += 1
    return spans


# trecho mutado pela plataforma (a Twitch tira o som de musica com direitos autorais do VOD): o audio vira
# silencio digital, mas o jogo e a camera continuam rodando
MUTED_DB = -70.0
MUTED_MIN_S = 5.0


def muted_spans(sig: Signals, *, floor_db: float = MUTED_DB, min_len: float = MUTED_MIN_S) -> list[tuple[float, float]]:
    """Trechos (s) com audio praticamente zerado por pelo menos `min_len` enquanto a imagem continua mudando.

    Corte que encosta num trecho assim perde o som no meio, comentario do streamer inclusive. Imagem parada e
    silencio juntos (tela de pausa, "ja volto") nao contam, e video sem som nenhum tambem nao (nada foi mutado).
    """
    n = min(len(sig.rms_db), len(sig.motion))
    if n == 0:
        return []
    rms, motion = sig.rms_db[:n], sig.motion[:n]
    quiet = rms <= floor_db
    if float(quiet.mean()) >= 0.95:
        return []  # sem faixa de audio (ou video inteiro mudo): nao ha trecho "com som" para proteger
    need = max(1, int(np.ceil(min_len * sig.rate)))
    moving = max(0.6, 0.3 * float(np.median(motion)))  # acima do ruido de compressao de uma imagem parada
    spans: list[tuple[float, float]] = []
    i = 0
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        if j - i >= need and float(np.median(motion[i:j])) >= moving:
            spans.append((round(i / sig.rate, 2), round(j / sig.rate, 2)))
        i = j
    return spans


# corte sem som: 90% das janelas do trecho abaixo disso (fala normal fica entre -30 e -15 dBFS). Gravacao com o
# programa da live mudo no Mixer do Windows fica entre -55 e -90 dBFS, ou silencio digital.
SILENT_CLIP_DB = -50.0


def silent_clip(sig: Signals, start: float, end: float, *, floor_db: float = SILENT_CLIP_DB) -> bool:
    """O trecho [start, end] esta praticamente sem som (nada audivel nem nos momentos mais altos)."""
    a, b = max(0, int(start * sig.rate)), int(end * sig.rate)
    seg = sig.rms_db[a:b]
    if len(seg) < sig.rate:
        return False
    return float(np.percentile(seg, 90)) < floor_db


# imagem preta: janela da live minimizada ou tela bloqueada durante a gravacao (o preto de video limitado e 16)
BLACK_CLIP_LEVEL = 24.0


def black_clip(sig: Signals, start: float, end: float, *, level: float = BLACK_CLIP_LEVEL) -> bool:
    """O trecho [start, end] e so tela preta parada (nem os quadros mais claros passam de `level`)."""
    a, b = max(0, int(start * sig.rate)), int(end * sig.rate)
    bright, motion = sig.brightness[a:b], sig.motion[a:b]
    if len(bright) < sig.rate:
        return False
    return float(np.percentile(bright, 95)) < level and float(np.percentile(motion, 95)) < 1.0


def reaction_end(sig: Signals, t_peak: float, *, min_after: float = 0.6, max_after: float = 10.0,
                 quiet_s: float = 0.7, base_s: float = 10.0, lift_db: float = 3.0) -> float | None:
    """Fim da reacao depois do pico: o primeiro instante, entre `min_after` e `max_after` s depois dele, em que o
    volume fica no nivel de antes do pico (mediana dos `base_s` s anteriores) ou abaixo por pelo menos `quiet_s`.

    Sem volta ao nivel de base dentro da janela, a reacao segue ate `max_after`. Devolve None quando o pico nao
    e sonoro (jogada silenciosa, so movimento ou so chat): ai nao ha reacao para medir pelo volume.
    """
    rate = sig.rate
    rms = sig.rms_db
    n = len(rms)
    ip = int(round(t_peak * rate))
    if n == 0 or ip >= n or ip < 0:
        return None
    pre = rms[max(0, ip - int(base_s * rate)):max(0, ip - int(round(0.5 * rate)))]
    if len(pre) < rate:
        return None  # pouco historico antes do pico (comeco do video)
    with_sound = pre[pre > MUTED_DB]  # trecho mutado pela plataforma nao e o nivel normal da live
    base = float(np.median(with_sound if len(with_sound) >= rate else pre))
    near = rms[max(0, ip - rate):min(n, ip + 2 * rate)]
    if not len(near) or float(near.max()) < base + lift_db:
        return None
    need = max(1, int(np.ceil(quiet_s * rate)))
    first = int(np.ceil((t_peak + min_after) * rate - 1e-6))
    last = min(n - need, int(np.floor((t_peak + max_after) * rate + 1e-6)))
    calm = rms <= base + 0.5  # 0,5 dB de folga: o nivel de base e uma mediana e flutua em volta dela
    for i in range(first, last + 1):
        if calm[i:i + need].all():
            return round(i / rate, 2)
    return round(min(n / rate, t_peak + max_after), 2)


# ----------------------------------------------------------------------------- rostos / facecam
FACE_MODEL = Path(__file__).resolve().parents[2] / "assets" / "models" / "face_detection_yunet_2023mar.onnx"


def cv2_single_thread():
    """Importa o OpenCV com as threads internas desligadas (o trabalho roda todo na thread que chama).

    Com o pool de threads do OpenCV 5 (motor novo do dnn), o YuNet corrompia de vez em quando, sob carga, o indice
    do WAL do SQLite (o arquivo -shm mapeado na memoria do mesmo processo): sem nenhum SQL no meio, a gravacao
    seguinte falhava com "database disk image is malformed" e a tarefa ia para nova tentativa. Os arquivos do banco
    ficavam integros. Com uma thread so isso nao acontece; as imagens da deteccao sao pequenas e o custo e minimo."""
    import cv2

    if cv2.getNumThreads() != 1:
        cv2.setNumThreads(1)
    return cv2


# Detectores YuNet ja criados, um por (limiar, largura, altura), reaproveitados pelo processo inteiro. O motor novo
# do dnn do OpenCV 5 deixava escritas atrasadas em buffers grandes (varios MB) que ele mesmo liberava ao destruir o
# detector ou ao trocar o tamanho de entrada; o Windows reaproveitava esses enderecos para o -shm do SQLite. Sem
# destruir nem redimensionar detector, nenhum buffer dele e liberado. O lock impede dois usos ao mesmo tempo.
_YUNET: dict[tuple, object] = {}
_YUNET_MAX = 12  # tamanhos diferentes guardados (as fontes de um mesmo processo usam poucos)
_YUNET_LOCK = threading.RLock()
_YUNET_MODELS: dict[tuple, np.ndarray] = {}


def _yunet(score: float, w: int, h: int):
    """Detector guardado para este modelo, limiar e tamanho (criado na primeira vez). Chamar com o lock."""
    cv2 = cv2_single_thread()
    if not hasattr(cv2, "FaceDetectorYN"):
        raise RuntimeError("OpenCV sem FaceDetectorYN")
    st = FACE_MODEL.stat()
    model_key = (str(FACE_MODEL), st.st_mtime_ns, st.st_size)
    key = (model_key, float(score), int(w), int(h))
    det = _YUNET.get(key)
    if det is None:
        model = _YUNET_MODELS.get(model_key)
        if model is None:
            # O modelo e entregue em memoria: no Windows o OpenCV nao abre caminhos com acento (ex.: a pasta do
            # usuario "João"), e o programa e instalado dentro do perfil do usuario.
            model = np.frombuffer(FACE_MODEL.read_bytes(), np.uint8)
        det = cv2.FaceDetectorYN.create("onnx", model, np.empty(0, np.uint8), (int(w), int(h)), float(score),
                                        0.3, 50)
        _YUNET_MODELS[model_key] = model
        if len(_YUNET) >= _YUNET_MAX:
            _YUNET.pop(next(iter(_YUNET)))  # o mais antigo; raro (so com muitas resolucoes diferentes)
        _YUNET[key] = det
    return det


def yunet_available(score: float = 0.75) -> bool:
    """True se o modelo carrega (o detector do tamanho padrao fica guardado para depois)."""
    try:
        with _YUNET_LOCK:
            _yunet(score, 320, 180)
    except Exception:  # noqa: BLE001  (sem modelo legivel ou sem OpenCV: quem chama segue sem rosto)
        return False
    return True


def yunet_detect(bgr: np.ndarray, score: float) -> np.ndarray | None:
    """Linhas do YuNet (caixa, 5 pontos e nota) em pixels de `bgr`, ou None sem rosto. Levanta erro sem o modelo."""
    h, w = bgr.shape[:2]
    img = np.ascontiguousarray(bgr)
    with _YUNET_LOCK:
        _, faces = _yunet(score, w, h).detect(img)
    return faces


class FaceDetector:
    """Detector YuNet (modelo ONNX do OpenCV Zoo, licenca MIT)."""

    def __init__(self, score: float = 0.75):
        self.score = score
        self.ok = yunet_available(score)

    def detect(self, bgr: np.ndarray) -> list[tuple[float, float, float, float]]:
        """Devolve caixas normalizadas (x, y, w, h)."""
        if not self.ok or bgr is None:
            return []
        h, w = bgr.shape[:2]
        try:
            faces = yunet_detect(bgr, self.score)
        except Exception:  # noqa: BLE001  (sem detector, quem chama segue com o enquadramento padrao)
            self.ok = False
            return []
        if faces is None:
            return []
        return [(float(f[0]) / w, float(f[1]) / h, float(f[2]) / w, float(f[3]) / h) for f in faces]


# Webcam sobreposta ao jogo x programa de cameras (podcast, estudio multicamera, "just chatting").
# A webcam e um video a parte colado sobre o jogo: na borda do retangulo dela, os pixels de dentro e os de fora
# mudam de forma independente ao longo da live (o jogo anda, a cena troca, a pessoa continua no quarto). Numa imagem
# de camera de verdade, pixels vizinhos mudam juntos (troca de camera muda tudo; camera fixa nao muda nada), entao
# o "mesmo convidado sempre sentado no mesmo lugar" de um estudio nao tem borda nenhuma e nao vira webcam.
# Alem da borda: o rosto aparece em quase todos os quadros, com o mesmo tamanho, e fica fora do meio do quadro.
FACECAM_MIN_PRESENCE = 0.6  # fracao minima de quadros com o rosto naquele lugar
EDGE_W, EDGE_H = 320, 180  # resolucao (cinza) em que a borda e procurada
EDGE_MIN_STD = 5.0  # pixel que varia menos que isso (0..255) ao longo das amostras e "parado"
EDGE_MIN_SCORE = 0.45  # descorrelacao minima na linha da borda
EDGE_CONTRAST = 0.35  # e quanto ela passa da descorrelacao logo do lado de fora (imagem coerente, sem borda)
EDGE_GAP = 3  # distancia (px) entre os pixels comparados: pula molduras finas
EDGE_ONE_STATIC = 0.75  # um lado parado e o outro variando: indicio de borda, mais fraco que a descorrelacao

Box = tuple[float, float, float, float]


def _face_track(found: list[list[Box]], ref: Box) -> list[Box | None]:
    """Em cada quadro, o rosto que bate com `ref` (mesmo lugar e mesmo tamanho), ou None. Um rosto por quadro:
    dois convidados lado a lado nao contam como duas aparicoes."""
    cx, cy, rw = ref[0] + ref[2] / 2, ref[1] + ref[3] / 2, ref[2]
    out: list[Box | None] = []
    for faces in found:
        best, best_d = None, 9.0
        for f in faces:
            fx, fy = f[0] + f[2] / 2, f[1] + f[3] / 2
            dx, dy = abs(fx - cx), abs(fy - cy)
            if dx < 0.06 and dy < 0.08 and 0.7 <= f[2] / max(rw, 1e-6) <= 1.43 and dx + dy < best_d:
                best, best_d = f, dx + dy
        out.append(best)
    return out


def discontinuity(stack: np.ndarray, axis: int, gap: int = EDGE_GAP) -> np.ndarray:
    """Para cada par de pixels a `gap` pixels de distancia (na horizontal com axis=1, na vertical com axis=0), quanto
    eles mudam de forma independente ao longo das amostras: 1 - correlacao temporal. Um lado parado e o outro
    variando (moldura de cor lisa ao lado do jogo) e um indicio mais fraco; os dois parados nao dizem nada (nan).

    `stack`: [amostras, altura, largura] em cinza. Saida: [altura, largura - gap] (axis=1) ou [altura - gap, largura].
    """
    x = stack.astype(np.float32)
    if axis == 1:
        a, b = x[:, :, :-gap], x[:, :, gap:]
    else:
        a, b = x[:, :-gap, :], x[:, gap:, :]
    am, bm = a - a.mean(axis=0), b - b.mean(axis=0)
    sa, sb = np.sqrt((am ** 2).mean(axis=0)), np.sqrt((bm ** 2).mean(axis=0))
    corr = (am * bm).mean(axis=0) / np.maximum(sa * sb, 1e-6)
    va, vb = sa > EDGE_MIN_STD, sb > EDGE_MIN_STD
    out = np.where(va & vb, 1.0 - np.clip(corr, -1.0, 1.0), np.nan)
    return np.where(va ^ vb, EDGE_ONE_STATIC, out).astype(np.float32)


def _side(profile: np.ndarray, lo: int, hi: int, outward: int) -> tuple[int, float] | None:
    """Borda da webcam em profile[lo:hi]: descorrelacao alta na linha e imagem coerente logo do lado de fora
    (`outward` = -1 se o lado de fora fica nos indices menores). Devolve (indice, forca) ou None.

    Dentro da webcam a pessoa se mexe e a descorrelacao oscila; fora dela (jogo, cena) os pixels vizinhos mudam
    juntos. Sem informacao do lado de fora (tudo parado) nao ha como afirmar que e borda."""
    lo, hi = max(0, lo), min(len(profile), hi)
    best: tuple[int, float] | None = None
    for j in range(lo, hi):
        v = float(profile[j])
        if not np.isfinite(v) or v < EDGE_MIN_SCORE:
            continue
        a, b = (j + EDGE_GAP + 1, j + EDGE_GAP + 9) if outward > 0 else (j - 8, j)
        beyond = profile[max(0, a):max(0, min(len(profile), b))]
        finite = beyond[np.isfinite(beyond)]
        if len(beyond) < 3 or len(finite) < 0.5 * len(beyond):
            continue
        score = v - float(np.median(finite))
        if score >= EDGE_CONTRAST and (best is None or score > best[1]):
            best = (j, score)
    return best


def webcam_rect(stack: np.ndarray, face: Box) -> dict | None:
    """Procura o retangulo da webcam em volta do rosto pelas bordas em que a imagem muda de forma independente.

    Precisa de pelo menos um lado vertical e um horizontal (os outros podem ser a propria beirada da tela, webcam
    encostada no canto). Devolve {x, y, w, h} normalizado, ou None se nao ha retangulo: a pessoa faz parte da
    imagem (camera de estudio, podcast), nao de uma webcam colada por cima."""
    n, h, w = stack.shape
    if n < 4:
        return None
    fx, fy, fw, fh = face
    gap = EDGE_GAP
    dh = discontinuity(stack, axis=1, gap=gap)  # coluna j: entre j e j+gap
    dv = discontinuity(stack, axis=0, gap=gap)
    ry0, ry1 = int(max(0.0, fy) * h), int(min(1.0, fy + fh) * h)  # linhas que com certeza estao na webcam
    rx0, rx1 = int(max(0.0, fx) * w), int(min(1.0, fx + fw) * w)
    if ry1 - ry0 < 2 or rx1 - rx0 < 2:
        return None
    with warnings.catch_warnings():  # coluna sem nenhum par com informacao (tudo parado) vira nan, sem aviso
        warnings.simplefilter("ignore", RuntimeWarning)
        col = np.nanmean(dh[ry0:ry1], axis=0)
        row = np.nanmean(dv[:, rx0:rx1], axis=1)
    left = _side(col, int((fx - 2.2 * fw) * w), int((fx - 0.02 * fw) * w) - gap, -1)
    right = _side(col, int((fx + 1.02 * fw) * w), int((fx + 3.2 * fw) * w), 1)
    top = _side(row, int((fy - 1.4 * fh) * h), int((fy + 0.1 * fh) * h) - gap, -1)
    bottom = _side(row, int((fy + 1.05 * fh) * h), int((fy + 2.6 * fh) * h), 1)
    if not (left or right) or not (top or bottom):
        return None
    # lado sem borda: a webcam encosta na beirada da tela naquele lado (ou vai ate onde a busca alcancou)
    x0 = (left[0] + gap / 2) / w if left else max(0.0, fx - 2.2 * fw) if fx - 2.2 * fw < 0.02 else None
    x1 = (right[0] + gap / 2) / w if right else min(1.0, fx + 3.2 * fw) if fx + 3.2 * fw > 0.98 else None
    y0 = (top[0] + gap / 2) / h if top else max(0.0, fy - 1.4 * fh) if fy - 1.4 * fh < 0.02 else None
    y1 = (bottom[0] + gap / 2) / h if bottom else min(1.0, fy + 2.6 * fh) if fy + 2.6 * fh > 0.98 else None
    if None in (x0, x1, y0, y1):
        return None  # um lado sem borda e longe da beirada: nao e um retangulo fechado
    x0, x1 = (0.0 if x0 < 0.02 else x0), (1.0 if x1 > 0.98 else x1)
    y0, y1 = (0.0 if y0 < 0.02 else y0), (1.0 if y1 > 0.98 else y1)
    if x1 - x0 < fw * 1.2 or y1 - y0 < fh * 1.1 or (x1 - x0) * (y1 - y0) > 0.4:
        return None
    return {"x": round(float(x0), 4), "y": round(float(y0), 4), "w": round(float(x1 - x0), 4),
            "h": round(float(y1 - y0), 4)}


def facecam_box(face: Box, display: tuple[int, int]) -> dict:
    """Retangulo estimado da webcam em volta do rosto (a moldura costuma ter ~2,6x a largura do rosto)."""
    fx, fy, fw, fh = face
    cx, cy = fx + fw / 2, fy + fh / 2
    cam_w = min(0.42, fw * 2.6)
    cam_h = min(0.48, cam_w * (display[0] / max(1, display[1])) * 0.72)
    x0 = float(np.clip(cx - cam_w / 2, 0, 1 - cam_w))
    y0 = float(np.clip(cy - cam_h * 0.45, 0, 1 - cam_h))
    return {"x": round(x0, 4), "y": round(y0, 4), "w": round(float(cam_w), 4), "h": round(float(cam_h), 4)}


def centered_box(rect: dict) -> bool:
    """Retangulo no meio do quadro: e um zoom na propria cena, nao uma webcam de canto ou de borda."""
    cx = float(rect.get("x", 0)) + float(rect.get("w", 0)) / 2
    cy = float(rect.get("y", 0)) + float(rect.get("h", 0)) / 2
    return abs(cx - 0.5) < 0.16 and abs(cy - 0.5) < 0.16


def classify_facecam(found: list[list[Box]], grays: list[np.ndarray], display: tuple[int, int]) -> dict | None:
    """Decide, pelos rostos e pelos quadros em cinza (EDGE_W x EDGE_H) de amostras espalhadas pelo video, se ha uma
    webcam sobreposta (devolve o retangulo), se o video e de cameras/pessoas ({"talking_head": True}) ou nenhum."""
    used = len(found)
    if used < 4:
        return None
    big = sum(1 for faces in found if any(f[2] >= 0.16 for f in faces))
    people = sum(1 for faces in found if any(f[2] >= 0.03 for f in faces))
    crowd = sum(1 for faces in found if sum(1 for f in faces if f[2] >= 0.025) >= 3)
    camera_show = {"talking_head": True, "hits": big, "samples": used}

    tracks: list[tuple[int, list[Box | None]]] = []
    seen: list[Box] = []
    for ref in (f for faces in found for f in faces if 0.02 <= f[2] <= 0.30):
        if any(abs(ref[0] - s[0]) < 0.02 and abs(ref[1] - s[1]) < 0.02 for s in seen):
            continue
        seen.append(ref)
        track = _face_track(found, ref)
        tracks.append((sum(1 for t in track if t is not None), track))
    need = max(4, int(np.ceil(used * FACECAM_MIN_PRESENCE)))
    stack = np.stack(grays) if grays and len(grays) == used else None
    tried: list[Box] = []
    for hits, track in sorted(tracks, key=lambda item: -item[0]):
        if hits < need or stack is None:
            break
        face = tuple(float(v) for v in np.median(np.asarray([t for t in track if t is not None]), axis=0))
        if any(abs(face[0] - o[0]) < 0.03 and abs(face[1] - o[1]) < 0.03 for o in tried):
            continue
        tried.append(face)  # type: ignore[arg-type]
        rect = webcam_rect(stack, face)  # type: ignore[arg-type]
        if rect and not centered_box(rect):
            return {**rect, "hits": hits, "samples": used}
        if len(tried) >= 3:
            break
    # sem webcam sobreposta: as pessoas sao o conteudo (camera do streamer em tela cheia, entrevista, podcast,
    # estudio com varias cameras). React (streamer vendo um video com a webcam no canto) cai na webcam acima.
    if big >= used * 0.6:
        return camera_show
    if people >= used * 0.6 and (crowd >= used * 0.25 or big >= used * 0.25):
        return {**camera_show, "multicam": True, "people": people}
    return None


def detect_facecam(src: Path, info: MediaInfo, workdir: Path, samples: int = 14) -> dict | None:
    """Procura uma webcam sobreposta ao gameplay: rosto sempre no mesmo lugar, dentro de um retangulo cuja borda
    separa duas imagens que mudam de forma independente.

    Devolve um retangulo normalizado {x, y, w, h, hits, samples}, ou {"talking_head": True, ...} quando o video e
    de cameras (entrevista, podcast, estudio multicamera: as pessoas sao o conteudo), ou None. E uma estimativa que
    pode ser corrigida manualmente no editor.
    """
    import cv2

    if info.duration < 4 or not info.has_video:
        return None
    detector = FaceDetector()
    if not detector.ok:
        return None
    workdir.mkdir(parents=True, exist_ok=True)
    found: list[list[Box]] = []
    grays: list[np.ndarray] = []
    times = np.linspace(info.duration * 0.06, info.duration * 0.94, samples)
    frame_path = workdir / "facecam_probe.jpg"
    for t in times:
        try:
            extract_frame(src, float(t), frame_path, width=960)
        except FFmpegError:
            continue
        try:  # lido pelo Python: cv2.imread nao abre caminhos com acento no Windows
            img = cv2.imdecode(np.fromfile(frame_path, dtype=np.uint8), cv2.IMREAD_COLOR)
        except (OSError, ValueError, cv2.error):
            img = None
        if img is None:
            continue
        found.append(detector.detect(img))
        grays.append(cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (EDGE_W, EDGE_H),
                                interpolation=cv2.INTER_AREA))
    frame_path.unlink(missing_ok=True)
    return classify_facecam(found, grays, info.display_size)
