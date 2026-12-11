"""Renderizador: transforma um plano de edicao em um MP4 vertical 1080x1920 pronto para as plataformas.

Tudo e feito em um unico comando do FFmpeg (grafo de filtros em arquivo), sem passar quadros pelo Python:
remocao de pausas -> layout/recorte que acompanha a acao -> zooms -> legendas ASS -> logo -> codificacao.
"""

from __future__ import annotations

import math
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import get_settings
from ..jobs.queue import PermanentError
from .captions import FONT_FILES, PLAY_H, PLAY_W, Word, build_ass, build_srt
from .watermark import from_settings as watermark_from_settings
from .ffmpeg import FFmpegError, MediaInfo, encoder_args, extract_frame, probe, run_ffmpeg
from .reframe import LAYOUT_ASPECT, OUT_H, OUT_W, SPLIT_CAM_H, split_cam_h
from .sfx import ensure_sfx
from .profanity import is_profane, mask
from .cover import base_path, finish_render_cover, install_clip_cover_hook, remove_cover_files, save_base
from .thumbnail import make_thumbnail
from .timeline import OutTimeline, TimeMap, sum_expr

PLAN_VERSION = 1


@dataclass
class RenderResult:
    output: Path
    cover: Path
    srt: Path
    duration: float
    encoder: str


# corte com volume integrado abaixo disso nao tem som que se ouca (fala normal de live fica perto de -20 LUFS)
SILENT_LUFS = -40.0
AUDIO_EDGE_FADE = 0.12  # fade de saida (s): o corte nao termina com um estalo no meio do som


class SilentClipError(PermanentError):
    """Corte sem som: nao e renderizado (nada de entregar corte mudo como pronto). Erro permanente: tentar de novo
    nao traz o som de volta."""


def clip_loudness(src: Path, start: float, duration: float) -> float | None:
    """Volume integrado (LUFS, EBU R128) do audio de [start, start + duration] do original; None se nao mediu."""
    from .ffmpeg import run_capture

    for af in ("ebur128=framelog=quiet", "ebur128"):
        code, err = run_capture(["-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.1, duration):.3f}", "-i", str(src),
                                 "-vn", "-af", af, "-f", "null", "-"], timeout=300)
        found = re.findall(r"\bI:\s+(-?(?:\d+(?:\.\d+)?|inf))\s+LUFS", err)
        if code == 0 and found:
            value = found[-1]
            return float("-inf") if value.endswith("inf") else float(value)
    return None


def silent_clip_error(lufs: float | None) -> SilentClipError:
    level = "silêncio total" if lufs is None or lufs == float("-inf") else f"{lufs:.0f} LUFS"
    return SilentClipError(f"Gravação sem som neste trecho ({level}): o corte não foi gerado. Confira se o programa "
                           "da live não estava mudo no Mixer de volume do Windows durante a gravação.")


def clip_max_brightness(src: Path, start: float, duration: float) -> float | None:
    """Brilho medio (0..255) do quadro mais claro de [start, start + duration], amostrado a 2 por segundo."""
    from .ffmpeg import run_capture

    code, err = run_capture(["-ss", f"{max(0.0, start):.3f}", "-t", f"{max(0.1, duration):.3f}", "-i", str(src),
                             "-an", "-vf", "fps=2,signalstats,metadata=print:key=lavfi.signalstats.YAVG",
                             "-f", "null", "-"], timeout=300)
    values = [float(v) for v in re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)", err)]
    return max(values) if code == 0 and values else None


