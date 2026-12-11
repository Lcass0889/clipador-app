"""Marca d'agua anti-roubo (trazida do Clipador Pro Mark 3).

O texto (o @ do canal) vai por cima do video, semitransparente, dentro do proprio arquivo ASS das legendas:
- static: parado numa posicao escolhida;
- moving: troca de lugar a cada 8 s deslizando entre pontos do centro do quadro, o que impede tirar a marca
  com um corte simples ou um borrao fixo.

Vale para os cortes (media/captions.build_ass) e para as historias (stories/render).
"""

from __future__ import annotations

from dataclasses import dataclass

MODES = ("off", "static", "moving")
POSITIONS = ("center", "lower", "top_right", "bottom_left")
STEP_SECONDS = 8.0


@dataclass(frozen=True)
class Watermark:
    text: str
    mode: str = "static"
    position: str = "center"

    @property
    def active(self) -> bool:
        return bool(self.text) and self.mode in ("static", "moving")


def _clean(text: str) -> str:
    # chaves e barra invertida sao comandos no ASS; quebra de linha nao faz sentido numa marca
    out = "".join(ch for ch in (text or "") if ch not in "{}\\\r\n").strip()
    return out[:60]


def from_settings() -> Watermark:
    """A marca configurada em Configuracoes (CLIPADOR_WATERMARK_*)."""
    from ..config import get_settings

    s = get_settings()
    mode = s.watermark_mode if s.watermark_mode in MODES else "off"
    pos = s.watermark_position if s.watermark_position in POSITIONS else "center"
    return Watermark(_clean(s.watermark_text), mode, pos)


def _ass_time(t: float) -> str:
    t = max(0.0, float(t))
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def style_line(play_w: int, play_h: int) -> str:
    """Estilo "Watermark": letra branca pesada, ~55% de opacidade, contorno escuro fino."""
    size = max(24, round(38 * play_h / 1920)) if play_h >= play_w else max(24, round(34 * play_h / 1080))
    return (f"Style: Watermark,Poppins ExtraBold,{size},&H70FFFFFF,&H70FFFFFF,&H90000000,&H00000000,0,0,0,0,"
            "100,100,1,0,1,2,0,5,30,30,30,1")


def _point(position: str, w: int, h: int) -> tuple[int, int]:
    return {
        "center": (w // 2, h // 2),
        "lower": (w // 2, int(h * 0.68)),
        "top_right": (int(w * 0.80), int(h * 0.20)),
        "bottom_left": (int(w * 0.22), int(h * 0.72)),
    }.get(position, (w // 2, h // 2))


def events(wm: Watermark, duration: float, play_w: int, play_h: int, layer: int = 6) -> list[str]:
    """Linhas "Dialogue" da marca para um video de `duration` segundos (vazio quando desligada)."""
    if not wm.active or duration <= 0:
        return []
    text = _clean(wm.text)
    if not text:
        return []
    if wm.mode == "static":
        x, y = _point(wm.position, play_w, play_h)
        return [f"Dialogue: {layer},{_ass_time(0)},{_ass_time(duration)},Watermark,,0,0,0,,"
                f"{{\\an5\\pos({x},{y})}}{text}"]
    path = [
        (int(play_w * 0.27), int(play_h * 0.40)),
        (int(play_w * 0.73), int(play_h * 0.60)),
        (int(play_w * 0.27), int(play_h * 0.60)),
        (int(play_w * 0.73), int(play_h * 0.40)),
        (play_w // 2, play_h // 2),
    ]
    out: list[str] = []
    t, i = 0.0, 0
    while t < duration - 0.01:
        t1 = min(duration, t + STEP_SECONDS)
        (x1, y1), (x2, y2) = path[i % len(path)], path[(i + 1) % len(path)]
        out.append(f"Dialogue: {layer},{_ass_time(t)},{_ass_time(t1)},Watermark,,0,0,0,,"
                   f"{{\\an5\\move({x1},{y1},{x2},{y2})}}{text}")
        t, i = t1, i + 1
    return out
