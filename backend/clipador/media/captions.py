"""Legendas palavra a palavra em ASS (renderizadas pelo libass do FFmpeg) e SRT de acompanhamento.

Regras de legibilidade aplicadas: tempo real de cada palavra (nunca dividido por igual), 1 a 4 palavras
por "pagina", fonte pesada com contorno, uma unica cor de destaque e posicao dentro da area segura
(longe do rodape e da lateral direita, onde ficam os botoes das plataformas).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PLAY_W, PLAY_H = 1080, 1920
SAFE_TOP, SAFE_BOTTOM = 0.10, 0.80  # fracao da altura livre de interface das plataformas
SAFE_WIDTH = 940  # largura util (evita a coluna de botoes a direita)

FONT_FILES = {
    "Anton": "Anton-Regular.ttf",
    "Bangers": "Bangers-Regular.ttf",
    "Poppins ExtraBold": "Poppins-ExtraBold.ttf",
    "Bebas Neue": "BebasNeue-Regular.ttf",
    "Archivo Black": "ArchivoBlack-Regular.ttf",
    "Luckiest Guy": "LuckiestGuy-Regular.ttf",
    "Creepster": "Creepster-Regular.ttf",
}
# largura media de um caractere maiusculo em relacao ao tamanho da fonte, medida no libass do FFmpeg (com 10%
# de folga para o contorno). O libass ajusta o tamanho pela altura total da fonte, entao cada familia sai com
# um tamanho visual diferente: CAP_HEIGHT e a altura das maiusculas (fracao do tamanho), medida do mesmo jeito.
FONT_WIDTH = {"Anton": 0.30, "Bangers": 0.27, "Poppins ExtraBold": 0.42, "Bebas Neue": 0.32,
              "Archivo Black": 0.59, "Luckiest Guy": 0.52, "Creepster": 0.42}
CAP_HEIGHT = {"Anton": 0.55, "Bangers": 0.46, "Poppins ExtraBold": 0.47, "Bebas Neue": 0.60,
              "Archivo Black": 0.61, "Luckiest Guy": 0.66, "Creepster": 0.67}
# palavras curtas que nao devem ficar sozinhas no fim de uma frase da legenda ("nisso, o" / "time inteiro")
DANGLING = {"o", "a", "os", "as", "de", "do", "da", "dos", "das", "e", "que", "um", "uma", "no", "na", "em",
            "pra", "pro", "com", "se", "eu", "tu", "ele", "the", "to", "of", "and", "i"}


def size_for_cap_height(font: str, cap_px: float) -> int:
    """Tamanho de fonte que da maiusculas com `cap_px` de altura (para fontes diferentes terem o mesmo peso)."""
    return int(round(cap_px / CAP_HEIGHT.get(font, 0.55)))

CAPTION_STYLES = {
    "frase": "Frases curtas (estilo cortes de live)",
    "bold_pop": "Destaque com pop",
    "karaoke": "Karaokê progressivo",
    "single_word": "Uma palavra por vez",
    "clean": "Limpa (frase com fundo)",
    "none": "Sem legenda",
}
# gancho/titulo: "outline" = branco com contorno preto grosso, sem caixa (o mais comum nos cortes observados);
# "card" = texto preto em caixa branca (estilo TikTok); "box" = texto branco em caixa escura
HOOK_STYLES = {"outline": "Contorno (sem caixa)", "card": "Caixa branca", "box": "Caixa escura"}
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF️‍⃣]+")

# gancho em duas partes (perfil GTA VI, como nos Shorts BR mais vistos): frase grande na cor do gancho e, embaixo,
# o complemento entre parenteses menor e branco. Ex.: "NEM TUDO É COMO NA PROPAGANDA KKKK" + "(CAIU NO BAIT DO
# TRAILER)". Ate 40 + 30 caracteres.
HOOK_MAIN_MAX, HOOK_PAREN_MAX = 40, 30
HOOK_SUB_MAX = HOOK_MAIN_MAX + 1 + HOOK_PAREN_MAX
HOOK_SUB_SCALE = 0.72  # tamanho do complemento em relacao a frase
PAREN_RE = re.compile(r"^(.*?)\s*(\([^()]*\))\s*$", re.S)


def _cut_words(text: str, limit: int) -> str:
    """Corta no limite sem partir palavra."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit + 1].rsplit(" ", 1)[0] if " " in text[:limit + 1] else text[:limit]
    return cut.rstrip(" ,;:-")