def even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def boxed_geometry(layout: str, info: MediaInfo) -> tuple[int, int, int, int, int]:
    """(largura do recorte, altura do recorte, largura final do quadro, altura final do quadro, y do quadro)
    para layouts com fundo desfocado."""
    sw, sh = info.display_size
    aspect = LAYOUT_ASPECT.get(layout, sw / sh) if layout != "fit" else sw / sh
    cw = min(sw, sh * aspect)
    ch = min(sh, cw / aspect)
    # even() arredonda para o par mais proximo e pode subir: numa origem de lado impar (719 -> 720) o recorte
    # passaria do quadro e o FFmpeg recusaria; o limite e o maior par que cabe na origem
    cw, ch = min(even(cw), sw - sw % 2), min(even(ch), sh - sh % 2)
    fw, fh = OUT_W, even(OUT_W * ch / cw)
    if fh > OUT_H - 400:
        # quadro alto demais (origem vertical em "fit"): a largura encolhe junto, senao a imagem achata
        fh = OUT_H - 400
        fw = min(OUT_W, even(fh * cw / ch))
    y0 = int(max(200, min((OUT_H - fh) // 2 - 110, OUT_H - fh - 420)))
    return cw, ch, fw, fh, y0


def caption_position_for(layout: str, info: MediaInfo, default: float, cam_h: int = SPLIT_CAM_H) -> float:
    """Posicao vertical (0..1) da legenda para nao cobrir o gameplay nem a interface da plataforma."""
    if layout in ("focus", "wide", "fit"):
        _, _, _, fh, y0 = boxed_geometry(layout, info)
        return round(min(0.77, (y0 + fh + 105) / OUT_H), 3)
    if layout == "facecam_split":
        # o gancho fica na emenda entre camera e jogo; a legenda, logo abaixo dele (perto da metade da tela,
        # como nos cortes observados), sem cobrir o rosto nem o placar do topo do jogo
        return round((cam_h + 190) / OUT_H, 3)
    return default


def hook_position_for(layout: str, info: MediaInfo, cam_h: int = SPLIT_CAM_H) -> float:
    """Gancho/titulo: na emenda entre camera e jogo no layout dividido (nunca em cima do rosto); nos demais,
    no alto da tela, acima da imagem."""
    if layout == "facecam_split":
        return round(cam_h / OUT_H, 3)
    if layout in ("focus", "wide", "fit"):
        _, _, _, _, y0 = boxed_geometry(layout, info)
        return round(max(0.15, min(0.3, (y0 - 90) / OUT_H)), 3)
    return 0.15


def _piecewise(points: list[tuple[float, float]]) -> str:
    """Expressao linear por partes: v0 + soma(dv * clip((t - t0) / dt, 0, 1))."""
    if not points:
        return "0"
    terms = [f"{points[0][1]:.2f}"]
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        dt = max(0.04, t1 - t0)
        dv = v1 - v0
        if abs(dv) < 0.5:
            continue
        terms.append(f"{dv:.2f}*clip((t-{t0:.3f})/{dt:.3f},0,1)")
    # um ponto a cada 0,5 s num corte de 50 s passa de 96 parcelas: a soma vai agrupada (sum_expr)
    return sum_expr(terms)


def focus_windows(raw, otl: OutTimeline, out_dur: float) -> list[tuple[float, float]]:
    """Trechos (no arquivo final) em que a camera vai para a tela inteira. Entrada: [{"start", "end"}] relativos
    ao corte, cada um de 0,6 a 4 s."""
    out: list[tuple[float, float]] = []
    for item in raw or []:
        try:
            a, b = float(item["start"]), float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0.6 <= b - a <= 4.0):
            continue
        spots = [(otl.main(a), otl.main(b))]
        if otl.in_teaser(a):
            spots.append((otl.teaser_out(a), min(otl.offset, otl.teaser_out(b))))
        for x, y in spots:
            if y - x >= 0.3 and x < out_dur:
                out.append((round(x, 3), round(min(y, out_dur), 3)))
    return sorted(out)


def full_frame_windows(plan: dict, layout: str, otl: OutTimeline, out_dur: float) -> list[tuple[float, float]]:
    """Trechos (no arquivo final) mostrados em quadro inteiro com fundo desfocado no meio do layout: planos abertos
    de um programa de cameras (no recorte que segue o rosto) e cenas sem a webcam (no camera + jogo). Entrada:
    plan["full_frame"] = {"layout", "windows": [[a, b]]} relativos ao corte; so vale no layout em que foi calculado
    (trocar o layout a mao desliga)."""
    raw = plan.get("full_frame")
    if not isinstance(raw, dict) or raw.get("layout") != layout:
        return []
    out: list[tuple[float, float]] = []
    for item in raw.get("windows") or []:
        try:
            a, b = float(item[0]), float(item[1])
        except (IndexError, TypeError, ValueError):
            continue
        if b - a < 0.3:
            continue
        spots = [(otl.main(a), otl.main(b))]
        if otl.teaser and a < otl.teaser[1] and b > otl.teaser[0]:
            ta, tb = max(a, otl.teaser[0]), min(b, otl.teaser[1])
            spots.append((otl.teaser_out(ta), min(otl.offset, otl.teaser_out(tb))))
        for x, y in spots:
            if y - x >= 0.3 and x < out_dur:
                out.append((round(x, 3), round(min(y, out_dur), 3)))
    return sorted(out)


def valid_teaser(raw, src_dur: float) -> tuple[float, float] | None:
    """Abertura valida: trecho de 0,8 a 4 s dentro do corte, que nao comeca no proprio inicio (seria repeticao)."""
    if not isinstance(raw, dict) or raw.get("enabled") is False:
        return None
    try:
        a, b = float(raw["start"]), float(raw["end"])
    except (KeyError, TypeError, ValueError):
        return None
    a, b = max(0.0, a), min(src_dur, b)
    if b - a < 0.8 or b - a > 4.0 or a < 1.0:
        return None
    return round(a, 3), round(b, 3)


def _kf_at(keyframes: list[tuple[float, float]], t: float) -> float:
    """Centro do recorte no instante t (interpolando os keyframes)."""
    if not keyframes:
        return 0.5
    if t <= keyframes[0][0]:
        return keyframes[0][1]
    for (t0, x0), (t1, x1) in zip(keyframes, keyframes[1:]):
        if t0 <= t <= t1:
            return x0 + (x1 - x0) * ((t - t0) / max(1e-6, t1 - t0))
    return keyframes[-1][1]


def _x_expr(keyframes: list[tuple[float, float]], otl: OutTimeline | TimeMap, scaled_w: float, win_w: float) -> str:
    if isinstance(otl, TimeMap):
        otl = OutTimeline(otl)
    travel = max(0.0, scaled_w - win_w)

    def px(cx: float) -> float:
        return min(travel, max(0.0, cx * scaled_w - win_w / 2))

    pts: list[tuple[float, float]] = []

    def add(to: float, value: float) -> None:
        if pts and to <= pts[-1][0] + 0.02:
            pts[-1] = (pts[-1][0], value)
        else:
            pts.append((to, value))

    if otl.teaser:
        a, b = otl.teaser
        add(0.0, px(_kf_at(keyframes, a)))
        for t, cx in keyframes:
            if a < t < b:
                add(t - a, px(cx))
        # segura o enquadramento da abertura ate o fim dela; o salto para o comeco do corte e um corte seco
        add(max(0.0, otl.offset - 0.06), px(_kf_at(keyframes, b)))
    for t, cx in keyframes:
        add(otl.main(t), px(cx))
    if not pts:
        pts = [(0.0, travel / 2)]
    return _piecewise(pts)


def _zoom_expr(zooms: list[dict], otl: OutTimeline | TimeMap, intro_zoom: bool) -> str | None:
    if isinstance(otl, TimeMap):
        otl = OutTimeline(otl)
    terms: list[str] = []

    def term(t0: float, dur: float, amount: float, smooth: bool) -> str:
        if smooth:
            return f"{amount:.3f}*clip((t-{t0:.3f})/{dur:.3f},0,1)*clip(({t0 + dur + 0.3:.3f}-t)/0.3,0,1)"
        return f"{amount:.3f}*clip((t-{t0:.3f})/0.12,0,1)*clip(({t0 + dur:.3f}-t)/0.25,0,1)"

    for z in zooms:
        dur = max(0.3, float(z.get("duration", 1.2)))
        amount = max(0.0, min(0.6, float(z.get("scale", 1.2)) - 1))
        if amount < 0.01:
            continue
        smooth = z.get("ease") == "smooth"
        t = float(z["t"])
        if otl.in_teaser(t):  # o zoom do pico tambem acontece na abertura, que mostra o pico
            t0 = otl.teaser_out(t)
            terms.append(term(t0, max(0.3, min(dur, otl.offset - t0 - 0.05)), amount, smooth))
        terms.append(term(otl.main(t), dur, amount, smooth))
    if intro_zoom:
        terms.append("0.14*clip(1-t/0.45,0,1)")
    return "1+" + sum_expr(terms) if terms else None


def overlay_layout(layout: str, info: MediaInfo, *, nametag: bool) -> dict:
    """Onde ficam o @ do streamer e o limite das legendas, para um nao cobrir o outro nem a interface das
    plataformas (coluna de botoes a direita, nome e legenda do post embaixo)."""
    if layout == "facecam_split":
        # no alto da camera, a esquerda (como "/cellbit" e "/felps" nos cortes observados); a emenda fica para o
        # gancho e a legenda
        return {"tag": {"an": 7, "x": 36, "y": 104}, "caption_max": 0.99}
    return {"tag": {"an": 1, "x": 48, "y": 1492}, "caption_max": 0.735 if nametag else 0.99}


TAG_POSITIONS = {
    "top_left": {"an": 7, "x": 48, "y": 232},
    "top_right": {"an": 9, "x": 1032, "y": 232},
    "bottom_left": {"an": 1, "x": 48, "y": 1492},
    "bottom_right": {"an": 3, "x": 920, "y": 1492},
}


def render_clip(
    src: Path,
    clip_start: float,
    clip_end: float,
    plan: dict,
    out_dir: Path,
    *,
    brand: dict | None = None,
    music_path: Path | None = None,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    quality: str = "final",
    basename: str = "clip",
) -> RenderResult:
    if plan.get("format") == "horizontal":
        return render_horizontal(src, clip_start, clip_end, plan, out_dir, brand=brand, music_path=music_path,
                                 on_progress=on_progress, is_cancelled=is_cancelled, quality=quality,
                                 basename=basename)
    settings = get_settings()
    info = probe(src)
    brand = brand or {}
    audio_plan = plan.get("audio") or {}
    if info.has_audio and audio_plan.get("silent") and not audio_plan.get("allow_silent"):
        # a analise viu o trecho sem som: confere o volume de verdade antes de gastar o render
        lufs = clip_loudness(src, clip_start, max(0.5, clip_end - clip_start))
        if lufs is None or lufs < SILENT_LUFS:
            raise silent_clip_error(lufs)
    if plan.get("black") and not plan.get("allow_black"):
        top = clip_max_brightness(src, clip_start, max(0.5, clip_end - clip_start))
        if top is not None and top < 24.0:
            raise SilentClipError("Imagem preta neste trecho (a janela da live estava minimizada ou a tela bloqueada "
                                  "durante a gravação): o corte não foi gerado.")
    out_dir.mkdir(parents=True, exist_ok=True)
    work = settings.temp_dir / f"render_{out_dir.name}_{basename}"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    (work / "fonts").mkdir(parents=True)
    for fname in FONT_FILES.values():
        fpath = settings.fonts_dir / fname
        if fpath.exists():
            shutil.copy(fpath, work / "fonts" / fname)

    fps = int(plan.get("fps") or settings.render_fps)
    src_dur = max(0.5, clip_end - clip_start)
    silence = plan.get("silence") or {}
    keep = [(float(a), float(b)) for a, b in (silence.get("keep") or [])] if silence.get("enabled") else []
    keep = [(max(0.0, a), min(src_dur, b)) for a, b in keep if b - a > 0.05]
    tmap = TimeMap(keep) if len(keep) > 1 or (keep and (keep[0][0] > 0.05 or keep[0][1] < src_dur - 0.05)) \
        else TimeMap.full(src_dur)
    teaser = valid_teaser(plan.get("teaser"), src_dur)
    otl = OutTimeline(tmap, teaser)
    td = otl.offset
    out_dur = otl.duration
    sw, sh = info.display_size
    layout = plan.get("layout") or "fill"
    keyframes = [(float(t), float(x)) for t, x in ((plan.get("crop") or {}).get("keyframes") or [[0, 0.5]])]
    transitions = plan.get("transitions") or {}

    # entradas: 0 = o corte; 1 = a abertura (o mesmo arquivo, lido de novo a partir do pico)
    inputs: list[str] = ["-ss", f"{clip_start:.3f}", "-t", f"{src_dur:.3f}", "-i", str(src)]
    n_in = 1
    teaser_in = None
    if teaser:
        inputs += ["-ss", f"{clip_start + teaser[0]:.3f}", "-t", f"{td:.3f}", "-i", str(src)]
        teaser_in = n_in
        n_in += 1

    g: list[str] = []
    cut = tmap.has_cuts or tmap.keep[0][0] > 0.05 or tmap.keep[0][1] < src_dur - 0.05
    sel = f",select='{tmap.select_expr()}',setpts=N/({fps}*TB)" if cut else ""
    if teaser_in is None:
        g.append(f"[0:v]fps={fps}{sel},setsar=1[src]")
    else:
        g.append(f"[0:v]fps={fps}{sel},setsar=1[mainv]")
        g.append(f"[{teaser_in}:v]fps={fps},setsar=1,trim=duration={td:.3f},setpts=PTS-STARTPTS[teaserv]")
        g.append("[teaserv][mainv]concat=n=2:v=1:a=0[src]")

    zoom = _zoom_expr(plan.get("zooms") or [], otl, transitions.get("intro") == "zoom_in")
    full = full_frame_windows(plan, layout, otl, out_dur) if layout in ("interview", "fill", "facecam_split") else []
    src_in = "src"
    if full:
        g.append("[src]split[srcmain][srcfull]")
        src_in = "srcmain"

    def zoom_chain(label_in: str, label_out: str, w: int, h: int) -> None:
        if not zoom:
            g.append(f"[{label_in}]null[{label_out}]")
            return
        g.append(f"[{label_in}]split[{label_in}b][{label_in}z]")
        g.append(f"[{label_in}z]scale=w='2*trunc({w}*({zoom})/2)':h='2*trunc({h}*({zoom})/2)':eval=frame"
                 f"[{label_in}zs]")
        g.append(f"[{label_in}b][{label_in}zs]overlay=x='(W-w)/2':y='(H-h)/2':eval=frame[{label_in}zo]")
        g.append(f"[{label_in}zo]crop={w}:{h}:0:0[{label_out}]")

    if layout in ("focus", "wide", "fit"):
        cw, ch, fw, fh, y0 = boxed_geometry(layout, info)
        x = _x_expr(keyframes, otl, sw, cw) if cw < sw else "0"
        g.append(f"[{src_in}]split[srcA][srcB]")
        g.append("[srcB]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=14,"
                 f"scale={OUT_W}:{OUT_H},eq=brightness=-0.12:saturation=0.85[bg]")
        g.append(f"[srcA]crop={cw}:{ch}:x='{x}':y={(sh - ch) // 2},scale={fw}:{fh}[fg]")
        zoom_chain("fg", "fgz", fw, fh)
        g.append(f"[bg][fgz]overlay={(OUT_W - fw) // 2}:{y0}[comp]")
    elif layout == "facecam_split" and plan.get("facecam"):
        fc = plan["facecam"]
        fx, fy = even(fc["x"] * sw), even(fc["y"] * sh)
        fw, fhh = even(fc["w"] * sw), even(fc["h"] * sh)
        fw, fhh = min(fw, sw - fx), min(fhh, sh - fy)
        cam_h = split_cam_h(plan)
        game_h = OUT_H - cam_h
        s = max(OUT_W / sw, game_h / sh)
        gw, gh = even(sw * s), even(sh * s)
        x = _x_expr(keyframes, otl, gw, OUT_W)
        focus = focus_windows(plan.get("cam_focus"), otl, out_dur)
        g.append(f"[{src_in}]split=3[srcA][srcB][srcC]" if focus else f"[{src_in}]split[srcA][srcB]")
        g.append(f"[srcA]crop={fw}:{fhh}:{fx}:{fy},scale={OUT_W}:{cam_h}:force_original_aspect_ratio=increase,"
                 f"crop={OUT_W}:{cam_h}[cam]")
        g.append(f"[srcB]scale={gw}:{gh},crop={OUT_W}:{game_h}:x='{x}':y={(gh - game_h) // 2}[game]")
        zoom_chain("game", "gamez", OUT_W, game_h)
        if not focus:
            g.append("[cam][gamez]vstack=inputs=2[comp]")
        else:
            # foco na reacao: a camera ocupa a tela inteira por 1 a 3 s (recorte 9:16 do centro da camera)
            cw2, ch2 = even(min(fw, fhh * 9 / 16)), even(min(fhh, fw * 16 / 9))
            g.append(f"[srcC]crop={cw2}:{ch2}:{fx + (fw - cw2) // 2}:{fy + (fhh - ch2) // 2},"
                     f"scale={OUT_W}:{OUT_H}:flags=lanczos[camfull]")
            g.append("[cam][gamez]vstack=inputs=2[splitv]")
            expr = sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in focus])
            g.append(f"[splitv][camfull]overlay=0:0:enable='{expr}'[comp]")
    else:  # fill / interview
        s = max(OUT_W / sw, OUT_H / sh)
        gw, gh = even(sw * s), even(sh * s)
        x = _x_expr(keyframes, otl, gw, OUT_W)
        g.append(f"[{src_in}]scale={gw}:{gh},crop={OUT_W}:{OUT_H}:x='{x}':y={(gh - OUT_H) // 2}[fillc]")
        zoom_chain("fillc", "comp", OUT_W, OUT_H)
    comp = "comp"
    if full:
        # plano aberto / cena sem a camera: quadro inteiro sobre o fundo desfocado, so nesses trechos
        _, _, ffw, ffh, ffy = boxed_geometry("fit", info)
        g.append("[srcfull]split[ffa][ffb]")
        g.append("[ffb]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,gblur=sigma=14,"
                 f"scale={OUT_W}:{OUT_H},eq=brightness=-0.12:saturation=0.85[ffbg]")
        g.append(f"[ffa]scale={ffw}:{ffh}[fffg]")
        g.append(f"[ffbg][fffg]overlay={(OUT_W - ffw) // 2}:{ffy}[ffcomp]")
        expr = sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in full])
        g.append(f"[comp][ffcomp]overlay=0:0:enable='{expr}'[compff]")
        comp = "compff"

    post: list[str] = []
    if transitions.get("intro") == "flash":
        post.append("fade=t=in:st=0:d=0.2:color=white")
    if td:
        # fim da abertura: dois quadros de clarao marcam o "volta para o comeco"
        post.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=white@0.55:t=fill:enable='between(t,{td:.3f},{td + 0.07:.3f})'")
    if transitions.get("outro") == "fade":
        post.append(f"fade=t=out:st={max(0.0, out_dur - 0.3):.3f}:d=0.3")

    # ------------------------------------------------------------- legendas e textos
    audio_cfg = plan.get("audio") or {}
    bleep_mode = str((audio_cfg.get("bleep") or {}).get("mode") or "off")
    bleep_scope = float((audio_cfg.get("bleep") or {}).get("until") or 0.0)  # 0 = o corte todo
    bleep_spans: list[tuple[float, float]] = []
    words: list[Word] = []
    for w in plan.get("words") or []:
        t0, t1, text = float(w["t0"]), float(w["t1"]), str(w["text"])
        t1 = max(t1, t0 + 0.02)  # palavra com duracao zero na transcricao ("da" colado no "RS7") nao some da legenda
        places: list[tuple[float, float]] = []
        if otl.in_teaser((t0 + t1) / 2):
            places.append((otl.teaser_out(t0), otl.teaser_out(min(t1, teaser[1]))))
        if tmap.is_kept((t0 + t1) / 2) or not cut:
            places.append((otl.main(t0), otl.main(t1)))
        for a, b in places:
            shown = text
            if bleep_mode in ("beep", "mute") and is_profane(text) and (not bleep_scope or a < bleep_scope):
                shown = mask(text)
                bleep_spans.append((max(0.0, a - 0.03), b + 0.03))
            words.append(Word(a, b, shown))
    words = sorted((w for w in words if w.t1 > w.t0 and w.t0 < out_dur), key=lambda w: w.t0)

    def shift(item: dict | None) -> dict | None:
        if not item:
            return None
        out = dict(item)
        if "start" in out:
            out["start"] = otl.main(float(out["start"]))
        if "end" in out:
            out["end"] = min(out_dur, otl.main(float(out["end"])))
        return out

    def shift_hook(item: dict | None) -> dict | None:
        """O gancho e um texto sobre o arquivo final: so o inicio passa pelo mapa de tempo e a duracao e mantida
        (uma pausa removida no comeco do corte zerava ou encurtava o gancho). Gancho do comeco abre com a abertura;
        "persistent" vira barra de titulo, do comeco ao fim."""
        if not item:
            return None
        out = dict(item)
        start, end = float(out.get("start", 0.0)), float(out.get("end", 2.6))
        out["start"] = 0.0 if start <= 0.05 else otl.main(start)
        out["end"] = out_dur if out.get("persistent") else min(out_dur, out["start"] + max(0.0, end - start))
        return out

    brand_opts = plan.get("brand") or {}
    cta = None
    if brand_opts.get("cta", True) and brand.get("cta_text"):
        cta = {"text": brand["cta_text"], "duration": float(brand.get("cta_duration", 2.5)),
               "background": brand.get("accent", "#E11D48")}
    nametag = None
    tag_cfg = plan.get("nametag") or {}
    if tag_cfg.get("enabled") and str(tag_cfg.get("text") or "").strip():
        spot = overlay_layout(layout, info, nametag=True)["tag"]
        if tag_cfg.get("position") in TAG_POSITIONS:
            spot = TAG_POSITIONS[tag_cfg["position"]]
        nametag = {"text": str(tag_cfg["text"]).strip()[:40], **spot}
    cap_cfg = dict(plan.get("captions") or {})
    cap_max = overlay_layout(layout, info, nametag=nametag is not None)["caption_max"]
    if nametag and float(cap_cfg.get("position", 0.68)) > cap_max:
        cap_cfg["position"] = cap_max  # a legenda sobe um pouco para nao encostar no @ do streamer
    ass_text = build_ass(words, cap_cfg, duration=out_dur, hook=shift_hook(plan.get("hook")),
                         texts=[shift(t) for t in (plan.get("texts") or [])], cta=cta, nametag=nametag,
                         watermark=watermark_from_settings())
    (work / "captions.ass").write_text(ass_text, encoding="utf-8")
    post.append("subtitles=captions.ass:fontsdir=fonts")
    # capa: o quadro do instante da capa sai do mesmo grafo, ANTES da legenda, do gancho, do CTA e do logo (a capa
    # do quadro final mostrava a legenda pela metade); o texto da capa e escrito depois, com o Pillow
    cover_out = min(max(0.0, otl.main(float(plan.get("cover_t", 1.0)))), max(0.0, out_dur - 0.25))
    g.append(f"[{comp}]split[compv][compc]")
    g.append(f"[compc]select='gte(t,{cover_out:.3f})',format=rgb24[coverv]")
    g.append(f"[compv]{','.join(post)}[titled]")
    cover_layout, cover_box, cover_cam_h = layout, None, None
    if any(a <= cover_out <= b for a, b in full):
        cover_layout = "fit"
    elif layout == "facecam_split" and plan.get("facecam"):
        cover_cam_h = split_cam_h(plan)
        if any(a <= cover_out <= b for a, b in focus_windows(plan.get("cam_focus"), otl, out_dur)):
            cover_layout, cover_cam_h = "fill", None  # foco na reacao: a camera ocupa a tela toda
    elif layout == "facecam_split":
        cover_layout = "fill"
    if cover_layout in ("focus", "wide", "fit"):
        _, _, bfw, bfh, by0 = boxed_geometry(cover_layout, info)
        cover_box = ((OUT_W - bfw) // 2, by0, (OUT_W - bfw) // 2 + bfw, by0 + bfh)

    logo_path = Path(brand["logo_path"]) if brand.get("logo_path") else None
    if brand_opts.get("logo", True) and logo_path and logo_path.exists():
        inputs += ["-i", str(logo_path)]
        lw = int(brand.get("logo_width", 170))
        margin = 44
        pos = brand.get("logo_position", "top_left")
        lx = str(margin) if pos.endswith("left") else f"W-w-{margin}"
        ly = str(int(OUT_H * 0.105)) if pos.startswith("top") else f"{int(OUT_H * 0.78)}-h"
        opacity = float(brand.get("logo_opacity", 0.92))
        g.append(f"[{n_in}:v]scale={lw}:-1,format=rgba,colorchannelmixer=aa={opacity:.2f}[logo]")
        g.append(f"[titled][logo]overlay={lx}:{ly},format=yuv420p[vout]")
        n_in += 1
    else:
        g.append("[titled]format=yuv420p[vout]")

    # ------------------------------------------------------------- audio
    audio = audio_cfg
    if info.has_audio:
        base = ["aresample=48000", "aformat=channel_layouts=stereo"]
        if cut:
            base.insert(0, f"aselect='{tmap.select_expr()}',asetpts=N/SR/TB")
        if teaser_in is None:
            source = "[0:a]"
        else:
            # abertura + corte, com 30 ms de fade na emenda para nao estalar
            g.append(f"[0:a]{','.join(base)},afade=t=in:d=0.03[mainaud]")
            g.append(f"[{teaser_in}:a]aresample=48000,aformat=channel_layouts=stereo,atrim=duration={td:.3f},"
                     f"asetpts=PTS-STARTPTS,afade=t=out:st={max(0.0, td - 0.03):.3f}:d=0.03[teaseraud]")
            g.append("[teaseraud][mainaud]concat=n=2:v=0:a=1[joined]")
            source, base = "[joined]", []
        chain = list(base)
        if bleep_spans:
            # palavrao: o som sai nesse instante (e entra o bipe, se escolhido)
            chain.append("volume=0:enable='" + sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in bleep_spans]) + "'")
        if audio.get("denoise"):
            chain.append("afftdn=nr=12:nf=-32")
        gain = float(audio.get("gain_db", 0.0))
        if abs(gain) > 0.05:
            chain.append(f"volume={gain:.1f}dB")
        if audio.get("normalize", True):
            # grito no microfone e explosao do jogo: o compressor segura o pico antes da normalizacao, senao
            # o loudnorm abaixa o corte inteiro para caber o grito e a fala fica baixa
            if audio.get("tame_peaks", True):
                chain.append("acompressor=threshold=0.1:ratio=3:attack=5:release=150:knee=4")
            chain += ["loudnorm=I=-14:TP=-1.5:LRA=11", "aresample=48000"]
        g.append(f"{source}{','.join(chain) or 'anull'}[voice]")
    else:
        g.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{out_dur:.3f}[voice]")

    mix_labels = ["[voice]"]
    if bleep_spans and bleep_mode == "beep":
        expr = sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in bleep_spans])
        g.append(f"sine=frequency=1000:sample_rate=48000,atrim=0:{out_dur:.3f},aformat=channel_layouts=stereo,"
                 f"volume='0.16*({expr})':eval=frame[beep]")
        mix_labels.append("[beep]")
    sfx_files = ensure_sfx(settings.sfx_dir)
    effects = [(otl.main(float(fx.get("t", 0))), fx) for fx in plan.get("sfx") or []]
    effects += [(otl.teaser_out(float(fx.get("t", 0))), fx) for fx in plan.get("sfx") or []
                if otl.in_teaser(float(fx.get("t", 0)))]
    if td and (plan.get("teaser") or {}).get("sfx", "whoosh"):
        # passagem da abertura para o comeco do corte
        effects.append((max(0.0, td - 0.22), {"name": (plan.get("teaser") or {}).get("sfx", "whoosh"), "gain_db": -16}))
    for i, (t, fx) in enumerate(effects):
        path = sfx_files.get(fx.get("name", ""))
        if not path or t >= out_dur - 0.05:
            continue
        inputs += ["-i", str(path)]
        g.append(f"[{n_in}:a]volume={float(fx.get('gain_db', -10)):.1f}dB,adelay={int(t * 1000)}:all=1[sfx{i}]")
        mix_labels.append(f"[sfx{i}]")
        n_in += 1
    if music_path and music_path.exists():
        inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        mg = float(audio.get("music_gain_db", -20))
        g.append("[voice]asplit[voice][voicekey]")
        g.append(f"[{n_in}:a]aresample=48000,aformat=channel_layouts=stereo,volume={mg:.1f}dB,"
                 f"atrim=0:{out_dur:.3f}[musraw]")
        g.append("[musraw][voicekey]sidechaincompress=threshold=0.04:ratio=8:attack=15:release=350[music]")
        mix_labels.append("[music]")
        n_in += 1
    edge = f",afade=t=out:st={max(0.0, out_dur - AUDIO_EDGE_FADE):.3f}:d={AUDIO_EDGE_FADE}" \
        if out_dur > 1.0 else ""
    if len(mix_labels) > 1:
        g.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:normalize=0:duration=first,"
                 f"alimiter=limit=0.97{edge}[aout]")
    else:
        g.append(f"[voice]alimiter=limit=0.97{edge}[aout]")

    (work / "graph.txt").write_text(";\n".join(g) + "\n", encoding="utf-8")
    out_file = out_dir / f"{basename}.mp4"
    tmp_file = work / "out.mp4"
    args = [*inputs, "-/filter_complex", "graph.txt", "-map", "[vout]", "-map", "[aout]",
            *encoder_args(fps, quality), "-r", str(fps), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{out_dur:.3f}", "-movflags", "+faststart", str(tmp_file),
            "-map", "[coverv]", "-frames:v", "1", "-update", "1", str(work / "capa_base.png")]
    try:
        run_ffmpeg(args, duration=out_dur, on_progress=on_progress, is_cancelled=is_cancelled, cwd=work)
        shutil.move(str(tmp_file), str(out_file))
        real = probe(out_file)
        cover = out_dir / f"{basename}.jpg"
        cover_t = min(max(0.0, otl.main(float(plan.get("cover_t", 1.0)))), max(0.0, real.duration - 0.2))
        finish_render_cover(cover, work / "capa_base.png", fmt="vertical", layout=cover_layout, cam_h=cover_cam_h,
                            box=cover_box, fallback=lambda: extract_frame(out_file, cover_t, cover))
        srt = out_dir / f"{basename}.srt"
        srt.write_text(build_srt(words), encoding="utf-8")
        shutil.copy(work / "captions.ass", out_dir / f"{basename}.ass")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    from .ffmpeg import pick_video_encoder

    return RenderResult(output=out_file, cover=cover, srt=srt, duration=real.duration, encoder=pick_video_encoder())


