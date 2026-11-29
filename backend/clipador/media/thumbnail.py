"""Miniatura (capa) dos cortes longos horizontais: JPEG 1280x720 para o YouTube.

Receita das miniaturas dos canais oficiais de cortes observados (8 de 8 mostram o rosto do streamer; 6 de 8 tem
texto grande em caixa alta, branco com contorno escuro e uma palavra de destaque em amarelo): o rosto ampliado a
esquerda (~45% da largura), 3 a 6 palavras grandes a direita e o quadro da live escurecido como contexto. Sem a
area da camera marcada, o texto vai sobre o quadro inteiro escurecido. O canto inferior direito fica livre, onde
o YouTube desenha a duracao do video.
"""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from .ffmpeg import extract_frame

THUMB_W, THUMB_H = 1280, 720
CAM_PANEL = 0.45  # fracao da largura ocupada pelo rosto ampliado
ACCENT = "#FFD400"  # ultima palavra do texto
SEAM_PX = 10  # faixa preta entre o rosto e o contexto
# fontes pesadas da pasta de fontes do programa, em ordem de preferencia (Anton e condensada: cabe mais texto)
FONT_CHOICES = ("Anton-Regular.ttf", "ArchivoBlack-Regular.ttf")
MAX_WORDS = 6
MAX_SIZE, MIN_SIZE = 150, 40  # tamanho da fonte (px); maiusculas de ~110 px no maximo, como nas observadas


# palavras que nao fecham o texto da capa ("DA PRA", "O TIRO DE"): o corte para antes delas
_LOOSE_END = {"a", "o", "as", "os", "e", "de", "da", "do", "das", "dos", "pra", "pro", "para", "na", "no", "nas",
              "nos", "em", "um", "uma", "que", "com", "por", "se", "ao", "à", "mas", "ou", "the", "of", "to", "and"}


def cut_cover_words(words: list[str], max_words: int = MAX_WORDS) -> list[str]:
    """No maximo `max_words` palavras, cortando num lugar que faz sentido: no fim de uma frase ou numa virgula se
    houver, nunca terminando em "PRA", "DE", "A"... ("NÃO, NÃO DÁ, MANO. DÁ PRA VOLTAR" -> "NÃO, NÃO DÁ, MANO.")."""
    words = [w for w in words if w]
    if len(words) <= max_words:
        return words
    head = words[:max_words]
    for marks in (".!?…", ",;:"):
        for i in range(len(head) - 1, 0, -1):
            if head[i][-1] in marks:
                head = head[: i + 1]
                break
        else:
            continue
        break
    while len(head) > 1 and head[-1].strip(",;:").lower() in _LOOSE_END:
        head.pop()
    head[-1] = head[-1].rstrip(",;:")
    return head


def thumb_words(text: str) -> list[str]:
    """Texto da miniatura: ate 6 palavras, em caixa alta, sem espacos repetidos, cortado num ponto que faz sentido."""
    words = [w for w in re.split(r"\s+", str(text or "").strip()) if w]
    return [w.upper() for w in cut_cover_words(words)]