def split_hook(text: str) -> tuple[str, str]:
    """("FRASE", "(COMPLEMENTO)"): o complemento e o trecho final entre parenteses. Sem parenteses, so a frase."""
    m = PAREN_RE.match(str(text or "").strip())
    if not m or not m.group(1).strip():
        return _cut_words(str(text or ""), HOOK_MAIN_MAX), ""
    inner = _cut_words(m.group(2)[1:-1], HOOK_PAREN_MAX - 2)
    return _cut_words(m.group(1), HOOK_MAIN_MAX), (f"({inner})" if inner else "")


DEFAULT_CAPTIONS = {
    "enabled": True, "style": "bold_pop", "font": "Anton", "size": 108,
    "primary": "#FFFFFF", "highlight": "#FFE45E", "outline": "#000000",
    "position": 0.68, "uppercase": True, "max_words": 3,
}


@dataclass
class Word:
    t0: float
    t1: float
    text: str


@dataclass
class Page:
    words: list[Word] = field(default_factory=list)

    @property
    def t0(self) -> float:
        return self.words[0].t0

    @property
    def t1(self) -> float:
        return self.words[-1].t1


def ass_color(hex_color: str, alpha: int = 0) -> str:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def srt_time(t: float) -> str:
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"


def _escape(text: str) -> str:
    # o libass do FFmpeg nao desenha emoji colorido (sairia um quadrado): emoji so nos titulos das plataformas
    text = EMOJI_RE.sub("", text)
    return re.sub(r"\s{2,}", " ", text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " "))


def _display(text: str, uppercase: bool, strip_punct: bool) -> str:
    out = text.strip()
    if strip_punct:
        out = re.sub(r"[.,;:]+$", "", out)
        out = out.strip("\"“”")
    if uppercase:
        out = out.upper()
    return _escape(out)


def _phrase_word(text: str, uppercase: bool, last: bool) -> str:
    """Palavra da legenda em frases. O fim de frase no meio da linha mantem o ponto: sem ele, a maiuscula da frase
    seguinte ficava solta no meio da linha ("é doido Existe uma linha", "fotografada E aí")."""
    if last or uppercase or not re.search(r"[.!?…]+[\"“”]?$", text.strip()):
        return _display(text, uppercase, strip_punct=True)
    return _display(text, uppercase, strip_punct=False)


# legenda em frases: tempo minimo de uma frase na tela (abaixo disso ela so pisca) e ate onde uma frase curta pode
# crescer ao ser juntada com a vizinha (duas linhas de ~18 caracteres)
PHRASE_MIN_S = 0.7
PHRASE_MERGE_GAP = 0.8
PHRASE_MAX_CHARS = 36
HESITATION = ("...", "…", "-", "—")


def _norm(text: str) -> str:
    return re.sub(r"[^\w]", "", text.lower())


def _upper_first(text: str) -> str:
    for i, ch in enumerate(text):
        if ch.isalpha():
            return text[:i] + ch.upper() + text[i + 1:] if ch.islower() else text
        if ch.isdigit():
            return text
    return text


CONTINUES = {"o", "a", "os", "as", "um", "uma", "de", "do", "da", "dos", "das", "e", "em", "no", "na", "nos", "nas",
             "pra", "pro", "para", "com", "por", "pelo", "pela", "que"}


def join_hyphen_words(words: list[Word]) -> list[Word]:
    """"bem" + "-vindos" vira "bem-vindos" (o Whisper entrega a palavra com hifen em pedacos colados). Sem isso a
    legenda mostrava "BEM -VINDOS", "8 -7 -3" e podia partir "escola" / "-família" em duas linhas."""
    out: list[Word] = []
    for w in words:
        t = w.text.strip()
        if out and len(t) > 1 and t[0] == "-" and t[1].isalnum() and out[-1].text.strip()[-1:].isalnum() \
                and w.t0 - out[-1].t1 <= 0.15:
            prev = out[-1]
            out[-1] = Word(prev.t0, max(prev.t1, w.t1), prev.text.rstrip() + t)
            continue
        out.append(w)
    return out


