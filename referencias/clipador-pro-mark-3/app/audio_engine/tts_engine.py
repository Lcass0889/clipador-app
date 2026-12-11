import asyncio
import re
import subprocess
import threading
import wave
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import requests

from app.core.config import FFMPEG_EXE, TTS_MODELS_DIR
from app.core.logger import get_logger
from app.core.security import check_disk_space

logger = get_logger("tts_engine")
_PIPER_LOCK = threading.Lock()

VOICE_CATALOG: Dict[str, Dict[str, str]] = {
    "Dora — Local Kokoro (Feminina PT-BR | Offline)": {
        "engine": "kokoro",
        "voice_id": "pf_dora",
        "gender": "F",
        "mode": "Local (Offline)",
        "base_wpm": "148",
    },
    "Alex — Local Kokoro (Masculina PT-BR | Offline)": {
        "engine": "kokoro",
        "voice_id": "pm_alex",
        "gender": "M",
        "mode": "Local (Offline)",
        "base_wpm": "146",
    },
    "Santa — Local Kokoro (Masculina Grave PT-BR | Offline)": {
        "engine": "kokoro",
        "voice_id": "pm_santa",
        "gender": "M",
        "mode": "Local (Offline)",
        "base_wpm": "142",
    },
    "Faber — Local Piper (Masculina PT-BR | Offline Rápida)": {
        "engine": "piper",
        "voice_id": "pt_BR-faber-medium",
        "gender": "M",
        "mode": "Local (Offline)",
        "base_wpm": "152",
    },
    "Cadu — Local Piper (Masculina PT-BR | Offline Rápida)": {
        "engine": "piper",
        "voice_id": "pt_BR-cadu-medium",
        "gender": "M",
        "mode": "Local (Offline)",
        "base_wpm": "152",
    },
    "Jeff — Local Piper (Masculina Grave PT-BR | Offline Rápida)": {
        "engine": "piper",
        "voice_id": "pt_BR-jeff-medium",
        "gender": "M",
        "mode": "Local (Offline)",
        "base_wpm": "148",
    },
    "Antônio — Online Edge-TTS (Masculina Grave | Requer Internet)": {
        "engine": "edge",
        "voice_id": "pt-BR-AntonioNeural",
        "gender": "M",
        "mode": "Online (Microsoft Edge)",
        "base_wpm": "155",
    },
    "Francisca — Online Edge-TTS (Feminina Expressiva | Requer Internet)": {
        "engine": "edge",
        "voice_id": "pt-BR-FranciscaNeural",
        "gender": "F",
        "mode": "Online (Microsoft Edge)",
        "base_wpm": "155",
    },
    "Thalita — Online Edge-TTS (Feminina Jovem | Requer Internet)": {
        "engine": "edge",
        "voice_id": "pt-BR-ThalitaNeural",
        "gender": "F",
        "mode": "Online (Microsoft Edge)",
        "base_wpm": "158",
    },
}

_KOKORO_MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx"
_KOKORO_VOICES_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

_PIPER_BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR"
_PIPER_VOICES_MAP = {
    "pt_BR-faber-medium": (
        f"{_PIPER_BASE_URL}/faber/medium/pt_BR-faber-medium.onnx",
        f"{_PIPER_BASE_URL}/faber/medium/pt_BR-faber-medium.onnx.json",
    ),
    "pt_BR-cadu-medium": (
        f"{_PIPER_BASE_URL}/cadu/medium/pt_BR-cadu-medium.onnx",
        f"{_PIPER_BASE_URL}/cadu/medium/pt_BR-cadu-medium.onnx.json",
    ),
    "pt_BR-jeff-medium": (
        f"{_PIPER_BASE_URL}/jeff/medium/pt_BR-jeff-medium.onnx",
        f"{_PIPER_BASE_URL}/jeff/medium/pt_BR-jeff-medium.onnx.json",
    ),
}


def get_voice_choices() -> List[str]:
    return list(VOICE_CATALOG.keys())


