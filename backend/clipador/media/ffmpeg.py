"""Camada fina sobre FFmpeg/ffprobe: inspecao, execucao com progresso e cancelamento."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..config import get_settings

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FFmpegError(RuntimeError):
    def __init__(self, summary: str, log: str = ""):
        super().__init__(summary)
        self.summary = summary
        self.log = log


class Cancelled(Exception):
    pass


@dataclass
class MediaInfo:
    duration: float
    width: int
    height: int
    fps: float
    has_video: bool
    has_audio: bool
    video_codec: str
    audio_codec: str
    size_bytes: int
    format_name: str
    rotation: int = 0

    @property
    def display_size(self) -> tuple[int, int]:
        if self.rotation in (90, 270):
            return self.height, self.width
        return self.width, self.height


def _parse_rate(value: str) -> float:
    try:
        if "/" in value:
            num, den = value.split("/")
            return float(num) / float(den) if float(den) else 0.0
        return float(value)
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(path: str | Path) -> MediaInfo:
    cmd = [
        get_settings().ffprobe(), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=CREATE_NO_WINDOW)
    if proc.returncode != 0:
        raise FFmpegError("o arquivo não é um vídeo válido ou está corrompido.", proc.stderr[-2000:])
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and s.get("disposition", {}).get("attached_pic", 0) == 0), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(fmt.get("duration") or (video or {}).get("duration") or 0.0)
    rotation = 0
    if video:
        for side in video.get("side_data_list", []) or []:
            if "rotation" in side:
                rotation = int(abs(float(side["rotation"]))) % 360
    fps = 0.0
    if video:
        fps = _parse_rate(video.get("avg_frame_rate", "0")) or _parse_rate(video.get("r_frame_rate", "0"))
        if fps > 240:
            # taxa variável (gravação de tela, MediaRecorder): o número é a base de tempo do Matroska (1000/1),
            # não quadros por segundo. Análise e render forçam uma taxa constante com o filtro fps.
            fps = 0.0
    return MediaInfo(
        duration=duration,
        width=int((video or {}).get("width") or 0),
        height=int((video or {}).get("height") or 0),
        fps=fps,
        has_video=video is not None,
        has_audio=audio is not None,
        video_codec=(video or {}).get("codec_name", ""),
        audio_codec=(audio or {}).get("codec_name", ""),
        size_bytes=int(fmt.get("size") or 0),
        format_name=fmt.get("format_name", ""),
        rotation=rotation,
    )


def run_ffmpeg(
    args: list[str],
    *,
    duration: float | None = None,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    cwd: str | Path | None = None,
    timeout: float | None = None,
) -> str:
    """Executa o FFmpeg. `args` nao inclui o executavel. Devolve o log (stderr)."""
    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(cwd) if cwd else None,
        text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
    )
    stderr_lines: list[str] = []

    def _drain() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_lines.append(line)
            if len(stderr_lines) > 400:
                del stderr_lines[:200]

    t = threading.Thread(target=_drain, daemon=True)
    t.start()

    cancelled = False
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                if on_progress and duration:
                    try:
                        us = int(line.split("=", 1)[1])
                        on_progress(max(0.0, min(1.0, us / 1_000_000 / duration)))
                    except ValueError:
                        pass
                if is_cancelled and is_cancelled():
                    cancelled = True
                    break
    except Cancelled:
        cancelled = True
    except Exception:
        proc.kill()
        proc.wait()
        raise
    if cancelled:
        proc.kill()
        proc.wait()
        raise Cancelled()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise FFmpegError("o processamento excedeu o tempo limite.") from None
    t.join(timeout=5)
    log = "".join(stderr_lines)
    if proc.returncode != 0:
        raise FFmpegError(_summarize(log), log[-4000:])
    return log


def _summarize(log: str) -> str:
    lines = [ln.strip() for ln in log.splitlines() if ln.strip()]
    interesting = [ln for ln in lines if any(k in ln.lower() for k in
                   ("error", "invalid", "no such", "failed", "unable", "not found", "cannot", "unknown"))]
    picked = (interesting or lines)[-2:]
    return " | ".join(picked)[:400] if picked else "erro desconhecido."


def run_capture(args: list[str], *, cwd: str | Path | None = None, timeout: float | None = 600) -> tuple[int, str]:
    """Roda o FFmpeg e devolve (codigo, stderr). Para filtros de analise que escrevem no log."""
    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-y", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=str(cwd) if cwd else None, timeout=timeout, creationflags=CREATE_NO_WINDOW)
    return proc.returncode, proc.stderr


@lru_cache
def pick_video_encoder() -> str:
    """Usa NVENC quando realmente funciona; senao, libx264."""
    wanted = get_settings().video_encoder
    if wanted in ("h264_nvenc", "libx264"):
        return wanted
    code, _ = run_capture([
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.2",
        "-c:v", "h264_nvenc", "-f", "null", "-",
    ], timeout=30)
    return "h264_nvenc" if code == 0 else "libx264"


def encoder_args(fps: int, quality: str = "final") -> list[str]:
    enc = pick_video_encoder()
    gop = str(fps * 2)
    if enc == "h264_nvenc":
        cq = "20" if quality == "final" else "27"
        preset = "p5" if quality == "final" else "p2"
        return ["-c:v", "h264_nvenc", "-preset", preset, "-rc", "vbr", "-cq", cq, "-b:v", "0",
                "-maxrate", "14M", "-bufsize", "28M", "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", gop,
                "-bf", "2"]
    crf = "19" if quality == "final" else "26"
    preset = "veryfast" if quality == "final" else "ultrafast"
    return ["-c:v", "libx264", "-preset", preset, "-crf", crf, "-maxrate", "14M", "-bufsize", "28M",
            "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", gop, "-bf", "2"]


def extract_frame(src: str | Path, t: float, out: str | Path, *, width: int | None = None) -> None:
    vf = ["-vf", f"scale={width}:-2"] if width else []
    code, err = run_capture(["-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1", *vf,
                             "-q:v", "3", str(out)], timeout=120)
    if code != 0 or not Path(out).exists():
        raise FFmpegError("não foi possível extrair um quadro do vídeo.", err[-1500:])