def fix_eu(words: list[Word]) -> list[Word]:
    """"Eu" com maiuscula depois de palavra sem pontuacao: em portugues so abre frase, entao falta o ponto antes
    ("galera Eu simplesmente dormi" vira "galera. Eu simplesmente dormi"). Depois de artigo/preposicao/"que" a frase
    continua e o "Eu" vira "eu". Vale para cortes ja criados, cujas palavras vieram da transcricao antiga."""
    out = list(words)
    for i in range(1, len(out)):
        w, prev = out[i], out[i - 1]
        if w.text.strip().rstrip(".,!?…;:") != "Eu":
            continue
        p = prev.text.rstrip()
        if not p[-1:].isalnum():
            continue
        if _norm(p) in CONTINUES:
            out[i] = Word(w.t0, w.t1, w.text.replace("Eu", "eu", 1))
        else:
            out[i - 1] = Word(prev.t0, prev.t1, p + ".")
    return out


def sentence_case(words: list[Word]) -> list[Word]:
    """Primeira palavra do corte e a primeira depois de um fim de frase com maiuscula. O corte que comeca no meio
    da transcricao ("e a Barbara Streisand ela tinha uma casa", corte 9 da claude-v3) e o ponto do reconhecimento de
    fala seguido de minuscula ("funcione. claro que não") saiam assim na legenda e no SRT. Reticencias nao contam."""
    out: list[Word] = []
    prev = ""
    for w in words:
        p = prev.rstrip().rstrip("\"'”’)")
        text = w.text
        if not prev or (p.endswith((".", "!", "?")) and not p.endswith(("..", "…"))):
            text = _upper_first(text)
        out.append(w if text == w.text else Word(w.t0, w.t1, text))
        if w.text.strip():
            prev = w.text
    return out


def clean_words(words: list[Word]) -> list[Word]:
    """Tira palavras vazias e a repeticao de hesitacao ("É... É os nabos" vira "É os nabos"): a primeira copia so
    piscaria na tela por um instante. A palavra que fica herda o inicio da que saiu."""
    out: list[Word] = []
    for w in words:
        if not w.text.strip():
            continue
        if out:
            prev = out[-1]
            same = _norm(prev.text) and _norm(prev.text) == _norm(w.text)
            # "Não, não dá, mano.": a virgula marca repeticao de enfase, que fica (o "Não," sumia da legenda)
            emphatic = prev.text.rstrip().endswith((",", "!", "?", "."))
            hesitant = prev.text.rstrip().endswith(HESITATION) or (w.t0 - prev.t1 < 0.25 and not emphatic)
            if same and hesitant and w.t0 - prev.t1 < 1.0:
                out[-1] = Word(prev.t0, max(prev.t1, w.t1), w.text)
                continue
        out.append(w)
    return out


def build_pages(words: list[Word], max_words: int = 3, max_chars: int = 18, gap_break: float = 0.45,
                *, adjust: bool = True) -> list[Page]:
    """Agrupa palavras em paginas curtas, quebrando em pausas e em pontuacao forte. `adjust`: ajusta o fim de cada
    pagina (tempo minimo e encosto na seguinte)."""
    pages: list[Page] = []
    cur = Page()
    for w in words:
        if not w.text.strip():
            continue
        if cur.words:
            prev = cur.words[-1]
            chars = sum(len(x.text) for x in cur.words) + len(cur.words) + len(w.text)
            ended = prev.text.rstrip().endswith((".", "!", "?", "…"))
            if len(cur.words) >= max_words or chars > max_chars or (w.t0 - prev.t1) > gap_break or ended:
                pages.append(cur)
                cur = Page()
        cur.words.append(w)
    if cur.words:
        pages.append(cur)
    if not adjust:
        return pages
    # nenhuma pagina some rapido demais nem invade a proxima
    for i, p in enumerate(pages):
        nxt = pages[i + 1].t0 if i + 1 < len(pages) else None
        end = max(p.t1, p.t0 + 0.35)
        if nxt is not None:
            end = min(end + 0.25, nxt) if nxt - p.t1 < 0.6 else end + 0.15
            end = min(end, nxt)
        p.words[-1] = Word(p.words[-1].t0, max(p.words[-1].t0 + 0.05, end), p.words[-1].text)
    return pages


