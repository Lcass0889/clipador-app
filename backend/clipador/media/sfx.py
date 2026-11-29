"""Efeitos sonoros sintetizados por codigo (numpy). Como sao gerados aqui, nao ha licenca de terceiros envolvida."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

SR = 48000

SFX_NAMES = {
    "whoosh": "Whoosh (transição)",
    "impact": "Impacto grave",
    "pop": "Pop",
    "riser": "Subida de tensão",
    "ding": "Sino curto",
    "glitch": "Glitch",
}


def _env(n: int, attack: float, decay_power: float = 2.0) -> np.ndarray:
    t = np.linspace(0, 1, n)
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    return a * (1 - t) ** decay_power


def _lowpass(x: np.ndarray, alpha: float) -> np.ndarray:
    out = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):
        acc += alpha * (v - acc)
        out[i] = acc
    return out


def _synth(name: str, rng: np.random.Generator) -> np.ndarray:
    if name == "whoosh":
        n = int(SR * 0.55)
        noise = rng.standard_normal(n)
        low = _lowpass(noise, 0.08)
        high = noise - _lowpass(noise, 0.35)
        mix = np.linspace(1, 0, n) * low * 3 + np.linspace(0, 1, n) * high * 0.6
        return mix * np.sin(np.linspace(0, np.pi, n)) ** 2 * 0.7
    if name == "impact":
        n = int(SR * 0.9)
        t = np.arange(n) / SR
        freq = 95 * np.exp(-t * 5) + 38
        body = np.sin(2 * np.pi * np.cumsum(freq) / SR) * np.exp(-t * 4.5)
        click = rng.standard_normal(n) * np.exp(-t * 60) * 0.5
        return np.tanh((body * 1.4 + click) * 1.5) * 0.85
    if name == "pop":
        n = int(SR * 0.12)
        t = np.arange(n) / SR
        freq = 420 + 900 * np.exp(-t * 40)
        return np.sin(2 * np.pi * np.cumsum(freq) / SR) * _env(n, 0.02, 3) * 0.8
    if name == "riser":
        n = int(SR * 1.6)
        t = np.arange(n) / SR
        noise = rng.standard_normal(n)
        hp = noise - _lowpass(noise, 0.12)
        tone = np.sin(2 * np.pi * np.cumsum(180 + 700 * (t / t[-1]) ** 2) / SR)
        ramp = (t / t[-1]) ** 2.2
        return (hp * 0.35 + tone * 0.35) * ramp * 0.8
    if name == "ding":
        n = int(SR * 0.9)
        t = np.arange(n) / SR
        sig = sum(a * np.sin(2 * np.pi * f * t) for f, a in ((1318.5, 1.0), (2637.0, 0.4), (3955.5, 0.18)))
        return sig * np.exp(-t * 5.5) * 0.45
    if name == "glitch":
        n = int(SR * 0.3)
        sig = np.sign(np.sin(2 * np.pi * rng.choice([220, 330, 880, 1760], n // 600 + 1).repeat(600)[:n]
                             * np.arange(n) / SR))
        gate = rng.random(n // 900 + 1).repeat(900)[:n] > 0.4
        return sig * gate * _env(n, 0.01, 1.2) * 0.4
    raise KeyError(name)


def ensure_sfx(directory: Path) -> dict[str, Path]:
    """Gera os arquivos WAV uma unica vez e devolve {nome: caminho}."""
    directory.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    rng = np.random.default_rng(7)
    for name in SFX_NAMES:
        path = directory / f"{name}.wav"
        if not path.exists():
            mono = np.clip(_synth(name, rng), -1, 1)
            fade = min(240, len(mono) // 4)
            mono[-fade:] *= np.linspace(1, 0, fade)
            pcm = (np.stack([mono, mono], axis=1) * 32767).astype("<i2")
            with wave.open(str(path), "wb") as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(SR)
                w.writeframes(pcm.tobytes())
        out[name] = path
    return out
