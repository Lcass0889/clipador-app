"""Montagem dos videos da historia (trazida do Clipador Pro Mark 3, video_engine/ffmpeg_utils.py e subtitles.py).

- fundo: os videos enviados em "Fundos das histórias" (gameplay, ASMR...) normalizados para a mesma
  resolucao e emendados em loop; sem nenhum, um degrade escuro animado gerado pelo FFmpeg;
- legenda palavra a palavra em ASS (estilos do Mark 3: karaoke de 3 palavras, 1 palavra, frase, sem destaque);
- titulo no comeco do video completo; gancho e chamada "historia completa no canal" nos cortes;
- marca d'agua anti-roubo de Configuracoes.
"""

from __future__ import annotations

import logging
import random
import shutil
from collections.abc import Callable
from pathlib import Path

from ..config import get_settings
from ..media.captions import FONT_FILES
from ..media.ffmpeg import encoder_args, probe, run_ffmpeg
from ..media.watermark import Watermark, events as watermark_events, style_line as watermark_style

log = logging.getLogger("clipador.stories.render")

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
CAPTION_STYLES = {
    "karaoke": ("Karaokê (3 palavras, a falada em destaque)", 3, True),
    "one": ("Uma palavra por vez", 1, True),
    "phrase": ("Frase (5 palavras)", 5, True),
    "plain": ("Sem destaque de cor", 3, False),
}
FONT = "Anton"


def list_backgrounds() -> list[Path]:
    d = get_settings().story_backgrounds_dir
    if not d.is_dir():
        return []
    return sorted((p for p in d.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS),
                  key=lambda p: p.name.lower())


def copy_fonts(work: Path) -> None:
    fonts = work / "fonts"
    fonts.mkdir(parents=True, exist_ok=True)
    src_dir = get_settings().fonts_dir
    for name in FONT_FILES.values():
        src = src_dir / name
        if src.exists() and not (fonts / name).exists():
            shutil.copy(src, fonts / name)


# ----------------------------------------------------------------------------- fundo
def build_background_loop(work: Path, vertical: bool, *, choice: str = "",
                          is_cancelled: Callable[[], bool] | None = None) -> Path:
    """Um video sem som, na resolucao final, para tocar em loop atras da narracao."""
    w, h = (1080, 1920) if vertical else (1920, 1080)
    out = work / f"bg_{'v' if vertical else 'h'}.mp4"
    if out.exists():
        return out
    files = list_backgrounds()
    if choice and choice != "all":
        files = [p for p in files if p.name == choice] or files
    valid = []
    for p in files:
        try:
            info = probe(p)
            if info.duration >= 1.5:
                valid.append(p)
        except Exception as exc:  # noqa: BLE001  (arquivo corrompido: ignora e segue com os outros)
            log.warning("fundo ignorado (%s): %s", p.name, exc)
    if not valid:
        # degrade escuro que se move devagar + vinheta: leve de gerar e nao distrai da legenda
        run_ffmpeg([
            "-f", "lavfi", "-i",
            f"gradients=s={w}x{h}:r=30:c0=0x0b0b12:c1=0x2a0f1a:c2=0x101a2e:c3=0x0b0b12:nb_colors=4:speed=0.004:"
            "duration=20",
            "-vf", "vignette=PI/4,format=yuv420p", "-an", *encoder_args(30, "draft"), str(out),
        ], is_cancelled=is_cancelled)
        return out
    random.shuffle(valid)
    parts: list[Path] = []
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps=30,"
          "eq=brightness=-0.07:saturation=0.9,format=yuv420p")
    for i, src in enumerate(valid[:12]):
        part = work / f"bgpart_{'v' if vertical else 'h'}_{i:02d}.mp4"
        # ate 3 minutos de cada fundo: o loop cobre historias mais longas
        run_ffmpeg(["-i", str(src), "-t", "180", "-an", "-vf", vf, *encoder_args(30, "draft"), str(part)],
                   is_cancelled=is_cancelled)
        parts.append(part)
    if len(parts) == 1:
        parts[0].replace(out)
        return out
    listing = work / f"bg_{'v' if vertical else 'h'}.txt"
    listing.write_text("\n".join(f"file '{p.name}'" for p in parts), encoding="utf-8")
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", listing.name, "-c", "copy", out.name], cwd=work,
               is_cancelled=is_cancelled)
    return out


# ----------------------------------------------------------------------------- legenda
def ass_color(hex_color: str) -> str:
    h = (hex_color or "").lstrip("#")
    if len(h) != 6 or any(c not in "0123456789abcdefABCDEF" for c in h):
        h = "FFD60A"
    return f"&H00{h[4:6]}{h[2:4]}{h[0:2]}&".upper()


def _t(sec: float) -> str:
    cs = int(round(max(0.0, sec) * 100))
    hh, cs = divmod(cs, 360000)
    mm, cs = divmod(cs, 6000)
    ss, cs = divmod(cs, 100)
    return f"{hh}:{mm:02d}:{ss:02d}.{cs:02d}"