# ============================================================================ corte longo horizontal (16:9)
H_OUT_W, H_OUT_H = 1920, 1080
# termos por filtro select: o corte longo pode ter centenas de trechos; em vez de uma expressao gigante, filtros
# encadeados, cada um descartando um lote de trechos removidos (quadro descartado nao passa pelos seguintes)
SELECT_TERMS = 60
# ASS dos textos (montado para a tela vertical, 1080x1920) numa tela 16:9 com a mesma escala vertical
LANDSCAPE_PLAY_W = round(PLAY_H * H_OUT_W / H_OUT_H)


def grid_keep(keep: list[tuple[float, float]], src_dur: float, fps: int) -> list[tuple[int, int]]:
    """Trechos mantidos em indices de quadro [i, j) na grade k/fps, ordenados e sem sobreposicao.

    Com as pontas na grade, cada trecho rende exatamente j - i quadros e o mesmo tempo de audio: centenas de
    cortes nao acumulam diferenca entre imagem e som."""
    last = int(math.floor(src_dur * fps + 1e-6))
    out: list[tuple[int, int]] = []
    for a, b in sorted(keep):
        i, j = max(0, int(round(a * fps))), min(last, int(round(b * fps)))
        if j <= i:
            continue
        if out and i <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], j))
        else:
            out.append((i, j))
    return out