def _text_len(words: list[Word]) -> int:
    return sum(len(w.text.strip()) for w in words) + max(0, len(words) - 1)


def _weak(page: Page) -> bool:
    """Frase que so piscaria: uma palavra solta ou menos de PHRASE_MIN_S de fala."""
    return len(page.words) == 1 or page.t1 - page.t0 < PHRASE_MIN_S


def _merge_weak(pages: list[Page], max_words: int) -> list[Page]:
    """Junta a frase fraca ("né", "porque...", "ele") a vizinha mais proxima no tempo, se couber em duas linhas e
    nao houver pausa longa entre elas. Prefere a anterior quando ela nao terminou a frase (sem ponto final)."""
    pages = [Page(list(p.words)) for p in pages if p.words]
    changed = True
    while changed:
        changed = False
        for i, page in enumerate(pages):
            if not _weak(page):
                continue
            options = []
            for j in (i - 1, i + 1):
                if not 0 <= j < len(pages):
                    continue
                other = pages[j]
                gap = page.t0 - other.t1 if j < i else other.t0 - page.t1
                merged = other.words + page.words if j < i else page.words + other.words
                if gap > PHRASE_MERGE_GAP or _text_len(merged) > PHRASE_MAX_CHARS or len(merged) > max_words + 2:
                    continue
                closed = (other if j < i else page).words[-1].text.rstrip().endswith((".", "!", "?"))
                options.append((closed, gap, j))
            if not options:
                continue
            _, _, j = min(options)
            a, b = min(i, j), max(i, j)
            pages[a:b + 1] = [Page(pages[a].words + pages[b].words)]
            changed = True
            break
    return pages


def phrase_timing(pages: list[Page]) -> list[tuple[float, float]]:
    """Inicio e fim de cada frase na tela: pelo menos PHRASE_MIN_S (sem invadir a seguinte) e, com pausa curta ate
    a proxima, fica ate ela entrar (a legenda nao pisca vazia entre duas frases)."""
    out: list[tuple[float, float]] = []
    for i, p in enumerate(pages):
        nxt = pages[i + 1].t0 if i + 1 < len(pages) else None
        end = max(p.t1, p.t0 + PHRASE_MIN_S)
        if nxt is not None:
            end = nxt if nxt - p.t1 < 0.5 else min(end + 0.15, nxt)
        out.append((p.t0, max(p.t0 + 0.05, end)))
    return out


def phrase_pages(words: list[Word], max_words: int = 5, max_chars: int = 30) -> list[Page]:
    """Paginas para a legenda em frases: quebra tambem na virgula e nao deixa artigo/preposicao pendurado no fim
    ("eu nao acredito nisso, o" vira "eu nao acredito nisso," + "o time inteiro caiu."). Palavra solta e frase
    curta demais ("né", "porque...") se juntam a vizinha; repeticao de hesitacao ("É... É") vira uma palavra so.
    Os tempos de tela saem de phrase_timing."""
    pages = build_pages(clean_words(words), max_words=max_words, max_chars=max_chars, gap_break=0.6, adjust=False)
    out: list[Page] = []
    for page in pages:
        cur = Page()
        for w in page.words:
            cur.words.append(w)
            if w.text.rstrip().endswith(",") and len(cur.words) >= 2 and w is not page.words[-1]:
                out.append(cur)
                cur = Page()
        if cur.words:
            out.append(cur)
    # palavra curta pendurada no fim passa para o comeco da pagina seguinte (se nao houver pausa entre elas)
    for i in range(len(out) - 1):
        cur, nxt = out[i], out[i + 1]
        last = cur.words[-1]
        if (len(cur.words) >= 2 and re.sub(r"[^\w]", "", last.text.lower()) in DANGLING
                and not last.text.rstrip().endswith((",", ".", "!", "?")) and nxt.t0 - last.t1 < 0.35):
            nxt.words.insert(0, cur.words.pop())
    return _merge_weak([p for p in out if p.words], max_words)


