"""Corte longo horizontal (16:9): a sessao inteira, o react inteiro ou um assunto do podcast, do jeito que os
canais oficiais de cortes publicam no YouTube (medianas de 10 a 46 min por video).

Nada e queimado na tela (sem legenda, gancho, titulo nem @ do streamer): a embalagem e o titulo e a miniatura. A
edicao e so tirar o tempo morto (fila, carregamento, AFK, silencio longo) mantendo a ordem cronologica, com fade
de entrada do preto, como 6 de 8 cortes horizontais observados. Detectar tempo morto e sessoes e heuristica (audio,
movimento e transcricao): o resultado e uma sugestao que o usuario confere no editor.
"""

from __future__ import annotations

import re

import numpy as np

from .ai.transcribe import Transcript
from .media.analysis import Signals, excitement_curve
from .media.profanity import is_profane, mask
from .media.render import PLAN_VERSION
from .media.thumbnail import MAX_WORDS

MIN_LONG_S = 60.0
MAX_LONG_S = 4 * 3600.0
EDGE_PAD_S = 0.5  # respiro mantido de cada lado de um trecho removido
WORD_PAD_S = 0.3  # folga em volta de cada palavra: nunca se corta no meio de uma frase
AFK_MIN_S = 30.0  # sem fala e quase sem movimento por pelo menos isso = AFK / tela de espera
SESSION_GAP_S = 60.0  # parada que separa duas sessoes na sugestao
SESSION_MIN_S = 300.0  # sessao sugerida com pelo menos 5 min, quando o video permite
FADE_IN_S = 0.5


# ----------------------------------------------------------------------------- tempo morto
def _runs(mask_: np.ndarray) -> list[tuple[int, int]]:
    """Sequencias de True: [(inicio, fim exclusivo)] em indices."""
    if not len(mask_):
        return []
    edges = np.diff(np.concatenate([[0], mask_.astype(np.int8), [0]]))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    return list(zip(starts.tolist(), ends.tolist()))


def _levels(sig: Signals) -> tuple[float, float, float]:
    """(piso de silencio em dB, movimento baixo, movimento muito baixo), medidos no video inteiro."""
    floor_db = max(-50.0, float(np.percentile(sig.rms_db, 20)) - 3.0) if len(sig.rms_db) else -50.0
    # tela parada (so ruido de compressao, < 0,5) sempre conta como pouco movimento, mesmo numa live em que
    # 40% ou mais do tempo e uma tela estatica
    low = max(0.5, float(np.percentile(sig.motion, 40))) if len(sig.motion) else 0.5
    # "muito baixo": um quarto do movimento tipico (mediana) do video, e qualquer imagem praticamente parada
    # (< 1). Jogo calmo sem fala nao entra; fila, carregamento e tela de "ja volto" entram.
    very_low = min(low, max(1.0, 0.25 * float(np.median(sig.motion)))) if len(sig.motion) else 0.5
    return floor_db, low, very_low