def make_thumbnail(src: str | Path, t: float, out: str | Path, *, text: str = "", cam_rect: dict | None = None,
                   fonts_dir: Path | None = None, base_out: str | Path | None = None) -> Path:
    """Gera a miniatura a partir do quadro do video original no instante `t` (segundos do arquivo). Com `base_out`,
    o quadro limpo (sem texto) fica guardado ali: a capa pode ser montada de novo com outro texto sem o FFmpeg."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    frame_path = out.with_name(f"{out.stem}_quadro.jpg")
    try:
        extract_frame(src, t, frame_path)
        with Image.open(frame_path) as im:
            frame = im.convert("RGB")
    finally:
        frame_path.unlink(missing_ok=True)
    if base_out is not None:
        frame.save(base_out, "JPEG", quality=92)
    img = compose_thumbnail(frame, text=text, cam_rect=cam_rect, fonts_dir=fonts_dir)
    img.save(out, "JPEG", quality=90, optimize=True)
    return out


def _cam_box(cam_rect: dict | None, size: tuple[int, int]) -> tuple[int, int, int, int] | None:
    if not isinstance(cam_rect, dict):
        return None
    try:
        x, y, w, h = (float(cam_rect[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    fw, fh = size
    x0, y0 = int(max(0.0, min(1.0, x)) * fw), int(max(0.0, min(1.0, y)) * fh)
    x1, y1 = int(max(0.0, min(1.0, x + w)) * fw), int(max(0.0, min(1.0, y + h)) * fh)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return None
    return x0, y0, x1, y1


def compose_thumbnail(frame: Image.Image, *, text: str = "", cam_rect: dict | None = None,
                      fonts_dir: Path | None = None) -> Image.Image:
    """Monta a miniatura (so Pillow, sem FFmpeg) a partir de um quadro RGB do video original."""
    frame = frame.convert("RGB")
    canvas = Image.new("RGB", (THUMB_W, THUMB_H), "black")
    box = _cam_box(cam_rect, frame.size)
    if box:
        panel = round(THUMB_W * CAM_PANEL)
        # contexto: o meio do quadro da live (onde fica o jogo ou o video reagido), escurecido ~28%
        context = ImageOps.fit(frame, (THUMB_W - panel, THUMB_H), Image.LANCZOS, centering=(0.5, 0.5))
        canvas.paste(ImageEnhance.Brightness(context).enhance(0.72), (panel, 0))
        # rosto: a area da camera ampliada para a coluna da esquerda (recorte no centro da camera)
        face = ImageOps.fit(frame.crop(box), (panel, THUMB_H), Image.LANCZOS, centering=(0.5, 0.42))
        face = ImageEnhance.Color(ImageEnhance.Contrast(face).enhance(1.08)).enhance(1.1)
        canvas.paste(face, (0, 0))
        ImageDraw.Draw(canvas).rectangle((panel - SEAM_PX // 2, 0, panel + SEAM_PX // 2, THUMB_H), fill="black")
        text_box = (panel + 34, 48, THUMB_W - 34, THUMB_H - 120)
    else:
        full = ImageOps.fit(frame, (THUMB_W, THUMB_H), Image.LANCZOS, centering=(0.5, 0.5))
        canvas.paste(ImageEnhance.Brightness(full).enhance(0.6), (0, 0))
        text_box = (70, 60, THUMB_W - 70, THUMB_H - 120)
    words = thumb_words(text)
    if words:
        canvas = _draw_text(canvas, words, text_box, fonts_dir)
    return canvas


def _font_path(fonts_dir: Path | None) -> Path | None:
    for name in FONT_CHOICES:
        if fonts_dir and (Path(fonts_dir) / name).exists():
            return Path(fonts_dir) / name
    return None


def _font(path: Path | None, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if path is not None:
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size)


def _splits(n: int, k: int) -> list[list[int]]:
    """Todas as formas de dividir n palavras em k linhas (indices de inicio de cada linha)."""
    if k == 1:
        return [[0]]
    out: list[list[int]] = []

    def rec(start: int, left: int, acc: list[int]) -> None:
        if left == 1:
            out.append(acc)
            return
        for cut in range(start + 1, n - left + 2):
            rec(cut, left - 1, [*acc, cut])

    rec(0, k, [0])
    return out


def _layout(words: list[str], path: Path | None, box_w: int, box_h: int):
    """Maior fonte em que o texto cabe na caixa, com linhas equilibradas (no maximo 3)."""
    best = None
    for size in range(MAX_SIZE, MIN_SIZE - 1, -6):
        font = _font(path, size)
        stroke = max(5, round(size * 0.075))
        space = font.getlength(" ")
        widths = [font.getlength(w) for w in words]
        cap = -font.getbbox("H", anchor="ls")[1]
        pitch = int(cap * 1.34) + stroke
        for k in range(1, min(3, len(words)) + 1):
            height = cap + (k - 1) * pitch + 2 * stroke
            if height > box_h:
                break
            options = []
            for starts in _splits(len(words), k):
                bounds = [*starts, len(words)]
                lines = [list(range(bounds[i], bounds[i + 1])) for i in range(k)]
                line_w = [sum(widths[j] for j in ln) + space * (len(ln) - 1) for ln in lines]
                options.append((max(line_w), lines))
            widest, lines = min(options, key=lambda o: o[0])
            if widest + 2 * stroke <= box_w:
                return font, lines, stroke, cap, pitch, space, widths
        best = (font, [list(range(len(words)))], stroke, cap, pitch, space, widths)
    return best


def _draw_text(canvas: Image.Image, words: list[str], box: tuple[int, int, int, int],
               fonts_dir: Path | None) -> Image.Image:
    x0, y0, x1, y1 = box
    font, lines, stroke, cap, pitch, space, widths = _layout(words, _font_path(fonts_dir), x1 - x0, y1 - y0)
    total = cap + (len(lines) - 1) * pitch + 2 * stroke
    top = y0 + max(0, (y1 - y0 - total) // 2)
    placed: list[tuple[float, float, str, str]] = []  # (x, linha de base, palavra, cor)
    for i, line in enumerate(lines):
        line_w = sum(widths[j] for j in line) + space * (len(line) - 1)
        x = x0 + ((x1 - x0) - line_w) / 2
        base = top + stroke + cap + i * pitch
        for j in line:
            placed.append((x, base, words[j], ACCENT if j == len(words) - 1 else "#FFFFFF"))
            x += widths[j] + space
    return _paint_words(canvas, placed, font, stroke)


def _paint_words(canvas: Image.Image, placed: list[tuple[float, float, str, str]], font, stroke: int, *,
                 shadow_dx: int = 6, shadow_dy: int = 7, shadow_blur: int = 7) -> Image.Image:
    """Desenha as palavras ja posicionadas (x, linha de base, palavra, cor): sombra desfocada, contorno preto, cor."""
    # sombra suave por baixo do contorno: o texto descola do fundo mesmo em cena clara
    shadow = Image.new("L", canvas.size, 0)
    sd = ImageDraw.Draw(shadow)
    for x, base, word, _ in placed:
        sd.text((x + shadow_dx, base + shadow_dy), word, font=font, fill=170, anchor="ls", stroke_width=stroke,
                stroke_fill=170)
    shadow = shadow.filter(ImageFilter.GaussianBlur(shadow_blur))
    canvas = Image.composite(Image.new("RGB", canvas.size, "black"), canvas, shadow)
    draw = ImageDraw.Draw(canvas)
    for x, base, word, color in placed:
        draw.text((x, base), word, font=font, fill=color, anchor="ls", stroke_width=stroke, stroke_fill="black")
    return canvas


# ============================================================================ capa vertical (Shorts/Reels/TikTok)
# Capa 1080x1920 dos cortes verticais: o quadro do corte SEM legenda, gancho, CTA nem logo (sai do mesmo grafo do
# FFmpeg, antes dos textos) e o "texto da capa" grande por cima. Receita dos canais de cortes: caixa alta condensada
# (Anton), branco com contorno preto grosso e sombra, ultima palavra em amarelo, 1 a 3 linhas equilibradas, nunca
# sobre o rosto. O centro do texto fica de preferencia dentro do recorte quadrado do meio da tela (o que sobra na
# grade do YouTube e na do TikTok/Instagram), com margem lateral para nao encostar na borda.
COVER_W, COVER_H = 1080, 1920
V_MARGIN_X = 80  # margem lateral do texto
V_MAX_SIZE, V_MIN_SIZE = 230, 84  # tamanho da fonte (px): maiusculas de ~95 a ~200 px
V_MAX_BLOCK_H = 760  # altura maxima do bloco de texto
# recorte 3:4 do meio da tela (240..1680): o que aparece na grade do perfil do TikTok e do Instagram
GRID_TOP, GRID_BOTTOM = (COVER_H - COVER_W * 4 // 3) // 2, (COVER_H + COVER_W * 4 // 3) // 2
EDGE_PAD = 110  # o texto nao encosta no topo nem no pe da imagem
FACE_GROW = 0.15  # o rosto detectado e ampliado 15% antes de proibir a area
SIZE_STEPS = (1.0, 0.86, 0.74)  # tamanhos tentados (fracao do maximo) quando o texto grande cobriria um rosto


def _stroke_for(size: int) -> int:
    return max(6, round(size * 0.08))


def _line_plan(words: list[str], path: Path | None, max_w: int, max_h: int, max_size: int = V_MAX_SIZE):
    """Escolhe a quebra (1 a 3 linhas) e o maior tamanho de fonte que cabem: prefere linhas equilibradas e evita
    palavra curta sozinha numa linha ("DE", "A")."""
    ref = _font(path, 100)
    space_ref = ref.getlength(" ")
    widths_ref = [ref.getlength(w) for w in words]
    cap_ref = -ref.getbbox("H", anchor="ls")[1]
    best = None
    for k in range(1, min(3, len(words)) + 1):
        for starts in _splits(len(words), k):
            bounds = [*starts, len(words)]
            lines = [list(range(bounds[i], bounds[i + 1])) for i in range(k)]
            line_w = [sum(widths_ref[j] for j in ln) + space_ref * (len(ln) - 1) for ln in lines]
            # tamanho que cabe na largura (o contorno soma dos dois lados) e na altura
            size_w = max_w / (max(line_w) / 100 + 2 * 0.08)
            pitch_ref = cap_ref * 1.2 + 2 * 0.08 * 100
            size_h = max_h / ((cap_ref + (k - 1) * pitch_ref + 2 * 0.08 * 100) / 100)
            size = int(min(max_size, size_w, size_h))
            if size < V_MIN_SIZE and k < min(3, len(words)):
                continue
            score = size * (1.0 - 0.04 * (k - 1))
            if k > 1:
                if any(len(ln) == 1 and len(words[ln[0]]) <= 2 for ln in lines):
                    score *= 0.78  # "DE" ou "A" sozinho numa linha
                if min(line_w) / max(line_w) < 0.4:
                    score *= 0.9  # linhas muito desiguais
            if best is None or score > best[0]:
                best = (score, max(V_MIN_SIZE, size), lines)
    _, size, lines = best
    # confere com a fonte de verdade (a largura nao escala exatamente) e reduz ate caber
    while True:
        font = _font(path, size)
        stroke = _stroke_for(size)
        space = font.getlength(" ")
        widths = [font.getlength(w) for w in words]
        widest = max(sum(widths[j] for j in ln) + space * (len(ln) - 1) for ln in lines)
        if widest + 2 * stroke <= max_w or size <= V_MIN_SIZE:
            break
        size -= 4
    cap = -font.getbbox("H", anchor="ls")[1]
    pitch = int(cap * 1.2) + 2 * stroke
    return font, lines, stroke, cap, pitch, space, widths


def _text_layer(words: list[str], fonts_dir: Path | None, accent: str, max_size: int = V_MAX_SIZE):
    """Posicoes das palavras num bloco que comeca em (0, 0) e a caixa real (com acentos, cedilha e contorno)."""
    font, lines, stroke, cap, pitch, space, widths = _line_plan(
        words, _font_path(fonts_dir), COVER_W - 2 * V_MARGIN_X, V_MAX_BLOCK_H, max_size)
    line_ws = [sum(widths[j] for j in ln) + space * (len(ln) - 1) for ln in lines]
    block_w = max(line_ws)
    placed: list[tuple[float, float, str, str]] = []
    for i, line in enumerate(lines):
        x = (block_w - line_ws[i]) / 2
        base = cap + i * pitch
        for j in line:
            placed.append((x, base, words[j], accent if j == len(words) - 1 else "#FFFFFF"))
            x += widths[j] + space
    # caixa real das letras desenhadas (acento em "Ã", cedilha em "Ç", contorno)
    x0 = y0 = float("inf")
    x1 = y1 = float("-inf")
    for x, base, word, _ in placed:
        bx0, by0, bx1, by1 = font.getbbox(word, anchor="ls", stroke_width=stroke)
        x0, y0, x1, y1 = min(x0, x + bx0), min(y0, base + by0), max(x1, x + bx1), max(y1, base + by1)
    return font, stroke, placed, (x0, y0, x1, y1)


def _expand(box: tuple[float, float, float, float], frac: float) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = box
    dx, dy = (x1 - x0) * frac / 2, (y1 - y0) * frac / 2
    return x0 - dx, y0 - dy, x1 + dx, y1 + dy


def _overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, w) * max(0.0, h)


def face_boxes_px(faces, size: tuple[int, int] = (COVER_W, COVER_H)) -> list[tuple[float, float, float, float]]:
    """Rostos normalizados (x, y, w, h, ...) em caixas de pixels ampliadas (a testa, o cabelo e o queixo contam)."""
    out = []
    for f in faces or []:
        try:
            x, y, w, h = (float(v) for v in list(f)[:4])
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue
        box = (x * size[0], y * size[1], (x + w) * size[0], (y + h) * size[1])
        out.append(_expand(box, FACE_GROW))
    return out


def pick_text_top(block_h: float, *, gray=None, layout: str = "fill", cam_h: int | None = None,
                  box: tuple[int, int, int, int] | None = None, faces=()) -> tuple[float, dict]:
    """Altura (topo do bloco de texto, em px da capa) com menor penalidade e o detalhe da escolha.

    Penalidades: cobrir rosto (pesa muito), cobrir a faixa da camera no layout dividido, sair do recorte quadrado do
    meio da tela, fundo muito carregado atras do texto e, por layout, a distancia do lugar preferido (logo abaixo
    da emenda da camera; sobre a borda de baixo do quadro do jogo nos layouts com fundo desfocado)."""
    import numpy as np

    faces_px = face_boxes_px(faces)
    lo, hi = EDGE_PAD, COVER_H - EDGE_PAD - block_h
    if hi < lo:
        return max(0.0, (COVER_H - block_h) / 2), {"motivo": "texto maior que a area livre"}
    if layout == "facecam_split" and cam_h:
        prefer = cam_h + 40
    elif layout in ("wide", "fit", "focus") and box:
        prefer = box[3] - block_h * 0.45  # o texto atravessa a borda de baixo do quadro do jogo
    else:
        prefer = COVER_H * 0.64 - block_h / 2  # abaixo do meio (o rosto costuma ficar no terco de cima)
    best = None
    y = lo
    while y <= hi + 0.5:
        top, bottom = y, y + block_h
        rect = (V_MARGIN_X, top, COVER_W - V_MARGIN_X, bottom)
        pen = 0.0
        text_area = (COVER_W - 2 * V_MARGIN_X) * block_h
        for fb in faces_px:
            # olhos, nariz e boca (os 80% de cima da caixa) pesam muito; o queixo e o pescoco, pouco. A fracao e da
            # menor das duas areas: cobrir um pedaco de um rosto em close tambem conta
            core = (fb[0], fb[1], fb[2], fb[1] + (fb[3] - fb[1]) * 0.8)
            chin = (fb[0], core[3], fb[2], fb[3])
            core_area = max(1.0, min(text_area, (core[2] - core[0]) * (core[3] - core[1])))
            chin_area = max(1.0, min(text_area, (chin[2] - chin[0]) * (chin[3] - chin[1])))
            pen += 6.0 * _overlap(rect, core) / core_area + 0.6 * _overlap(rect, chin) / chin_area
        if layout == "facecam_split" and cam_h:
            pen += 3.0 * max(0.0, min(bottom, cam_h) - top) / block_h  # texto em cima da camera
        out = max(0.0, GRID_TOP + 40 - top) + max(0.0, bottom - (GRID_BOTTOM - 40))
        pen += 1.2 * out / 400.0
        if gray is not None:
            g = gray[int(top) // 8: int(bottom) // 8 + 1, V_MARGIN_X // 8: (COVER_W - V_MARGIN_X) // 8]
            if g.size:
                pen += 0.35 * min(1.0, float(np.std(g)) / 70.0)
        pen += 0.35 * abs(top - prefer) / 700.0
        if best is None or pen < best[0] - 1e-9:
            best = (pen, top)
        y += 16
    return best[1], {"penalidade": round(best[0], 3)}


def compose_vertical_cover(base: Image.Image, text: str = "", *, layout: str = "fill", cam_h: int | None = None,
                           box: tuple[int, int, int, int] | None = None, faces=(), fonts_dir: Path | None = None,
                           accent: str = ACCENT) -> Image.Image:
    """Capa vertical 1080x1920 (so Pillow): o quadro limpo do corte e o texto da capa por cima, fora do rosto."""
    import numpy as np

    canvas = base.convert("RGB")
    if canvas.size != (COVER_W, COVER_H):
        canvas = ImageOps.fit(canvas, (COVER_W, COVER_H), Image.LANCZOS, centering=(0.5, 0.5))
    canvas = ImageEnhance.Color(ImageEnhance.Contrast(canvas).enhance(1.06)).enhance(1.08)
    words = thumb_words(text)
    if not words:
        return canvas
    small = np.asarray(canvas.convert("L").resize((COVER_W // 8, COVER_H // 8)), dtype=np.float32)
    # o maior texto que cabe fora do rosto: um texto um pouco menor vale mais que um texto em cima da cara
    best = None
    for scale in SIZE_STEPS:
        layer = _text_layer(words, fonts_dir, accent, int(V_MAX_SIZE * scale))
        bx0, by0, bx1, by1 = layer[3]
        top, why = pick_text_top(by1 - by0, gray=small, layout=layout, cam_h=cam_h, box=box, faces=faces)
        pen = why.get("penalidade", 0.0) + 0.9 * (1.0 - scale)
        if best is None or pen < best[0] - 1e-9:
            best = (pen, top, layer)
    _, top, (font, stroke, placed, (bx0, by0, bx1, by1)) = best
    block_w, block_h = bx1 - bx0, by1 - by0
    dx = (COVER_W - block_w) / 2 - bx0
    dy = top - by0
    # contraste: escurece so a faixa atras do texto, com bordas bem suaves (sem tarja chapada)
    pad = max(50, int(block_h * 0.18))
    band = Image.new("L", canvas.size, 0)
    ImageDraw.Draw(band).rectangle((0, int(top - pad), COVER_W, int(top + block_h + pad)), fill=105)
    band = band.filter(ImageFilter.GaussianBlur(pad * 0.8))
    canvas = Image.composite(Image.new("RGB", canvas.size, "black"), canvas, band)
    moved = [(x + dx, b + dy, w, c) for x, b, w, c in placed]
    size = font.size
    return _paint_words(canvas, moved, font, stroke, shadow_dx=max(6, size // 26), shadow_dy=max(8, size // 20),
                        shadow_blur=max(8, size // 18))