def wrap_text(text: str, max_chars: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for token in text.split():
        if cur and len(cur) + 1 + len(token) > max_chars:
            lines.append(cur)
            cur = token
        else:
            cur = f"{cur} {token}".strip()
    if cur:
        lines.append(cur)
    return lines


def two_lines(text: str, width: int = 20) -> list[str]:
    """No maximo 2 linhas sem perder palavra: linhas mais largas quando precisa (a escala do gancho faz caber)."""
    words = text.split()
    if len(text) <= width + 4 or len(words) < 2:
        return [text]  # "TENTOU SUMIR COM A FOTO" numa linha so (a escala faz caber), sem "FOTO" sozinha embaixo
    # 2 linhas equilibradas: o ponto de quebra que deixa a linha mais longa o mais curta possivel
    best = min(range(1, len(words)), key=lambda i: (max(len(" ".join(words[:i])), len(" ".join(words[i:]))),
                                                     -len(" ".join(words[:i]))))
    return [" ".join(words[:best]), " ".join(words[best:])]


def clamp_position(position: float) -> float:
    return max(SAFE_TOP + 0.04, min(SAFE_BOTTOM - 0.03, position))


def build_ass(
    words: list[Word],
    cap: dict,
    *,
    duration: float,
    hook: dict | None = None,
    texts: list[dict] | None = None,
    cta: dict | None = None,
    nametag: dict | None = None,
    watermark=None,
) -> str:
    """Monta o arquivo ASS completo. Todos os tempos ja estao na linha do tempo do corte final.

    `nametag`: {"text", "an", "x", "y"} - canal do streamer na tela do comeco ao fim (pedido das campanhas de
    cortes e convencao dos canais de cortes)."""
    cap = {**DEFAULT_CAPTIONS, **(cap or {})}
    words = sentence_case(fix_eu(join_hyphen_words(list(words or []))))
    font = cap["font"] if cap["font"] in FONT_FILES else "Anton"
    size = int(cap["size"])
    style_name = cap["style"]
    box = style_name == "clean"
    primary = ass_color(cap["primary"])
    outline = ass_color(cap["outline"])
    y = int(clamp_position(float(cap["position"])) * PLAY_H)
    width_factor = FONT_WIDTH.get(font, 0.55)

    header = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {PLAY_W}", f"PlayResY: {PLAY_H}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "YCbCr Matrix: TV.709", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
    ]
    cap_outline = max(4, size // 14)
    cap_shadow = int(cap.get("shadow") or 3)  # perfil com texto grande (GTA VI) pede sombra mais marcada
    if box:
        header.append(f"Style: Cap,{font},{size},{primary},{primary},&H8C000000,&H8C000000,0,0,0,0,100,100,0,0,3,"
                      f"14,0,5,60,60,60,1")
    else:
        header.append(f"Style: Cap,{font},{size},{primary},{primary},{outline},&H96000000,0,0,0,0,100,100,1,0,1,"
                      f"{cap_outline},{cap_shadow},5,60,60,60,1")
    hook_font = (hook or {}).get("font") or font
    if hook_font not in FONT_FILES:
        hook_font = font
    # gancho com maiusculas de ~50-56 px, o mesmo peso visual em qualquer fonte (cortes observados: ~88% da largura)
    hook_size = size_for_cap_height(hook_font, 46)
    outline_size = size_for_cap_height(hook_font, 56)
    # perfil de jogo com gancho grande (GTA VI: maiusculas de ~85 px e complemento de ~58 px)
    hook_cap_px = float((hook or {}).get("cap_px") or 0)
    sub_scale = HOOK_SUB_SCALE
    if hook_cap_px > 0:
        outline_size = size_for_cap_height(hook_font, hook_cap_px)
        if (hook or {}).get("sub_cap_px"):
            sub_scale = min(1.0, float(hook["sub_cap_px"]) / hook_cap_px)
    hook_bord = max(7, outline_size // 14)  # contorno grosso que cresce com a letra
    header.append(f"Style: Hook,{hook_font},{hook_size},&H00FFFFFF,&H00FFFFFF,&H00101010,&H00101010,0,0,0,0,100,100,0,0,"
                  f"3,16,0,5,70,70,60,1")
    header.append(f"Style: HookOutline,{hook_font},{outline_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,"
                  f"100,100,1,0,1,7,3,5,60,60,60,1")
    header.append(f"Style: HookCard,{hook_font},{hook_size},&H00101010,&H00101010,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,"
                  f"0,0,3,18,0,5,70,70,60,1")
    header.append(f"Style: Note,{font},60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,0,0,0,0,100,100,0,0,1,"
                  f"5,2,5,70,70,60,1")
    # canal do streamer: texto pequeno e legivel num "chip" escuro semitransparente
    header.append("Style: Tag,Poppins ExtraBold,40,&H00FFFFFF,&H00FFFFFF,&H50000000,&H50000000,0,0,0,0,100,100,0,0,3,"
                  "10,0,7,40,40,40,1")
    if watermark is not None and watermark.active:
        from .watermark import style_line

        header.append(style_line(PLAY_W, PLAY_H))
    header += ["", "[Events]",
               "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    events: list[str] = []

    def add(layer: int, t0: float, t1: float, style: str, text: str) -> None:
        if t1 <= t0:
            return
        events.append(f"Dialogue: {layer},{ass_time(t0)},{ass_time(min(t1, duration))},{style},,0,0,0,,{text}")

    if cap.get("enabled", True) and style_name != "none" and words:
        uppercase = bool(cap.get("uppercase", True)) and not box
        max_words = 1 if style_name == "single_word" else int(cap.get("max_words", 3))
        # estilo "limpo": frases curtas (ate ~22 caracteres) para a fonte nao encolher no celular
        max_chars = 22 if box else (14 if style_name == "single_word" else 18)
        if box:
            max_words = min(max(max_words, 4), 4)
        hi = ass_color(cap["highlight"])
        if style_name == "frase":
            # cortes de live: frase curta inteira na tela (ate 2 linhas), sem destacar a palavra falada
            phrase_words = int(cap.get("max_words") or 5)
            pages = phrase_pages(words, max_words=phrase_words, max_chars=30)
            for page, (t0, t1) in zip(pages, phrase_timing(pages)):
                text = " ".join(s for s in (_phrase_word(w.text, uppercase, k == len(page.words) - 1)
                                            for k, w in enumerate(page.words)) if s)
                if not text:
                    continue
                lines = wrap_text(text, 18)
                if len(lines) > 2:  # frase juntada: duas linhas mais largas (a escala abaixo faz caber), sem cortar
                    lines = wrap_text(text, max(18, (len(text) + 1) // 2 + 3))
                longest = max(len(line) for line in lines)
                fit = min(1.0, SAFE_WIDTH / max(1.0, longest * size * width_factor))
                scale = int(100 * fit)
                add(1, t0, t1, "Cap", f"{{\\an5\\pos({PLAY_W // 2},{y})\\fscx{scale}\\fscy{scale}\\fad(60,40)}}"
                    + "\\N".join(lines))
            words = []  # ja desenhadas
        for page in build_pages(words, max_words=max_words, max_chars=max_chars):
            shown = [_display(w.text, uppercase, strip_punct=not box) for w in page.words]
            shown = [s for s in shown if s]
            if not shown:
                continue
            est = sum(len(s) for s in shown) + len(shown) - 1
            fit = min(1.0, SAFE_WIDTH / max(1.0, est * size * width_factor))
            scale = int(100 * fit)
            pos = f"\\an5\\pos({PLAY_W // 2},{y})"
            if style_name in ("clean",):
                add(1, page.t0, page.t1, "Cap", f"{{{pos}\\fscx{scale}\\fscy{scale}\\fad(80,80)}}" + " ".join(shown))
                continue
            for i, w in enumerate(page.words):
                t0 = w.t0
                t1 = page.words[i + 1].t0 if i + 1 < len(page.words) else page.t1
                parts = []
                for j, s in enumerate(shown):
                    active = j == i if style_name != "karaoke" else j <= i
                    parts.append(f"{{\\c{hi}}}{s}{{\\c{primary}}}" if active else s)
                pop = ""
                if i == 0:
                    start_scale = int(scale * (0.72 if style_name == "single_word" else 0.82))
                    pop = f"\\fscx{start_scale}\\fscy{start_scale}\\t(0,90,\\fscx{scale}\\fscy{scale})"
                else:
                    pop = f"\\fscx{scale}\\fscy{scale}"
                add(1, t0, t1, "Cap", f"{{{pos}{pop}}}" + " ".join(parts))

    if hook and hook.get("text"):
        lines = wrap_text(_display(hook["text"], bool(hook.get("uppercase", True)), False), 20)[:3]
        hy = int(max(SAFE_TOP + 0.03, float(hook.get("position", 0.15))) * PLAY_H)
        text = "\\N".join(lines)
        hook_style = hook.get("style") if hook.get("style") in HOOK_STYLES else "box"
        # visivel ja no primeiro quadro (sem fade de entrada): quem rola o feed decide em 1 a 2 s
        hook_color = str(hook.get("color") or "#FFFFFF")
        color_tag = "" if hook_color.upper() in ("#FFFFFF", "#FFF") else f"\\c{ass_color(hook_color)}"
        main, sub = split_hook(hook["text"]) if hook.get("sub_line") else ("", "")
        line_w = 14 if hook_cap_px > 0 else 20  # letra grande: quebra antes em vez de encolher a frase
        if hook.get("sub_line") and not sub:
            lines = two_lines(_display(main, bool(hook.get("uppercase", True)), False), line_w)
            text = "\\N".join(lines)
        # `align: top`: `position` e o topo do bloco (topo da area do jogo, abaixo do rosto), nao o centro
        top_aligned = hook.get("align") == "top"
        big = f"\\bord{hook_bord}\\shad4" if hook_cap_px > 0 else ""
        if hook_style == "outline" and sub:
            # frase (ate 2 linhas) na cor do gancho + complemento menor e branco, o bloco centrado na emenda
            wf = FONT_WIDTH.get(hook_font, 0.45)
            mlines = two_lines(_display(main, bool(hook.get("uppercase", True)), False), line_w)
            sline = _display(sub, bool(hook.get("uppercase", True)), False)
            mfit = min(1.0, SAFE_WIDTH / max(1.0, max(len(x) for x in mlines) * outline_size * wf))
            sfit = min(sub_scale, SAFE_WIDTH / max(1.0, len(sline) * outline_size * wf))
            line_h = outline_size * 0.98  # altura de linha do libass ~ tamanho da fonte
            if hook_cap_px > 0:
                # letra grande: linhas juntas (o libass deixa ~0,45 da fonte entre as maiusculas de duas linhas)
                line_h = hook_cap_px * 1.3
            main_h, sub_h, gap = len(mlines) * line_h * mfit, outline_size * 0.98 * sfit, 6
            top = hy if top_aligned else int(round(hy - (main_h + gap + sub_h) / 2))
            t0, t1 = float(hook.get("start", 0.0)), float(hook.get("end", 2.6))
            ms, ss = int(100 * mfit), int(100 * sfit)
            sub_big = f"\\bord{max(5, int(round(hook_bord * sfit)))}\\shad3" if hook_cap_px > 0 else "\\bord5"
            if hook_cap_px > 0:
                for k, mline in enumerate(mlines):
                    add(3, t0, t1, "HookOutline", f"{{\\an8\\pos({PLAY_W // 2},{int(round(top + k * line_h * mfit))})"
                        f"\\fscx{ms}\\fscy{ms}{color_tag}{big}\\fad(0,160)}}{mline}")
            else:
                add(3, t0, t1, "HookOutline", f"{{\\an8\\pos({PLAY_W // 2},{top})\\fscx{ms}\\fscy{ms}{color_tag}{big}"
                    f"\\fad(0,160)}}" + "\\N".join(mlines))
            add(3, t0, t1, "HookOutline", f"{{\\an8\\pos({PLAY_W // 2},{int(round(top + main_h + gap))})"
                f"\\fscx{ss}\\fscy{ss}{sub_big}\\fad(0,160)}}{sline}")
        elif hook_style == "outline":
            longest = max((len(line) for line in lines), default=1)
            fit = min(1.0, SAFE_WIDTH / max(1.0, longest * outline_size * FONT_WIDTH.get(hook_font, 0.45)))
            scale = int(100 * fit)
            add(3, float(hook.get("start", 0.0)), float(hook.get("end", 2.6)), "HookOutline",
                f"{{\\an{8 if top_aligned else 5}\\pos({PLAY_W // 2},{hy})\\fscx{scale}\\fscy{scale}{color_tag}{big}"
                f"\\fad(0,160)}}{text}")
        elif hook_style == "card":
            add(3, float(hook.get("start", 0.0)), float(hook.get("end", 2.6)), "HookCard",
                f"{{\\an5\\pos({PLAY_W // 2},{hy})\\fad(0,160)}}{text}")
        else:
            bg = ass_color(hook.get("background", "#111111"))
            fg = ass_color(hook.get("color", "#FFFFFF"))
            add(3, float(hook.get("start", 0.0)), float(hook.get("end", 2.6)), "Hook",
                f"{{\\an5\\pos({PLAY_W // 2},{hy})\\c{fg}\\3c{bg}\\4c{bg}\\fad(100,180)}}{text}")

    for item in texts or []:
        if not item.get("text"):
            continue
        ty = int(clamp_position(float(item.get("position", 0.24))) * PLAY_H)
        lines = wrap_text(_display(item["text"], False, False), 26)[:2]
        add(2, float(item.get("start", 0)), float(item.get("end", 0)), "Note",
            f"{{\\an5\\pos({PLAY_W // 2},{ty})\\fad(120,160)}}" + "\\N".join(lines))

    if nametag and str(nametag.get("text") or "").strip():
        tag = _escape(str(nametag["text"]).strip())[:40]
        an = int(nametag.get("an", 7))
        add(4, 0.0, duration, "Tag", f"{{\\an{an}\\pos({int(nametag.get('x', 48))},{int(nametag.get('y', 232))})}}{tag}")

    if cta and cta.get("text"):
        dur = float(cta.get("duration", 2.5))
        lines = wrap_text(_display(cta["text"], True, False), 20)[:2]
        bg = ass_color(cta.get("background", "#E11D48"))
        add(3, max(0.0, duration - dur), duration, "Hook",
            f"{{\\an5\\pos({PLAY_W // 2},{int(0.15 * PLAY_H)})\\3c{bg}\\4c{bg}\\fad(150,0)}}" + "\\N".join(lines))

    if watermark is not None and watermark.active:
        from .watermark import events as watermark_events

        events += watermark_events(watermark, duration, PLAY_W, PLAY_H)

    return "\n".join(header + events) + "\n"


def build_srt(words: list[Word], max_chars: int = 38) -> str:
    """SRT simples (frases curtas) para acessibilidade e para envio opcional como legenda oculta."""
    cues: list[tuple[float, float, str]] = []
    cur: list[Word] = []
    for w in sentence_case(clean_words(fix_eu(join_hyphen_words(list(words))))):
        cur.append(w)
        text = " ".join(x.text.strip() for x in cur)
        if len(text) >= max_chars or w.text.rstrip().endswith((".", "!", "?")):
            cues.append((cur[0].t0, cur[-1].t1, text))
            cur = []
    if cur:
        cues.append((cur[0].t0, cur[-1].t1, " ".join(x.text.strip() for x in cur)))
    out = []
    for i, (t0, t1, text) in enumerate(cues, 1):
        end = max(t1, t0 + 0.4)
        if i < len(cues):
            end = min(end, cues[i][0])  # sem sobreposicao: o cue termina quando o seguinte comeca
        out.append(f"{i}\n{srt_time(t0)} --> {srt_time(max(end, t0 + 0.05))}\n{text}\n")
    return "\n".join(out)