def _esc(text: str) -> str:
    return "".join(ch for ch in str(text) if ch not in "{}\\").strip()


def build_ass(words: list[dict], start: float, end: float, *, vertical: bool, style: str = "karaoke",
              highlight: str = "#FFD60A", headline: str = "", headline_seconds: float | None = None,
              footer: str = "", watermark: Watermark | None = None) -> str:
    """ASS de um trecho [start, end] da narracao, com tempos relativos ao trecho."""
    w, h = (1080, 1920) if vertical else (1920, 1080)
    _label, per_line, emphasis = CAPTION_STYLES.get(style, CAPTION_STYLES["karaoke"])
    dur = max(0.5, end - start)
    size = 92 if vertical else 76
    margin = 560 if vertical else 110
    hi = ass_color(highlight)
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {w}", f"PlayResY: {h}", "WrapStyle: 2",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: Cap,{FONT},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,1,0,1,7,3,2,80,80,"
        f"{margin},1",
        f"Style: Head,{FONT},{64 if vertical else 58},&H00101010,&H00101010,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,"
        f"3,16,0,8,70,70,{240 if vertical else 60},1",
        f"Style: Foot,Poppins ExtraBold,{44 if vertical else 36},{hi},{hi},&H00000000,&HAA000000,0,0,0,0,100,100,0,0,3,"
        f"10,0,2,40,40,{150 if vertical else 40},1",
    ]
    if watermark is not None and watermark.active:
        head.append(watermark_style(w, h))
    head += ["", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    ev: list[str] = []
    if headline.strip():
        until = dur if headline_seconds is None else min(dur, headline_seconds)
        ev.append(f"Dialogue: 3,{_t(0)},{_t(until)},Head,,0,0,0,,{{\\fad(200,300)}}{_esc(headline).upper()}")
    if footer.strip():
        ev.append(f"Dialogue: 3,{_t(0)},{_t(dur)},Foot,,0,0,0,,{_esc(footer).upper()}")

    clip = [{"word": _esc(x["word"]).upper(), "start": max(0.0, float(x["start"]) - start),
             "end": min(dur, float(x["end"]) - start)}
            for x in words if float(x["end"]) > start and float(x["start"]) < end and _esc(x["word"])]
    groups: list[list[dict]] = []
    for x in clip:
        if groups and len(groups[-1]) < per_line and x["start"] - groups[-1][-1]["end"] <= 0.42:
            groups[-1].append(x)
        else:
            groups.append([x])
    for g in groups:
        for i, active in enumerate(g):
            s = active["start"] if i == 0 else max(active["start"], g[i - 1]["end"])
            e = active["end"] if i < len(g) - 1 else max(active["end"], s + 0.08)
            if i < len(g) - 1:
                e = max(e, g[i + 1]["start"])
            if e <= s:
                e = s + 0.08
            if emphasis:
                text = " ".join(f"{{\\c{hi}\\fscx108\\fscy108}}{y['word']}{{\\c&H00FFFFFF&\\fscx100\\fscy100}}"
                                if j == i else y["word"] for j, y in enumerate(g))
            else:
                text = " ".join(y["word"] for y in g)
            ev.append(f"Dialogue: 1,{_t(s)},{_t(e)},Cap,,0,0,0,,{text}")
    if watermark is not None:
        ev += watermark_events(watermark, dur, w, h)
    return "\n".join(head + ev) + "\n"


# ----------------------------------------------------------------------------- audio e video
def concat_wavs(parts: list[Path], out: Path, *, is_cancelled=None) -> float:
    """Junta as narracoes dos capitulos num audio unico (WAV) e devolve a duracao."""
    listing = out.with_suffix(".txt")
    listing.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in parts), encoding="utf-8")
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-ac", "1", "-ar", "24000",
                "-c:a", "pcm_s16le", str(out)], is_cancelled=is_cancelled)
    return float(probe(out).duration)


def render_video(work: Path, bg: Path, audio: Path, ass_name: str, out: Path, *, duration: float,
                 audio_start: float = 0.0, bg_start: float = 0.0, on_progress=None, is_cancelled=None) -> None:
    """Fundo em loop + narracao + legenda -> MP4 H.264/AAC pronto para as plataformas."""
    copy_fonts(work)
    args = ["-stream_loop", "-1"]
    if bg_start > 0:
        args += ["-ss", f"{bg_start:.3f}"]
    args += ["-i", str(bg)]
    if audio_start > 0:
        args += ["-ss", f"{audio_start:.3f}"]
    args += ["-i", str(audio), "-t", f"{duration:.3f}",
             "-filter_complex", f"[0:v]subtitles={ass_name}:fontsdir=fonts,format=yuv420p[v];"
                                "[1:a]loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]",
             "-map", "[v]", "-map", "[a]", *encoder_args(30, "final"),
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    run_ffmpeg(args, cwd=work, duration=duration, on_progress=on_progress, is_cancelled=is_cancelled)
