import os
import wave
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np

from app.core.config import WHISPER_MODELS_DIR, load_settings
from app.core.hardware import HardwareProfile, detect_hardware
from app.core.logger import get_logger

logger = get_logger("transcriber")


def transcribe_audio(
    wav_path: Path,
    language: Optional[str] = "pt",
    model_override: Optional[str] = None,
    hw: Optional[HardwareProfile] = None,
) -> List[Dict]:
    from faster_whisper import WhisperModel

    hw = hw or detect_hardware()
    settings = load_settings()
    pref_model = (model_override or settings.get("whisper_model") or "auto").strip()
    whisper_size = hw.whisper_recommended_model if pref_model == "auto" else pref_model

    with wave.open(str(wav_path), "rb") as wf:
        n_frames = wf.getnframes()
        if n_frames == 0:
            return []
        raw = wf.readframes(n_frames)
        audio_array = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    device = hw.whisper_device
    compute_type = hw.whisper_compute_type
    download_root = str(WHISPER_MODELS_DIR)
    lang_arg = None if (not language or language == "auto") else language

    logger.info("Iniciando Whisper '%s' em device=%s (%s)", whisper_size, device, compute_type)
    try:
        model = WhisperModel(
            whisper_size,
            device=device,
            compute_type=compute_type,
            cpu_threads=os.cpu_count() or 4,
            download_root=download_root,
        )
        segments, _ = model.transcribe(
            audio_array,
            language=lang_arg,
            word_timestamps=True,
            vad_filter=True,
        )
        seg_list = list(segments)
    except Exception as exc:
        if device != "cpu":
            logger.warning("Whisper em %s falhou (%s). Alternando para CPU int8.", device, exc)
            model = WhisperModel(
                whisper_size,
                device="cpu",
                compute_type="int8",
                cpu_threads=os.cpu_count() or 4,
                download_root=download_root,
            )
            segments, _ = model.transcribe(
                audio_array,
                language=lang_arg,
                word_timestamps=True,
                vad_filter=True,
            )
            seg_list = list(segments)
        else:
            raise RuntimeError(f"Falha na transcrição Faster-Whisper: {exc}") from exc

    words: List[Dict] = []
    for seg in seg_list:
        if seg.words:
            for w in seg.words:
                txt = w.word.strip()
                if txt:
                    words.append({"word": txt, "start": float(w.start), "end": float(w.end)})
    logger.info("Transcrição concluída: %d palavras extraídas.", len(words))
    return words
