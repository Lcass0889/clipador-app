"""Vozes de narracao da Fabrica de Historias (motor trazido do Clipador Pro Mark 3).

- kokoro : Kokoro-ONNX, offline, vozes PT-BR naturais (modelo de ~340 MB baixado no primeiro uso);
- piper  : Piper, offline e rapido (~63 MB por voz, baixado no primeiro uso);
- edge   : Edge-TTS da Microsoft, online (precisa de internet; o texto vai para o servico da Microsoft).

Cada sintese devolve um WAV mono 16 bits e o tempo de cada palavra. Nas vozes locais a frase e sintetizada
sozinha (o tempo de cada frase e exato) e as palavras dividem a frase pelo tamanho; no Edge-TTS os tempos das
palavras vem do proprio servico.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import get_settings

log = logging.getLogger("clipador.stories.voices")


@dataclass(frozen=True)
class Voice:
    id: str
    label: str
    engine: str  # kokoro | piper | edge
    voice: str
    gender: str  # F | M
    wpm: float  # palavras por minuto na velocidade 1.0 (estimativa para planejar a duracao)
    online: bool = False
    download_mb: int = 0


VOICES: tuple[Voice, ...] = (
    Voice("kokoro:pf_dora", "Dora (feminina)", "kokoro", "pf_dora", "F", 148, download_mb=355),
    Voice("kokoro:pm_alex", "Alex (masculina)", "kokoro", "pm_alex", "M", 146, download_mb=355),
    Voice("kokoro:pm_santa", "Santa (masculina grave)", "kokoro", "pm_santa", "M", 142, download_mb=355),
    Voice("piper:pt_BR-faber-medium", "Faber (masculina, rápida)", "piper", "pt_BR-faber-medium", "M", 152,
          download_mb=63),
    Voice("piper:pt_BR-cadu-medium", "Cadu (masculina, rápida)", "piper", "pt_BR-cadu-medium", "M", 152,
          download_mb=63),
    Voice("piper:pt_BR-jeff-medium", "Jeff (masculina grave, rápida)", "piper", "pt_BR-jeff-medium", "M", 148,
          download_mb=63),
    Voice("edge:pt-BR-AntonioNeural", "Antônio (masculina grave)", "edge", "pt-BR-AntonioNeural", "M", 155,
          online=True),
    Voice("edge:pt-BR-FranciscaNeural", "Francisca (feminina expressiva)", "edge", "pt-BR-FranciscaNeural", "F", 155,
          online=True),
    Voice("edge:pt-BR-ThalitaNeural", "Thalita (feminina jovem)", "edge", "pt-BR-ThalitaNeural", "F", 158,
          online=True),
)
VOICE_BY_ID = {v.id: v for v in VOICES}
DEFAULT_VOICE = "kokoro:pf_dora"

KOKORO_FILES = {
    "kokoro-v1.0.onnx": ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
                         "kokoro-v1.0.onnx", 50_000_000),
    "voices-v1.0.bin": ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
                        "voices-v1.0.bin", 1_000_000),
}
PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR"
PAUSE_SECONDS = 0.14  # respiro entre frases nas vozes locais


class VoiceError(RuntimeError):
    pass


def get_voice(voice_id: str) -> Voice:
    return VOICE_BY_ID.get(voice_id) or VOICE_BY_ID[DEFAULT_VOICE]


def estimate_wpm(voice_id: str, speed: float) -> float:
    return max(95.0, min(230.0, get_voice(voice_id).wpm * float(speed)))


def models_dir() -> Path:
    return get_settings().tts_models_dir


def installed(voice: Voice) -> bool:
    """O modelo da voz ja esta no disco (vozes online sempre "instaladas")."""
    if voice.engine == "edge":
        return True
    if voice.engine == "kokoro":
        d = models_dir() / "kokoro"
        return all((d / name).is_file() and (d / name).stat().st_size >= size
                   for name, (_url, size) in KOKORO_FILES.items())
    onnx = models_dir() / "piper" / f"{voice.voice}.onnx"
    return onnx.is_file() and onnx.stat().st_size >= 10_000_000 and onnx.with_suffix(".onnx.json").is_file()


# ----------------------------------------------------------------------------- download dos modelos
def _download(url: str, dest: Path, min_bytes: int, on_progress=None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    log.info("baixando modelo de voz %s", dest.name)
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60.0, read=180.0)) as r:
            r.raise_for_status()
            total = int(r.headers.get("content-length") or 0)
            done = 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes(1 << 18):
                    f.write(chunk)
                    done += len(chunk)
                    if on_progress and total:
                        on_progress(done / total)
    except httpx.HTTPError as exc:
        tmp.unlink(missing_ok=True)
        raise VoiceError(f"Não foi possível baixar o modelo de voz ({dest.name}): {exc}") from exc
    if tmp.stat().st_size < min_bytes:
        tmp.unlink(missing_ok=True)
        raise VoiceError(f"O download do modelo de voz {dest.name} veio incompleto.")
    tmp.replace(dest)


def ensure_models(voice: Voice, on_progress=None) -> None:
    """Baixa o modelo da voz local quando ainda nao esta no disco."""
    if voice.engine == "edge" or installed(voice):
        return
    if voice.engine == "kokoro":
        d = models_dir() / "kokoro"
        for name, (url, size) in KOKORO_FILES.items():
            p = d / name
            if not (p.is_file() and p.stat().st_size >= size):
                _download(url, p, size, on_progress)
        return
    name = voice.voice  # pt_BR-faber-medium
    speaker = name.split("-")[1]
    quality = name.split("-")[2]
    d = models_dir() / "piper"
    _download(f"{PIPER_BASE}/{speaker}/{quality}/{name}.onnx", d / f"{name}.onnx", 10_000_000, on_progress)
    _download(f"{PIPER_BASE}/{speaker}/{quality}/{name}.onnx.json", d / f"{name}.onnx.json", 500)


# ----------------------------------------------------------------------------- texto
def split_sentences(text: str) -> list[str]:
    """Frases curtas o bastante para o motor de voz (frases longas quebram nas virgulas)."""
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if not cleaned:
        return []
    out: list[str] = []
    for part in re.split(r"(?<=[.!?…])\s+", cleaned):
        part = part.strip()
        if not part:
            continue
        if len(part) <= 280:
            out.append(part)
            continue
        buf = ""
        for piece in re.split(r"(?<=[,;:])\s+", part):
            if buf and len(buf) + len(piece) + 1 > 260:
                out.append(buf)
                buf = piece
            else:
                buf = f"{buf} {piece}".strip()
        if buf:
            out.append(buf)
    return out


def words_from_sentences(timings: list[tuple[str, float, float]]) -> list[dict]:
    """Tempo de cada palavra dentro de cada frase, proporcional ao tamanho da palavra."""
    words: list[dict] = []
    for sentence, t0, t1 in timings:
        toks = sentence.split()
        if not toks:
            continue
        weights = [len(t) + 1 for t in toks]
        total = float(sum(weights))
        span = max(0.2, t1 - t0)
        cursor = t0
        for tok, w in zip(toks, weights):
            dur = span * w / total
            words.append({"word": tok, "start": round(cursor, 3), "end": round(cursor + dur, 3)})
            cursor += dur
    return words


def _write_wav(path: Path, pcm16: bytes, sample_rate: int) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16)


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


# ----------------------------------------------------------------------------- motores
_kokoro_lock = threading.Lock()
_kokoro = None
_piper_lock = threading.Lock()
_piper_cache: dict[str, object] = {}


def _kokoro_instance():
    global _kokoro
    if _kokoro is None:
        from kokoro_onnx import Kokoro

        d = models_dir() / "kokoro"
        _kokoro = Kokoro(str(d / "kokoro-v1.0.onnx"), str(d / "voices-v1.0.bin"))
    return _kokoro


def _synth_kokoro(text: str, voice: Voice, speed: float, out_wav: Path) -> list[dict]:
    import numpy as np

    sentences = split_sentences(text)
    if not sentences:
        raise VoiceError("Texto vazio para a narração.")
    with _kokoro_lock:
        engine = _kokoro_instance()
        chunks: list = []
        timings: list[tuple[str, float, float]] = []
        rate = 24000
        cursor = 0.0
        for sent in sentences:
            samples, rate = engine.create(sent, voice=voice.voice, speed=float(speed), lang="pt-br")
            arr = np.asarray(samples, dtype=np.float32)
            dur = len(arr) / float(rate)
            timings.append((sent, cursor, cursor + dur))
            chunks.append(arr)
            chunks.append(np.zeros(int(PAUSE_SECONDS * rate), dtype=np.float32))
            cursor += dur + PAUSE_SECONDS
    audio = np.concatenate(chunks)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    _write_wav(out_wav, pcm, rate)
    return words_from_sentences(timings)


def _piper_voice(voice: Voice):
    if voice.voice not in _piper_cache:
        try:
            from piper_tts import PiperVoice  # nome novo do pacote
        except ImportError:
            from piper import PiperVoice
        onnx = models_dir() / "piper" / f"{voice.voice}.onnx"
        _piper_cache[voice.voice] = PiperVoice.load(str(onnx), config_path=str(onnx.with_suffix(".onnx.json")))
    return _piper_cache[voice.voice]


def _synth_piper(text: str, voice: Voice, speed: float, out_wav: Path) -> list[dict]:
    try:
        from piper_tts.config import SynthesisConfig
    except ImportError:
        from piper.config import SynthesisConfig

    sentences = split_sentences(text)
    if not sentences:
        raise VoiceError("Texto vazio para a narração.")
    cfg = SynthesisConfig(length_scale=max(0.65, min(1.5, 1.0 / max(0.5, float(speed)))))
    timings: list[tuple[str, float, float]] = []
    cursor = 0.0
    with _piper_lock:
        engine = _piper_voice(voice)
        rate = int(engine.config.sample_rate)
        pause = bytes(int(PAUSE_SECONDS * rate) * 2)
        buf = bytearray()
        for sent in sentences:
            data = bytearray()
            for chunk in engine.synthesize(sent, syn_config=cfg):
                data.extend(chunk.audio_int16_bytes)
            dur = (len(data) // 2) / float(rate)
            timings.append((sent, cursor, cursor + dur))
            buf.extend(data)
            buf.extend(pause)
            cursor += dur + PAUSE_SECONDS
    _write_wav(out_wav, bytes(buf), rate)
    return words_from_sentences(timings)


async def _edge_stream(text: str, voice: Voice, speed: float, out_mp3: Path) -> list[dict]:
    import edge_tts

    pct = int(round((float(speed) - 1.0) * 100))
    comm = edge_tts.Communicate(text, voice.voice, rate=f"{pct:+d}%", boundary="WordBoundary")
    words: list[dict] = []
    with open(out_mp3, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                t0 = chunk["offset"] / 10_000_000.0
                words.append({"word": chunk["text"], "start": round(t0, 3),
                              "end": round(t0 + chunk["duration"] / 10_000_000.0, 3)})
    return words


def _synth_edge(text: str, voice: Voice, speed: float, out_wav: Path) -> list[dict]:
    from ..media.ffmpeg import run_ffmpeg

    mp3 = out_wav.with_suffix(".edge.mp3")
    try:
        words = asyncio.run(_edge_stream(re.sub(r"\s+", " ", text).strip(), voice, speed, mp3))
    except Exception as exc:  # noqa: BLE001  (rede, servico fora do ar)
        raise VoiceError(f"A voz online (Edge-TTS) falhou: {exc}. Verifique a internet ou use uma voz local.") \
            from exc
    if not mp3.exists() or mp3.stat().st_size < 1000:
        raise VoiceError("A voz online (Edge-TTS) não devolveu áudio.")
    run_ffmpeg(["-i", str(mp3), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(out_wav)])
    mp3.unlink(missing_ok=True)
    if not words:  # servico sem tempos por palavra: divide o texto inteiro pelo tempo total
        words = words_from_sentences([(text, 0.0, wav_duration(out_wav))])
    return words


def synthesize(text: str, voice_id: str, out_wav: Path, *, speed: float = 1.1,
               allow_online_fallback: bool = True) -> tuple[list[dict], float, str]:
    """Narra `text` em `out_wav` (WAV mono). Devolve (palavras com tempo, duracao em segundos, motor usado).

    Ordem de reserva como no Mark 3: Kokoro -> Piper (Faber) -> Edge-TTS (so se permitido)."""
    voice = get_voice(voice_id)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    chain: list[Voice] = [voice]
    if voice.engine == "kokoro":
        chain.append(VOICE_BY_ID["piper:pt_BR-faber-medium"])
    if voice.engine != "edge" and allow_online_fallback:
        chain.append(VOICE_BY_ID["edge:pt-BR-FranciscaNeural" if voice.gender == "F" else "edge:pt-BR-AntonioNeural"])
    errors: list[str] = []
    for v in chain:
        try:
            ensure_models(v)
            if v.engine == "kokoro":
                words = _synth_kokoro(text, v, speed, out_wav)
            elif v.engine == "piper":
                words = _synth_piper(text, v, speed, out_wav)
            else:
                words = _synth_edge(text, v, speed, out_wav)
            dur = wav_duration(out_wav)
            if dur < 0.3:
                raise VoiceError("a narração saiu vazia")
            if v is not voice:
                log.warning("voz %s falhou; narrado com %s", voice.id, v.id)
            return words, dur, v.label + (" (online)" if v.online else " (offline)")
        except Exception as exc:  # noqa: BLE001
            log.warning("voz %s falhou: %s", v.id, exc)
            errors.append(f"{v.label}: {exc}")
    raise VoiceError("Nenhuma voz conseguiu narrar o texto. " + " | ".join(errors)[:900])