def keep_select_exprs(frames: list[tuple[int, int]], fps: int) -> list[str]:
    """Expressoes para filtros select/aselect encadeados que deixam passar so os quadros dos trechos mantidos.

    O quadro k (t = k/fps) fica quando i <= k < j em algum trecho; a comparacao usa meio quadro de folga, entao
    o resultado nao depende de arredondamento. Cada expressao nega um lote de no maximo SELECT_TERMS faixas
    removidas (comeco, intervalos e fim)."""
    removed: list[str] = []
    prev = None
    for i, j in frames:
        lo = (i - 0.5) / fps
        if prev is None:
            if i > 0:
                removed.append(f"lt(t,{lo:.4f})")
        else:
            removed.append(f"gt(t,{prev:.4f})*lt(t,{lo:.4f})")
        prev = (j - 0.5) / fps
    if prev is not None:
        removed.append(f"gt(t,{prev:.4f})")
    return ["not(" + "+".join(removed[k:k + SELECT_TERMS]) + ")" for k in range(0, len(removed), SELECT_TERMS)]


def keep_chains(frames: list[tuple[int, int]], fps: int, cut: bool) -> tuple[str, list[str]]:
    """(cadeia de video, cadeia de audio) que deixam so os trechos mantidos, com imagem e som na mesma grade.

    Imagem: grade fixa k/fps a partir do ponto de entrada (start_time=0). Som: pedacos de 1/fps s alinhados a
    mesma grade, cortados pelos mesmos filtros; centenas ou milhares de trechos viram varios select encadeados
    (cada um com ate SELECT_TERMS faixas), nunca uma expressao gigante."""
    exprs = keep_select_exprs(frames, fps) if cut else []
    video = f"fps={fps}:start_time=0" + "".join(f",select='{e}'" for e in exprs) + f",setpts=N/({fps}*TB)"
    audio = ["aresample=48000:async=1:first_pts=0", "aformat=channel_layouts=stereo",
             f"asetnsamples=n={max(1, 48000 // fps)}:p=1", *(f"aselect='{e}'" for e in exprs), "asetpts=N/SR/TB"]
    return video, audio


