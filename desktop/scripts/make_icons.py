"""Gera os icones do app desktop a partir da marca do Clipador (a mesma de frontend/public/favicon.svg).

A marca: um quadrado grafite de cantos arredondados, uma trilha de linha do tempo e o corte em amarelo.

Uso (Pillow ja esta instalado no ambiente do backend):
    C:\\Clipador\\backend\\.venv\\Scripts\\python.exe desktop\\scripts\\make_icons.py

Saidas em desktop\\assets:
    icon.ico     16, 24, 32, 48, 64, 128 e 256 px (BMP ate 128, PNG em 256)
    icon.png     512 px (janela em desenvolvimento, splash e notificacoes)
    tray.png     32 px  (bandeja)
    tray@2x.png  64 px
"""

from __future__ import annotations

import io
import math
import struct
from pathlib import Path

from PIL import Image, ImageDraw

ASSETS = Path(__file__).resolve().parents[1] / "assets"

# Cores da marca (frontend/src/styles/app.css)
PANEL = (0x1F, 0x21, 0x25, 255)   # --panel
EDGE = (0x3A, 0x3E, 0x45, 255)    # contorno discreto: separa o icone de barras de tarefas escuras
TRACK = (0x47, 0x4C, 0x55, 255)   # trilha
ACCENT = (0xFF, 0xD8, 0x4D, 255)  # --accent

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)

# Geometria no quadro de 32 unidades do favicon: (x0, y0, x1, y1, raio)
TILE = (0.0, 0.0, 32.0, 32.0, 6.0)
BAR = (5.0, 14.0, 27.0, 18.0, 1.0)
CLIP = (11.0, 9.0, 21.0, 23.0, 1.5)


def _box(shape: tuple[float, float, float, float, float], size: int, ss: int, snap: bool) -> tuple[list[float], float]:
    """Converte uma forma do quadro de 32 unidades para o canvas ampliado (size * ss)."""
    k = size / 32.0
    x0, y0, x1, y1, r = (v * k for v in shape)
    if snap:
        # Em tamanhos pequenos as bordas caem em pixels inteiros (abre para fora, mantendo a simetria).
        x0, y0, x1, y1 = math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)
    return [x0 * ss, y0 * ss, x1 * ss - 1, y1 * ss - 1], r * ss


def draw_mark(size: int) -> Image.Image:
    """Desenha a marca em `size` px, com superamostragem para bordas limpas."""
    ss = 8 if size <= 64 else 4
    snap = size <= 64
    canvas = Image.new("RGBA", (size * ss, size * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(canvas)

    box, radius = _box(TILE, size, ss, False)
    d.rounded_rectangle(box, radius=radius, fill=EDGE)
    edge = max(1.0, size / 64.0) * ss if size >= 32 else 0.0
    if edge:
        inner = [box[0] + edge, box[1] + edge, box[2] - edge, box[3] - edge]
        d.rounded_rectangle(inner, radius=max(0.0, radius - edge), fill=PANEL)
    else:
        d.rounded_rectangle(box, radius=radius, fill=PANEL)

    box, radius = _box(BAR, size, ss, snap)
    d.rounded_rectangle(box, radius=radius if size >= 32 else 0, fill=TRACK)
    box, radius = _box(CLIP, size, ss, snap)
    d.rounded_rectangle(box, radius=radius if size >= 24 else 0, fill=ACCENT)

    return canvas.resize((size, size), Image.LANCZOS)


def _ico_bmp(img: Image.Image) -> bytes:
    """Entrada BMP de 32 bits para o .ico: cabecalho DIB, pixels BGRA de baixo para cima e mascara AND."""
    w, h = img.size
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    bgra = img.transpose(Image.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
    row = ((w + 31) // 32) * 4
    alpha = img.getchannel("A").transpose(Image.FLIP_TOP_BOTTOM)
    mask = bytearray()
    for y in range(h):
        bits = bytearray(row)
        for x in range(w):
            if alpha.getpixel((x, y)) == 0:
                bits[x // 8] |= 0x80 >> (x % 8)
        mask += bits
    return header + bgra + bytes(mask)


def _ico_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def write_ico(path: Path, images: dict[int, Image.Image]) -> None:
    entries = [(s, _ico_png(images[s]) if s >= 256 else _ico_bmp(images[s])) for s in sorted(images)]
    out = bytearray(struct.pack("<HHH", 0, 1, len(entries)))
    offset = 6 + 16 * len(entries)
    for size, data in entries:
        dim = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for _, data in entries:
        out += data
    path.write_bytes(bytes(out))


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    images = {s: draw_mark(s) for s in ICO_SIZES}
    write_ico(ASSETS / "icon.ico", images)
    draw_mark(512).save(ASSETS / "icon.png", optimize=True)
    draw_mark(32).save(ASSETS / "tray.png", optimize=True)
    draw_mark(64).save(ASSETS / "tray@2x.png", optimize=True)

    with Image.open(ASSETS / "icon.ico") as ico:
        found = sorted(s[0] for s in ico.info.get("sizes", set()))
    if found != list(ICO_SIZES):
        raise SystemExit(f"icon.ico saiu com tamanhos inesperados: {found}")
    for name in ("icon.ico", "icon.png", "tray.png", "tray@2x.png"):
        print(f"{name:12s} {(ASSETS / name).stat().st_size:>7d} bytes")


if __name__ == "__main__":
    main()
