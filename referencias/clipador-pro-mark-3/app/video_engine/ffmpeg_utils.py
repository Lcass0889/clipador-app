import json
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from app.core.config import DARK_BG_DIR, FFMPEG_EXE, FFPROBE_EXE, VIDEO_EXTS
from app.core.logger import get_logger

logger = get_logger("ffmpeg_utils")


@dataclass
class MediaInfo:
    valid: bool
    duration: float
    width: int
    height: int
    has_video: bool
    has_audio: bool
    error: str = ""


def run_ffmpeg(cmd: List[str], cwd: Optional[Path] = None, timeout: int = 3600) -> None:
    logger.debug("Executando FFmpeg: %s", " ".join(cmd))
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if res.returncode != 0:
        err_tail = res.stderr[-600:].strip() if res.stderr else "Erro desconhecido no FFmpeg."
        logger.error("FFmpeg falhou (code=%d): %s", res.returncode, err_tail)
        raise RuntimeError(f"Erro FFmpeg: {err_tail}")


def probe_media(media_path: Path) -> MediaInfo:
    if not media_path.exists() or media_path.stat().st_size == 0:
        return MediaInfo(False, 0.0, 0, 0, False, False, "Arquivo inexistente ou vazio.")
    cmd = [
        FFPROBE_EXE, "-v", "error",
        "-show_format", "-show_streams", "-of", "json", str(media_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if res.returncode != 0:
        return MediaInfo(False, 0.0, 0, 0, False, False, res.stderr.strip() or "FFprobe falhou.")
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError as exc:
        return MediaInfo(False, 0.0, 0, 0, False, False, f"Saída JSON inválida do FFprobe: {exc}")

    streams = data.get("streams", [])
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    dur_raw = data.get("format", {}).get("duration")
    try:
        dur = float(dur_raw) if dur_raw is not None else 0.0
    except ValueError:
        dur = 0.0

    w = int(v_streams[0].get("width", 0)) if v_streams else 0
    h = int(v_streams[0].get("height", 0)) if v_streams else 0
    valid = dur > 0.1 and (len(v_streams) > 0 or len(a_streams) > 0)
    return MediaInfo(valid, dur, w, h, len(v_streams) > 0, len(a_streams) > 0)


def get_media_duration(media_path: Path) -> float:
    return probe_media(media_path).duration


def concat_audio_files(audio_paths: List[Path], out_mp3: Path, work_dir: Path) -> float:
    if not audio_paths:
        raise ValueError("Nenhum arquivo de áudio fornecido para concatenação.")
    list_txt = work_dir / f"{out_mp3.stem}_concat.txt"
    lines = []
    for p in audio_paths:
        safe_p = str(p.resolve()).replace("'", "'\\''")
        lines.append(f"file '{safe_p}'")
    list_txt.write_text("\n".join(lines), encoding="utf-8")

    run_ffmpeg([
        FFMPEG_EXE, "-y", "-f", "concat", "-safe", "0", "-i", str(list_txt),
        "-c:a", "libmp3lame", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        str(out_mp3),
    ])
    return get_media_duration(out_mp3)


def build_long_background_video(
    target_dur: float,
    out_bg_path: Path,
    work_dir: Path,
    is_vertical: bool = False,
) -> None:
    """
    Monta video de fundo continuo com resolucao, fps e pixel format uniformes (H.264 yuv420p),
    tratando arquivos de resolucoes/codecs diferentes ou corrompidos em Fundos_Dark.
    """
    w_out, h_out = (1080, 1920) if is_vertical else (1920, 1080)
    raw_files = (
        [f for f in DARK_BG_DIR.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
        if DARK_BG_DIR.exists()
        else []
    )

    valid_files: List[tuple[Path, float]] = []
    for f in raw_files:
        info = probe_media(f)
        if info.valid and info.has_video and info.duration >= 1.5:
            valid_files.append((f, info.duration))
        else:
            logger.warning("Fundo ignorado (inválido/corrompido): %s (%s)", f.name, info.error)

    if valid_files:
        random.shuffle(valid_files)
        norm_cache: dict[Path, Path] = {}
        norm_dir = work_dir / f"bg_norm_{'v' if is_vertical else 'h'}"
        norm_dir.mkdir(parents=True, exist_ok=True)

        concat_lines: List[str] = []
        acc_dur = 0.0
        idx = 0
        while acc_dur < target_dur + 2.0 and idx < 400:
            src_path, src_dur = valid_files[idx % len(valid_files)]
            if src_path not in norm_cache:
                norm_file = norm_dir / f"norm_{len(norm_cache):03d}.mp4"
                vf = (
                    f"scale={w_out}:{h_out}:force_original_aspect_ratio=increase,"
                    f"crop={w_out}:{h_out},setsar=1,fps=30,eq=brightness=-0.06,format=yuv420p"
                )
                run_ffmpeg([
                    FFMPEG_EXE, "-y", "-i", str(src_path),
                    "-an", "-vf", vf,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    str(norm_file),
                ])
                norm_cache[src_path] = norm_file

            safe_p = str(norm_cache[src_path].resolve()).replace("'", "'\\''")
            concat_lines.append(f"file '{safe_p}'")
            acc_dur += src_dur
            idx += 1

        concat_txt = work_dir / f"concat_{'v' if is_vertical else 'h'}.txt"
        concat_txt.write_text("\n".join(concat_lines), encoding="utf-8")
        run_ffmpeg([
            FFMPEG_EXE, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-t", f"{target_dur:.3f}",
            "-c:v", "copy", "-movflags", "+faststart",
            str(out_bg_path),
        ])
    else:
        logger.info("Nenhum vídeo válido em Fundos_Dark; gerando fundo procedural %dx%d.", w_out, h_out)
        run_ffmpeg([
            FFMPEG_EXE, "-y", "-f", "lavfi",
            "-i", (
                f"geq=r='15+20*sin(X/90+T*2)':g='12+15*cos(Y/90+T*1.5)':"
                f"b='35+35*sin((X+Y)/120+T*2.5)':s={w_out}x{h_out}:r=30"
            ),
            "-t", f"{target_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_bg_path),
        ])


def render_dual_clips(
    video_path: Path,
    start_s: float,
    end_s: float,
    bg_style: str,
    cam_crop: Optional[str],
    ass_path: Path,
    out_comleg: Path,
    out_semleg: Path,
) -> None:
    dur = max(1.0, end_s - start_s)
    info = probe_media(video_path)
    if not info.valid or not info.has_video:
        raise RuntimeError(f"Vídeo de entrada inválido ou sem trilha de vídeo: {video_path.name}")

    if cam_crop:
        base_filter = (
            "[0:v]split=2[cam_src][game_src];"
            f"[cam_src]{cam_crop},scale=1080:760:force_original_aspect_ratio=increase,crop=1080:760,setsar=1[top_cam];"
            "[game_src]scale=1080:1160:force_original_aspect_ratio=increase,crop=1080:1160,setsar=1[bot_game];"
            "[top_cam][bot_game]vstack=inputs=2,fps=30,format=yuv420p[base_v]"
        )
    elif bg_style == "Vídeo Duplicado com Blur":
        base_filter = (
            "[0:v]split=2[bg][fg];"
            "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5,eq=brightness=-0.12[bg_blur];"
            "[fg]scale=1080:608:force_original_aspect_ratio=decrease[fg_scaled];"
            "[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30,format=yuv420p[base_v]"
        )
    else:
        base_filter = (
            f"color=c=black:s=1080x1920:r=30:d={dur:.3f}[bg_black];"
            "[0:v]scale=1080:608:force_original_aspect_ratio=decrease[fg_scaled];"
            "[bg_black][fg_scaled]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[base_v]"
        )

    audio_args = ["-map", "0:a", "-c:a", "aac", "-b:a", "192k", "-ar", "44100"] if info.has_audio else ["-an"]

    cmd_sem = [
        FFMPEG_EXE, "-y", "-ss", f"{start_s:.3f}", "-t", f"{dur:.3f}",
        "-i", str(video_path.resolve()),
        "-filter_complex", base_filter,
        "-map", "[base_v]", *audio_args,
        "-c:v", "libx264", "-crf", "19", "-preset", "medium", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(out_semleg.resolve()),
    ]
    run_ffmpeg(cmd_sem)

    com_filter = base_filter + f";[base_v]ass='{ass_path.name}'[out_v]"
    cmd_com = [
        FFMPEG_EXE, "-y", "-ss", f"{start_s:.3f}", "-t", f"{dur:.3f}",
        "-i", str(video_path.resolve()),
        "-filter_complex", com_filter,
        "-map", "[out_v]", *audio_args,
        "-c:v", "libx264", "-crf", "19", "-preset", "medium", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        str(out_comleg.resolve()),
    ]
    run_ffmpeg(cmd_com, cwd=ass_path.parent)


def mux_video_audio_ass(
    bg_video: Path,
    audio_path: Path,
    ass_path: Path,
    out_mp4: Path,
    bg_seek: float = 0.0,
    audio_seek: float = 0.0,
    duration: Optional[float] = None,
    crf: int = 20,
    preset: str = "veryfast",
) -> None:
    cmd = [FFMPEG_EXE, "-y"]
    if bg_seek > 0:
        cmd.extend(["-ss", f"{bg_seek:.3f}"])
    if duration is not None:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-i", str(bg_video.resolve())])

    if audio_seek > 0:
        cmd.extend(["-ss", f"{audio_seek:.3f}"])
    if duration is not None:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-i", str(audio_path.resolve())])

    cmd.extend([
        "-vf", f"ass='{ass_path.name}',format=yuv420p",
        "-map", "0:v", "-map", "1:a",
        "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
        "-movflags", "+faststart", "-shortest",
        str(out_mp4.resolve()),
    ])
    run_ffmpeg(cmd, cwd=ass_path.parent)
