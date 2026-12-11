import subprocess
import wave
from pathlib import Path
from typing import Set, Tuple

import numpy as np

from app.core.config import FFMPEG_EXE
from app.core.logger import get_logger

logger = get_logger("audio_analyzer")


def extract_wav_and_analyze_audio(video_path: Path, work_dir: Path) -> Tuple[Path, Set[int]]:
    work_dir.mkdir(parents=True, exist_ok=True)
    wav_path = work_dir / f"{video_path.stem}_16k.wav"
    cmd = [
        FFMPEG_EXE, "-y", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", str(wav_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0 or not wav_path.exists():
        raise RuntimeError(f"FFmpeg falhou ao extrair áudio de {video_path.name}: {res.stderr[-400:]}")

    with wave.open(str(wav_path), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        if n_frames == 0:
            logger.warning("Arquivo %s não possui amostras de áudio.", video_path.name)
            return wav_path, set()
        raw = wf.readframes(n_frames)
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    sec_rms = {}
    total_secs = int(len(samples) // sr)
    rms_list = []
    for s in range(total_secs):
        chunk = samples[s * sr : (s + 1) * sr]
        val = float(np.sqrt(np.mean(chunk ** 2))) if len(chunk) > 0 else 0.0
        sec_rms[s] = val
        rms_list.append(val)

    mean_rms = float(np.mean(rms_list)) if rms_list else 0.01
    std_rms = float(np.std(rms_list)) if rms_list else 0.01
    peaks = {s for s, val in sec_rms.items() if val >= (mean_rms + 1.5 * std_rms)}
    logger.info("Áudio analisado (%ds): %d picos de energia detectados.", total_secs, len(peaks))
    return wav_path, peaks