def estimate_wpm(voice_label: str, speed: float = 1.12) -> float:
    meta = VOICE_CATALOG.get(voice_label) or next(iter(VOICE_CATALOG.values()))
    base = float(meta.get("base_wpm", "148"))
    return max(95.0, min(230.0, base * float(speed)))


def _download_file(url: str, dest: Path, min_bytes: int = 1024) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    logger.info("Baixando asset TTS: %s -> %s", url, dest.name)
    with requests.get(url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)
    if not tmp.exists() or tmp.stat().st_size < min_bytes:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Download incompleto ou corrompido: {dest.name}")
    tmp.replace(dest)


def ensure_kokoro_assets() -> Tuple[Path, Path]:
    k_dir = TTS_MODELS_DIR / "kokoro"
    model_path = k_dir / "kokoro-v1.0.onnx"
    voices_path = k_dir / "voices-v1.0.bin"
    if not model_path.exists() or model_path.stat().st_size < 50_000_000:
        ok, free_gb = check_disk_space(k_dir, min_free_gb=1.0)
        if not ok:
            raise RuntimeError(f"Espaço insuficiente ({free_gb:.1f} GB) para baixar modelo Kokoro (~340 MB).")
        _download_file(_KOKORO_MODEL_URL, model_path, min_bytes=50_000_000)
    if not voices_path.exists() or voices_path.stat().st_size < 1_000_000:
        _download_file(_KOKORO_VOICES_URL, voices_path, min_bytes=1_000_000)
    return model_path, voices_path


def ensure_piper_assets(voice_id: str) -> Tuple[Path, Path]:
    if voice_id not in _PIPER_VOICES_MAP:
        raise ValueError(f"Voz Piper desconhecida: {voice_id}")
    p_dir = TTS_MODELS_DIR / "piper"
    onnx_path = p_dir / f"{voice_id}.onnx"
    json_path = p_dir / f"{voice_id}.onnx.json"
    onnx_url, json_url = _PIPER_VOICES_MAP[voice_id]
    if not onnx_path.exists() or onnx_path.stat().st_size < 10_000_000:
        ok, free_gb = check_disk_space(p_dir, min_free_gb=0.5)
        if not ok:
            raise RuntimeError(f"Espaço insuficiente ({free_gb:.1f} GB) para baixar voz Piper (~65 MB).")
        _download_file(onnx_url, onnx_path, min_bytes=10_000_000)
    if not json_path.exists() or json_path.stat().st_size < 500:
        _download_file(json_url, json_path, min_bytes=500)
    return onnx_path, json_path


def _split_sentences(text: str) -> List[str]:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    parts = re.split(r"(?<=[.!?…])\s+", cleaned)
    sentences: List[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        # Quebra frases muito longas (>280 chars) por virgula para respeitar limite de fonemas
        if len(p) > 280:
            subparts = re.split(r"(?<=[,;:])\s+", p)
            buf = ""
            for sp in subparts:
                if len(buf) + len(sp) + 1 <= 260:
                    buf = f"{buf} {sp}".strip()
                else:
                    if buf:
                        sentences.append(buf)
                    buf = sp
            if buf:
                sentences.append(buf)
        else:
            sentences.append(p)
    return sentences


def _write_pcm_to_wav(samples: np.ndarray, sample_rate: int, out_wav: Path) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm16 = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())