def landscape_ass(text: str) -> str:
    """Reposiciona um ASS feito para 1080x1920 numa tela 16:9: o que era centralizado continua no centro, o que
    estava encostado na esquerda ou na direita continua encostado no mesmo lado; a escala vertical nao muda."""
    extra = LANDSCAPE_PLAY_W - PLAY_W

    def move(m: re.Match) -> str:
        x = int(m.group(1))
        nx = x + extra // 2 if x == PLAY_W // 2 else (x + extra if x > PLAY_W // 2 else x)
        return f"\\pos({nx},"

    text = text.replace(f"PlayResX: {PLAY_W}", f"PlayResX: {LANDSCAPE_PLAY_W}", 1)
    return re.sub(r"\\pos\((\d+),", move, text)


def horizontal_overlays(plan: dict, brand: dict, words: list[Word], out_dur: float) -> str | None:
    """Textos na tela do corte longo: nenhum, a menos que legenda, gancho, @ do streamer, notas ou chamada final
    tenham sido ligados de proposito no plano (os cortes horizontais observados nao queimam texto)."""
    cap_cfg = dict(plan.get("captions") or {})
    captions_on = cap_cfg.get("enabled") is True and cap_cfg.get("style", "none") != "none" and bool(words)
    hook = plan.get("hook") if isinstance(plan.get("hook"), dict) else None
    if hook and (hook.get("enabled") is False or not str(hook.get("text") or "").strip()):
        hook = None
    tag_cfg = plan.get("nametag") or {}
    nametag = None
    if tag_cfg.get("enabled") and str(tag_cfg.get("text") or "").strip():
        spot = TAG_POSITIONS.get(tag_cfg.get("position"), TAG_POSITIONS["bottom_left"])
        nametag = {"text": str(tag_cfg["text"]).strip()[:40], **spot}
    texts = [t for t in plan.get("texts") or [] if isinstance(t, dict) and t.get("text")]
    cta = None
    if (plan.get("brand") or {}).get("cta") is True and brand.get("cta_text"):
        cta = {"text": brand["cta_text"], "duration": float(brand.get("cta_duration", 2.5)),
               "background": brand.get("accent", "#E11D48")}
    if not (captions_on or hook or nametag or texts or cta):
        return None
    if captions_on and "position" not in cap_cfg:
        cap_cfg["position"] = 0.77  # parte de baixo da tela (limite da area segura)
    hook_out = None
    if hook:
        start, end = float(hook.get("start", 0.0)), float(hook.get("end", 2.6))
        hook_out = {**hook, "start": start, "end": out_dur if hook.get("persistent") else min(out_dur, end)}
    ass = build_ass(words if captions_on else [], cap_cfg if captions_on else {"enabled": False, "style": "none"},
                    duration=out_dur, hook=hook_out, texts=texts, cta=cta, nametag=nametag)
    return landscape_ass(ass)