def _moving_mean(x: np.ndarray, k: int) -> np.ndarray:
    if k <= 1 or len(x) == 0:
        return x.astype(np.float64)
    padded = np.pad(x.astype(np.float64), (k // 2, k - 1 - k // 2), mode="edge")
    return np.convolve(padded, np.ones(k) / k, mode="valid")


def _masks(sig: Signals, tr: Transcript | None, start: float, end: float):
    """Mascaras por amostra (taxa dos sinais) do trecho [start, end]: (indice inicial, sem fala, audio baixo,
    movimento baixo, movimento muito baixo)."""
    rate = sig.rate
    n_all = len(sig.motion)
    a = max(0, int(start * rate))
    b = min(n_all, int(np.ceil(end * rate)))
    n = max(0, b - a)
    speech = np.zeros(n, dtype=bool)
    for w in (tr.words(start, end) if tr is not None else []):
        i0 = max(0, int((float(w["t0"]) - WORD_PAD_S) * rate) - a)
        i1 = min(n, int(np.ceil((float(w["t1"]) + WORD_PAD_S) * rate)) - a)
        if i1 > i0:
            speech[i0:i1] = True
    # segmento com texto mas sem os tempos das palavras (alinhamento falhou): o segmento inteiro conta como fala
    for seg in (tr.segments if tr is not None else []):
        if seg.get("words") or not str(seg.get("text") or "").strip():
            continue
        i0 = max(0, int((float(seg["start"]) - WORD_PAD_S) * rate) - a)
        i1 = min(n, int(np.ceil((float(seg["end"]) + WORD_PAD_S) * rate)) - a)
        if i1 > i0:
            speech[i0:i1] = True
    floor_db, low, very_low = _levels(sig)
    # amostra de audio que falta (sinais de tamanhos diferentes) conta como som alto: na duvida, o trecho fica
    rms = np.full(n, 0.0, np.float32)
    have = max(0, min(n, len(sig.rms_db) - a))
    rms[:have] = sig.rms_db[a:a + have]
    # movimento medio em 1 s: um quadro isolado (cursor, notificacao) nao quebra o trecho parado
    motion = _moving_mean(sig.motion[a:b], max(1, rate))
    return a, ~speech, rms < floor_db, motion < low, motion < very_low


def _spans_from(runs: list[tuple[int, int]], a: int, rate: int, min_len: float) -> list[tuple[float, float]]:
    return [((a + i) / rate, (a + j) / rate) for i, j in runs if (j - i) / rate >= min_len]


def _merge(spans: list[tuple[float, float]], gap: float = 0.0) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _pad(spans: list[tuple[float, float]], start: float, end: float) -> list[tuple[float, float]]:
    out = []
    for s, e in spans:
        s, e = max(start, s) + EDGE_PAD_S, min(end, e) - EDGE_PAD_S
        if e - s >= 1.0:
            out.append((round(s, 3), round(e, 3)))
    return out


def dead_spans(sig: Signals | None, tr: Transcript | None, start: float, end: float,
               min_len: float = 6.0) -> list[tuple[float, float]]:
    """Tempo morto dentro de [start, end], em segundos do video (nao do corte), ja como trechos a remover.

    Dois tipos (heuristica): (1) sem nenhuma palavra na transcricao, audio abaixo do piso de silencio do video
    e movimento abaixo do 40o percentil do video, por pelo menos `min_len` s (fila, carregamento, pausa longa);
    (2) "AFK": sem fala por pelo menos 30 s (ou `min_len`, se maior) com movimento muito baixo, com qualquer
    audio (tela de "ja volto" com musica). Cada trecho devolvido ja deixa 0,5 s de respiro de cada lado (o corte
    nunca encosta na fala).
    """
    if sig is None or end - start <= 0 or not len(sig.motion):
        return []
    min_len = max(1.0, float(min_len))
    a, no_words, quiet, low, very_low = _masks(sig, tr, start, end)
    spans = _spans_from(_runs(no_words & quiet & low), a, sig.rate, min_len)
    spans += _spans_from(_runs(no_words & very_low), a, sig.rate, max(AFK_MIN_S, min_len))
    return _pad(_merge(spans), start, end)


def keep_from_cuts(duration: float, cuts: list[tuple[float, float]]) -> list[list[float]]:
    """Trechos mantidos (relativos ao corte) a partir dos trechos removidos (relativos ao corte)."""
    keep: list[list[float]] = []
    cursor = 0.0
    for s, e in _merge([(max(0.0, s), min(duration, e)) for s, e in cuts if e > s]):
        if s - cursor > 0.05:
            keep.append([round(cursor, 3), round(s, 3)])
        cursor = max(cursor, e)
    if duration - cursor > 0.05:
        keep.append([round(cursor, 3), round(duration, 3)])
    return keep


# ----------------------------------------------------------------------------- plano
def clock(t: float) -> str:
    t = int(round(max(0.0, t)))
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def minutes_label(seconds: float) -> str:
    return f"{max(1, int(round(seconds / 60)))} min"


def long_title(start: float, end: float) -> str:
    """Titulo provisorio (o render gera os textos das plataformas a partir da transcricao)."""
    return f"Corte longo de {minutes_label(end - start)} ({clock(start)} a {clock(end)})"


def clean_thumb_text(text: str) -> str:
    """3 a 6 palavras em caixa alta, sem palavrao (miniatura com palavrao perde anuncios no YouTube)."""
    words = [w for w in re.split(r"\s+", str(text or "").strip()) if w][:MAX_WORDS]
    return " ".join(mask(w) if is_profane(w) else w for w in words).upper()[:80]


def quote_near(words: list[dict], t: float, window: float = 3.0) -> str:
    """Frase curta dita perto do momento da capa (3 a 6 palavras), para servir de texto da miniatura."""
    near = [w for w in words if abs((float(w["t0"]) + float(w["t1"])) / 2 - t) <= window]
    tokens = [re.sub(r"[^\w!?'-]", "", str(w["text"]), flags=re.UNICODE) for w in near]
    tokens = [x for x in tokens if x]
    if len(tokens) < 3:
        return ""
    mid = min(range(len(near)), key=lambda i: abs(float(near[i]["t0"]) - t))
    lo = max(0, min(mid - 2, len(tokens) - MAX_WORDS))
    return clean_thumb_text(" ".join(tokens[lo:lo + MAX_WORDS]))


def pick_cover_t(sig: Signals | None, start: float, end: float, keep: list[list[float]]) -> float:
    """Momento da capa (relativo ao corte): o pico de emocao dentro do que fica no corte, longe das pontas."""
    duration = end - start
    fallback = round(min(duration * 0.25, 120.0), 2)
    if sig is None or not len(sig.motion):
        return fallback
    rate = sig.rate
    curve = excitement_curve(sig)
    a, b = int(start * rate), min(len(curve), int(end * rate))
    if b - a < 4:
        return fallback
    seg = np.array(curve[a:b], dtype=np.float64)
    margin = int(min(30.0, duration * 0.05) * rate)
    seg[:margin] = -np.inf
    seg[max(margin, len(seg) - margin):] = -np.inf
    if keep:
        allowed = np.zeros(len(seg), dtype=bool)
        for ka, kb in keep:
            allowed[int(ka * rate):int(kb * rate)] = True
        seg[~allowed] = -np.inf
    if not np.isfinite(seg).any():
        return fallback
    return round(float(np.argmax(seg)) / rate, 2)


def cam_rect_of(*candidates) -> dict | None:
    """Primeiro retangulo de camera valido ({x, y, w, h} normalizados) entre os candidatos."""
    for rect in candidates:
        if isinstance(rect, dict) and all(k in rect for k in ("x", "y", "w", "h")):
            try:
                return {k: round(float(rect[k]), 4) for k in ("x", "y", "w", "h")}
            except (TypeError, ValueError):
                continue
    return None


def build_long_plan(*, start: float, end: float, sig: Signals | None = None, tr: Transcript | None = None,
                    remove_dead: bool = True, min_dead_s: float = 6.0, thumb_text: str = "",
                    facecam: dict | None = None, fps: int = 30) -> dict:
    """Plano do corte longo horizontal. `facecam` so serve para a miniatura (o video sai como foi transmitido)."""
    duration = round(end - start, 3)
    words = []
    if tr is not None:
        words = [{"t0": round(max(0.0, float(w["t0"]) - start), 3), "t1": round(min(duration, float(w["t1"]) - start), 3),
                  "text": w["text"]} for w in tr.words(start, end) if w["t1"] > start and w["t0"] < end]
    cuts = dead_spans(sig, tr, start, end, min_dead_s) if remove_dead else []
    keep = keep_from_cuts(duration, [(s - start, e - start) for s, e in cuts]) if cuts else []
    kept = sum(b - a for a, b in keep) if keep else duration
    cover_t = pick_cover_t(sig, start, end, keep)
    text = clean_thumb_text(thumb_text) if str(thumb_text or "").strip() else quote_near(words, cover_t)
    return {
        "version": PLAN_VERSION,
        "format": "horizontal",
        "layout": "horizontal",
        "layout_reason": "Corte longo horizontal (16:9): a live como foi transmitida, sem textos na tela.",
        "profile": "story",
        "kind": "historia",
        "edit_style": "cortes",
        "fps": int(fps),
        "facecam": cam_rect_of(facecam),
        "crop": {"keyframes": [[0, 0.5]]},
        "silence": {"enabled": bool(keep), "keep": keep, "mode": "dead_time", "min_dead_s": round(float(min_dead_s), 2),
                    "removed_s": round(duration - kept, 2), "cuts": len(cuts)},
        "captions": {"enabled": False, "style": "none"},
        "words": words,
        "hook": None,
        "texts": [],
        "zooms": [],
        "sfx": [],
        "teaser": None,
        "cam_focus": [],
        "nametag": {"enabled": False, "text": "", "position": "auto"},
        "transitions": {"intro": "none", "outro": "none"},
        "audio": {"normalize": True, "tame_peaks": True, "bleep": {"mode": "off", "until": 0}},
        "brand": {"logo": True, "cta": False},
        "fade_in": FADE_IN_S,
        "thumb_text": text,
        "cover_t": cover_t,
    }


# ----------------------------------------------------------------------------- sessoes
def suggest_sessions(sig: Signals | None, tr: Transcript | None, duration: float, *,
                     gap_s: float = SESSION_GAP_S, min_session_s: float = SESSION_MIN_S,
                     max_session_s: float = MAX_LONG_S) -> list[dict]:
    """Divide a live em sessoes para cortes longos (heuristica, para o usuario conferir).

    Quebra nas paradas longas (tempo morto ou AFK de `gap_s` ou mais) e nos silencios longos (sem fala e com
    audio abaixo do piso, com qualquer imagem); sessoes curtas sao juntadas a vizinha menor ate terem pelo menos
    `min_session_s` (quando o video tem isso). Sessoes acima de 4 h viram partes iguais.
    """
    if duration < MIN_LONG_S:
        return []
    breaks: list[tuple[float, float]] = []
    if sig is not None and len(sig.motion):
        breaks = [(s, e) for s, e in dead_spans(sig, tr, 0.0, duration, gap_s) if e - s >= gap_s - 2 * EDGE_PAD_S]
        a, no_words, quiet, _, _ = _masks(sig, tr, 0.0, duration)
        breaks += _pad(_spans_from(_runs(no_words & quiet), a, sig.rate, gap_s), 0.0, duration)
        breaks = _merge(breaks)
    sessions: list[list[float]] = []
    cursor = 0.0
    for s, e in breaks:
        if s - cursor >= 1.0:
            sessions.append([cursor, s])
        cursor = max(cursor, e)
    if duration - cursor >= 1.0:
        sessions.append([cursor, duration])
    while len(sessions) > 1:
        lengths = [b - a for a, b in sessions]
        i = int(np.argmin(lengths))
        if lengths[i] >= min_session_s:
            break
        if i == 0:
            j = 1
        elif i == len(sessions) - 1:
            j = i - 1
        else:
            j = i - 1 if lengths[i - 1] <= lengths[i + 1] else i + 1
        lo, hi = min(i, j), max(i, j)
        sessions[lo:hi + 1] = [[sessions[lo][0], sessions[hi][1]]]
    parts: list[tuple[float, float]] = []
    for a, b in sessions:
        n = int(np.ceil((b - a) / max_session_s - 1e-9))
        step = (b - a) / max(1, n)
        parts += [(a + k * step, a + (k + 1) * step) for k in range(max(1, n))]
    out = []
    for a, b in parts:
        if b - a < MIN_LONG_S:
            continue
        idx = len(out) + 1
        preview = tr.text_between(a, min(b, a + 60)) if tr is not None else ""
        out.append({"start": round(a, 2), "end": round(b, 2), "duration": round(b - a, 2),
                    "label": f"Sessão {idx}: {clock(a)} a {clock(b)} ({minutes_label(b - a)})",
                    "preview": " ".join(preview.split()[:12])})
    return out