def _wav_to_mp3_and_16k(wav_path: Path, out_mp3: Path, wav_16k: Path) -> float:
    res = subprocess.run(
        [FFMPEG_EXE, "-y", "-i", str(wav_path), "-c:a", "libmp3lame", "-b:a", "192k", str(out_mp3)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg falhou ao converter WAV->MP3: {res.stderr[-300:]}")

    res16 = subprocess.run(
        [FFMPEG_EXE, "-y", "-i", str(wav_path), "-ac", "1", "-ar", "16000", "-f", "wav", str(wav_16k)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if res16.returncode != 0:
        raise RuntimeError(f"FFmpeg falhou ao gerar WAV 16kHz: {res16.stderr[-300:]}")

    with wave.open(str(wav_16k), "rb") as wf:
        return wf.getnframes() / float(wf.getframerate())


def _align_words_with_whisper(wav_16k: Path, fallback_sentences: List[Tuple[str, float, float]]) -> List[Dict]:
    try:
        from app.audio_engine.transcriber import transcribe_audio
        aligned = transcribe_audio(wav_16k, language="pt", model_override="base")
        if aligned and len(aligned) >= 5:
            return aligned
    except Exception as exc:
        logger.warning("Alinhamento Whisper no TTS falhou (%s). Usando sincronização por frase.", exc)

    words: List[Dict] = []
    for sent_txt, s_start, s_end in fallback_sentences:
        toks = sent_txt.split()
        if not toks:
            continue
        dur = max(0.2, s_end - s_start)
        step = dur / len(toks)
        for idx, tok in enumerate(toks):
            words.append({"word": tok, "start": s_start + idx * step, "end": s_start + (idx + 1) * step})
    return words


def _synthesize_kokoro(text: str, voice_id: str, speed: float, out_mp3: Path, work_dir: Path) -> Tuple[List[Dict], float]:
    from kokoro_onnx import Kokoro

    model_path, voices_path = ensure_kokoro_assets()
    kokoro = Kokoro(str(model_path), str(voices_path))
    sentences = _split_sentences(text)
    if not sentences:
        raise ValueError("Texto vazio para síntese de voz.")

    chunks: List[np.ndarray] = []
    sent_timings: List[Tuple[str, float, float]] = []
    sample_rate = 24000
    cursor_s = 0.0
    pause_samples = np.zeros(int(0.14 * sample_rate), dtype=np.float32)

    for sent in sentences:
        samples, sr = kokoro.create(sent, voice=voice_id, speed=float(speed), lang="pt-br")
        sample_rate = sr
        arr = np.asarray(samples, dtype=np.float32)
        dur = len(arr) / float(sr)
        sent_timings.append((sent, cursor_s, cursor_s + dur))
        chunks.append(arr)
        chunks.append(pause_samples)
        cursor_s += dur + (len(pause_samples) / float(sr))

    full_audio = np.concatenate(chunks)
    raw_wav = work_dir / f"{out_mp3.stem}_kokoro.wav"
    wav_16k = work_dir / f"{out_mp3.stem}_16k.wav"
    _write_pcm_to_wav(full_audio, sample_rate, raw_wav)
    total_dur = _wav_to_mp3_and_16k(raw_wav, out_mp3, wav_16k)
    words = _align_words_with_whisper(wav_16k, sent_timings)
    return words, total_dur


def _synthesize_piper(text: str, voice_id: str, speed: float, out_mp3: Path, work_dir: Path) -> Tuple[List[Dict], float]:
    from piper import PiperVoice
    from piper.config import SynthesisConfig

    onnx_path, json_path = ensure_piper_assets(voice_id)
    sentences = _split_sentences(text)
    if not sentences:
        raise ValueError("Texto vazio para síntese de voz.")

    length_scale = max(0.65, min(1.5, 1.0 / max(0.5, float(speed))))
    syn_cfg = SynthesisConfig(length_scale=length_scale)

    raw_wav = work_dir / f"{out_mp3.stem}_piper.wav"
    wav_16k = work_dir / f"{out_mp3.stem}_16k.wav"
    sent_timings: List[Tuple[str, float, float]] = []
    cursor_s = 0.0

    with _PIPER_LOCK:
        voice = PiperVoice.load(str(onnx_path), config_path=str(json_path))
        sr = voice.config.sample_rate
        with wave.open(str(raw_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            for sent in sentences:
                sent_bytes = bytearray()
                for chunk in voice.synthesize(sent, syn_config=syn_cfg):
                    sent_bytes.extend(chunk.audio_int16_bytes)
                n_samples = len(sent_bytes) // 2
                dur = n_samples / float(sr)
                sent_timings.append((sent, cursor_s, cursor_s + dur))
                wf.writeframes(bytes(sent_bytes))
                # Pequena pausa natural de 120ms entre frases
                pause = bytes(int(0.12 * sr) * 2)
                wf.writeframes(pause)
                cursor_s += dur + 0.12

    total_dur = _wav_to_mp3_and_16k(raw_wav, out_mp3, wav_16k)
    words = _align_words_with_whisper(wav_16k, sent_timings)
    return words, total_dur


async def _synthesize_edge_async(text: str, voice_id: str, speed: float, out_mp3: Path) -> List[Dict]:
    import edge_tts

    pct = int(round((float(speed) - 1.0) * 100))
    rate_str = f"{pct:+d}%"
    communicate = edge_tts.Communicate(text, voice_id, rate=rate_str, pitch="+2Hz")
    word_timings: List[Dict] = []
    with open(out_mp3, "wb") as audio_file:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_file.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start_s = chunk["offset"] / 10_000_000.0
                dur_s = chunk["duration"] / 10_000_000.0
                word_timings.append({
                    "word": chunk["text"],
                    "start": start_s,
                    "end": start_s + dur_s,
                })
    return word_timings


def synthesize_narration(
    text: str,
    voice_label: str,
    out_mp3: Path,
    work_dir: Path,
    speed: float = 1.12,
    allow_online_fallback: bool = False,
) -> Tuple[List[Dict], float, str]:
    """
    Sintetiza narracao em PT-BR com motor local (Kokoro/Piper) ou Edge-TTS (online opcional).
    Retorna (word_timings, duracao_segundos, motor_usado).
    """
    meta = VOICE_CATALOG.get(voice_label) or next(iter(VOICE_CATALOG.values()))
    engine = meta["engine"]
    voice_id = meta["voice_id"]

    if engine == "kokoro":
        try:
            words, dur = _synthesize_kokoro(text, voice_id, speed, out_mp3, work_dir)
            return words, dur, f"Local Kokoro ({voice_id})"
        except Exception as exc:
            logger.error("Kokoro falhou (%s). Tentando Piper local...", exc)
            try:
                fallback_piper = "pt_BR-faber-medium"
                words, dur = _synthesize_piper(text, fallback_piper, speed, out_mp3, work_dir)
                return words, dur, f"Local Piper fallback ({fallback_piper})"
            except Exception as exc2:
                if allow_online_fallback:
                    logger.warning("TTS local falhou (%s). Usando Edge-TTS online fallback.", exc2)
                    edge_v = "pt-BR-FranciscaNeural" if meta["gender"] == "F" else "pt-BR-AntonioNeural"
                    words = asyncio.run(_synthesize_edge_async(text, edge_v, speed, out_mp3))
                    from app.video_engine.ffmpeg_utils import get_media_duration
                    return words, get_media_duration(out_mp3), f"Online Edge-TTS fallback ({edge_v})"
                raise RuntimeError(f"Falha no TTS local (Kokoro/Piper): {exc} | {exc2}") from exc2

    elif engine == "piper":
        try:
            words, dur = _synthesize_piper(text, voice_id, speed, out_mp3, work_dir)
            return words, dur, f"Local Piper ({voice_id})"
        except Exception as exc:
            if allow_online_fallback:
                logger.warning("Piper falhou (%s). Usando Edge-TTS online fallback.", exc)
                words = asyncio.run(_synthesize_edge_async(text, "pt-BR-AntonioNeural", speed, out_mp3))
                from app.video_engine.ffmpeg_utils import get_media_duration
                return words, get_media_duration(out_mp3), "Online Edge-TTS fallback"
            raise RuntimeError(f"Falha no TTS local Piper ({voice_id}): {exc}") from exc

    elif engine == "edge":
        words = asyncio.run(_synthesize_edge_async(text, voice_id, speed, out_mp3))
        from app.video_engine.ffmpeg_utils import get_media_duration
        dur = get_media_duration(out_mp3)
        if not words:
            toks = text.split()
            step = dur / max(1, len(toks))
            words = [{"word": w, "start": i * step, "end": (i + 1) * step} for i, w in enumerate(toks)]
        return words, dur, f"Online Edge-TTS ({voice_id})"

    raise ValueError(f"Motor TTS não suportado: {engine}")