def render_horizontal(
    src: Path,
    clip_start: float,
    clip_end: float,
    plan: dict,
    out_dir: Path,
    *,
    brand: dict | None = None,
    music_path: Path | None = None,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    quality: str = "final",
    basename: str = "clip",
) -> RenderResult:
    """Corte longo 16:9 (1920x1080): a live como foi transmitida, sem os trechos mortos, com fade de entrada do
    preto, o mesmo tratamento de audio dos cortes verticais e a miniatura do YouTube como capa."""
    settings = get_settings()
    info = probe(src)
    brand = brand or {}
    out_dir.mkdir(parents=True, exist_ok=True)
    work = settings.temp_dir / f"render_{out_dir.name}_{basename}"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    (work / "fonts").mkdir(parents=True)
    for fname in FONT_FILES.values():
        fpath = settings.fonts_dir / fname
        if fpath.exists():
            shutil.copy(fpath, work / "fonts" / fname)

    fps = int(plan.get("fps") or 30)
    src_dur = max(0.5, clip_end - clip_start)
    silence = plan.get("silence") or {}
    raw_keep = [(float(a), float(b)) for a, b in (silence.get("keep") or [])] if silence.get("enabled") else []
    frames = grid_keep(raw_keep or [(0.0, src_dur)], src_dur, fps)
    if not frames:
        frames = grid_keep([(0.0, src_dur)], src_dur, fps)
    last = int(math.floor(src_dur * fps + 1e-6))
    cut = not (len(frames) == 1 and frames[0][0] == 0 and frames[0][1] >= last)
    tmap = TimeMap([(i / fps, j / fps) for i, j in frames])
    out_dur = round(sum(j - i for i, j in frames) / fps, 4)
    fade_in = max(0.0, min(3.0, float(plan.get("fade_in", 0.5) or 0.0)))

    inputs: list[str] = ["-ss", f"{clip_start:.3f}", "-t", f"{src_dur:.3f}", "-i", str(src)]
    n_in = 1
    g: list[str] = []
    # grade fixa a partir do ponto de entrada (start_time=0): imagem e som contam os mesmos instantes k/fps
    vkeep, akeep = keep_chains(frames, fps, cut)
    g.append(f"[0:v]{vkeep},setsar=1[hsrc]")
    sw, sh = info.display_size
    if sh and abs(sw / sh - H_OUT_W / H_OUT_H) <= 0.02:
        g.append(f"[hsrc]scale={H_OUT_W}:{H_OUT_H}[comp]")
    else:
        # outra proporcao (4:3, ultrawide, vertical): o quadro inteiro sobre o proprio fundo desfocado
        s = min(H_OUT_W / max(1, sw), H_OUT_H / max(1, sh))
        fw, fh = min(H_OUT_W, even(sw * s)), min(H_OUT_H, even(sh * s))
        g.append("[hsrc]split[hA][hB]")
        g.append(f"[hB]scale=192:108:force_original_aspect_ratio=increase,crop=192:108,gblur=sigma=6,"
                 f"scale={H_OUT_W}:{H_OUT_H},eq=brightness=-0.12:saturation=0.85[hbg]")
        g.append(f"[hA]scale={fw}:{fh}[hfg]")
        g.append(f"[hbg][hfg]overlay={(H_OUT_W - fw) // 2}:{(H_OUT_H - fh) // 2}[comp]")

    # ------------------------------------------------------------- palavras (SRT de acompanhamento) e bipe
    audio = plan.get("audio") or {}
    bleep_mode = str((audio.get("bleep") or {}).get("mode") or "off")
    bleep_scope = float((audio.get("bleep") or {}).get("until") or 0.0)
    bleep_spans: list[tuple[float, float]] = []
    words: list[Word] = []
    for w in plan.get("words") or []:
        t0, t1, text = float(w["t0"]), float(w["t1"]), str(w["text"])
        t1 = max(t1, t0 + 0.02)  # palavra com duracao zero na transcricao nao some da legenda
        if not tmap.is_kept((t0 + t1) / 2):
            continue
        a, b = tmap.to_output(t0), tmap.to_output(t1)
        if bleep_mode in ("beep", "mute") and is_profane(text) and (not bleep_scope or a < bleep_scope):
            text = mask(text)
            bleep_spans.append((max(0.0, a - 0.03), b + 0.03))
        words.append(Word(a, b, text))
    words = sorted((w for w in words if w.t1 > w.t0 and w.t0 < out_dur), key=lambda w: w.t0)

    post: list[str] = []
    if fade_in > 0:
        post.append(f"fade=t=in:st=0:d={fade_in:.3f}")
    ass_text = horizontal_overlays(plan, brand, words, out_dur)
    if ass_text:
        (work / "captions.ass").write_text(ass_text, encoding="utf-8")
        post.append("subtitles=captions.ass:fontsdir=fonts")
    g.append(f"[comp]{','.join(post) or 'null'}[titled]")

    brand_opts = plan.get("brand") or {}
    logo_path = Path(brand["logo_path"]) if brand.get("logo_path") else None
    if brand_opts.get("logo", True) and logo_path and logo_path.exists():
        inputs += ["-i", str(logo_path)]
        lw = int(brand.get("logo_width", 170))
        margin = 40
        pos = brand.get("logo_position", "top_left")
        lx = str(margin) if pos.endswith("left") else f"W-w-{margin}"
        ly = str(margin) if pos.startswith("top") else f"H-h-{margin}"
        opacity = float(brand.get("logo_opacity", 0.92))
        g.append(f"[{n_in}:v]scale={lw}:-1,format=rgba,colorchannelmixer=aa={opacity:.2f}[logo]")
        g.append(f"[titled][logo]overlay={lx}:{ly},format=yuv420p[vout]")
        n_in += 1
    else:
        g.append("[titled]format=yuv420p[vout]")

    # ------------------------------------------------------------- audio
    if info.has_audio:
        # pedacos de 1/fps s alinhados a mesma grade da imagem: o aselect corta o som nos mesmos instantes
        chain = list(akeep)
        if bleep_spans:
            chain.append("volume=0:enable='" + sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in bleep_spans]) + "'")
        if audio.get("denoise"):
            chain.append("afftdn=nr=12:nf=-32")
        gain = float(audio.get("gain_db", 0.0))
        if abs(gain) > 0.05:
            chain.append(f"volume={gain:.1f}dB")
        if audio.get("normalize", True):
            if audio.get("tame_peaks", True):
                chain.append("acompressor=threshold=0.1:ratio=3:attack=5:release=150:knee=4")
            chain += ["loudnorm=I=-14:TP=-1.5:LRA=11", "aresample=48000"]
        if fade_in > 0:
            chain.append(f"afade=t=in:st=0:d={min(0.3, fade_in):.3f}")
        g.append(f"[0:a]{','.join(chain)}[voice]")
    else:
        g.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{out_dur:.3f}[voice]")

    mix_labels = ["[voice]"]
    if bleep_spans and bleep_mode == "beep":
        expr = sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in bleep_spans])
        g.append(f"sine=frequency=1000:sample_rate=48000,atrim=0:{out_dur:.3f},aformat=channel_layouts=stereo,"
                 f"volume='0.16*({expr})':eval=frame[beep]")
        mix_labels.append("[beep]")
    if music_path and music_path.exists():
        inputs += ["-stream_loop", "-1", "-i", str(music_path)]
        mg = float(audio.get("music_gain_db", -20))
        g.append("[voice]asplit[voice][voicekey]")
        g.append(f"[{n_in}:a]aresample=48000,aformat=channel_layouts=stereo,volume={mg:.1f}dB,"
                 f"atrim=0:{out_dur:.3f}[musraw]")
        g.append("[musraw][voicekey]sidechaincompress=threshold=0.04:ratio=8:attack=15:release=350[music]")
        mix_labels.append("[music]")
        n_in += 1
    if len(mix_labels) > 1:
        g.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:normalize=0:duration=first,"
                 "alimiter=limit=0.97[aout]")
    else:
        g.append("[voice]alimiter=limit=0.97[aout]")

    (work / "graph.txt").write_text(";\n".join(g) + "\n", encoding="utf-8")
    out_file = out_dir / f"{basename}.mp4"
    tmp_file = work / "out.mp4"
    args = [*inputs, "-/filter_complex", "graph.txt", "-map", "[vout]", "-map", "[aout]",
            *encoder_args(fps, quality), "-r", str(fps), "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{out_dur:.3f}", "-movflags", "+faststart", str(tmp_file)]
    try:
        run_ffmpeg(args, duration=out_dur, on_progress=on_progress, is_cancelled=is_cancelled, cwd=work)
        shutil.move(str(tmp_file), str(out_file))
        real = probe(out_file)
        cover = out_dir / f"{basename}.jpg"
        cover_t = max(0.0, min(src_dur - 0.1, float(plan.get("cover_t", 1.0))))
        if not tmap.is_kept(cover_t):  # a capa sai de um momento que ficou no corte
            cover_t = next((a for a, b in tmap.keep if a > cover_t), tmap.keep[-1][0])
        thumb_text = str(plan.get("thumb_text") or "")
        try:
            make_thumbnail(src, clip_start + cover_t, cover, text=thumb_text, cam_rect=plan.get("facecam"),
                           fonts_dir=settings.fonts_dir, base_out=base_path(cover))
            # quadro do original guardado: a capa pode ganhar o texto editado no painel sem renderizar de novo
            save_base(cover, base_path(cover), fmt="horizontal", cam_rect=plan.get("facecam"),
                      text=thumb_text.strip())
        except (FFmpegError, OSError, ValueError):
            remove_cover_files(cover)
            extract_frame(out_file, min(tmap.to_output(cover_t), max(0.0, real.duration - 0.2)), cover)
        srt = out_dir / f"{basename}.srt"
        srt.write_text(build_srt(words), encoding="utf-8")
        if ass_text:
            shutil.copy(work / "captions.ass", out_dir / f"{basename}.ass")
        else:  # textos desligados depois de um render anterior: o .ass antigo nao vale mais
            (out_dir / f"{basename}.ass").unlink(missing_ok=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    from .ffmpeg import pick_video_encoder

    return RenderResult(output=out_file, cover=cover, srt=srt, duration=real.duration, encoder=pick_video_encoder())


# a capa ganha o texto da capa quando o corte e gravado (titulos da IA no fim do render, edicao no painel)
install_clip_cover_hook()
