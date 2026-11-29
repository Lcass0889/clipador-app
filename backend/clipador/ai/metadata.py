"""Titulos, descricoes e hashtags por plataforma, baseados no conteudo real do corte.

Os limites aplicados aqui sao revalidados na hora de publicar. Nada e inventado: sem IA,
o texto sai do proprio trecho transcrito.

Estilos de titulo:
- "cortes": o padrao dos canais de cortes de live do Brasil. Titulo do YouTube em CAIXA ALTA com o nome do
  streamer nas primeiras palavras, ate 2 emojis so no fim e " | CORTES DO {NOME}" apenas em canal oficial;
  legendas do Instagram/TikTok na voz de quem assiste.
- "normal": frase comum (o comportamento anterior).
Formatos: "vertical" (Short/Reels/TikTok) e "horizontal" (corte longo 16:9: video comum no YouTube, descricao
que abre com os creditos e texto de 3 a 6 palavras para a miniatura).
Em qualquer estilo: nada de citar xingamento contra alguem, palavrao no titulo ou dizer que o canal e oficial
quando nao e.
"""

from __future__ import annotations

import re
import unicodedata

from ..media.profanity import is_profane, mask
from ..publish.base import HASHTAG_MAX
from . import games as games_mod
from . import llm

LIMITS = {
    "youtube": {"title": 100, "description": 5000, "hashtags": HASHTAG_MAX["youtube"]},
    "instagram": {"caption": 2200, "hashtags": HASHTAG_MAX["instagram"]},
    "tiktok": {"caption": 2200, "hashtags": HASHTAG_MAX["tiktok"]},
}
OTHER_NETWORKS = {
    "youtube": ("tiktok", "reels", "instagram", "kwai"),
    "instagram": ("tiktok", "youtube", "shorts", "kwai"),
    "tiktok": ("reels", "instagram", "youtube", "shorts", "kwai"),
}
# genericas que as plataformas tratam como ruido: ocupam vaga do teto de 3-5 sem dizer do que o video trata
GENERIC_TAGS = {"fyp", "foryou", "foryoupage", "fy", "viral", "viralvideo", "explore", "explorepage", "trending",
                "shorts", "short", "shortsvideo", "reels", "reel", "tiktok"}

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["youtube", "instagram", "tiktok", "cover_text", "display_name", "is_person"],
    "properties": {
        "youtube": {"type": "object", "additionalProperties": False,
                    "required": ["title", "description", "hashtags"],
                    "properties": {"title": {"type": "string"}, "description": {"type": "string"},
                                   "hashtags": {"type": "array", "items": {"type": "string"}}}},
        "instagram": {"type": "object", "additionalProperties": False, "required": ["caption", "hashtags"],
                      "properties": {"caption": {"type": "string"},
                                     "hashtags": {"type": "array", "items": {"type": "string"}}}},
        "tiktok": {"type": "object", "additionalProperties": False, "required": ["caption", "hashtags"],
                   "properties": {"caption": {"type": "string"},
                                  "hashtags": {"type": "array", "items": {"type": "string"}}}},
        "cover_text": {"type": "string"},
        # nome do canal/streamer como se escreve ("CNN Brasil" para o usuario "CNNbrasil") e se e uma pessoa (o
        # nome abre o titulo) ou uma emissora/empresa/programa (o titulo abre com quem fala ou com o tema)
        "display_name": {"type": "string"},
        "is_person": {"type": "boolean"},
    },
}


def slug_tag(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^A-Za-z0-9_]", "", text.replace(" ", ""))[:40]


def clean_hashtags(tags: list[str], platform: str, limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    banned = OTHER_NETWORKS.get(platform, ())
    limit = min(limit, HASHTAG_MAX.get(platform, limit))
    for raw in tags or []:
        tag = slug_tag(str(raw).lstrip("#"))
        if not tag or tag.lower() in seen or tag.lower() in GENERIC_TAGS or any(b in tag.lower() for b in banned):
            continue
        seen.add(tag.lower())
        out.append(tag)
        if len(out) >= limit:
            break
    return out


def _trim(text: str, limit: int) -> str:
    text = re.sub(r"\s+\n", "\n", str(text or "")).strip()
    if len(text) <= limit:
        return text
    return text[:limit - 1].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def sanitize(meta: dict) -> dict:
    """Aplica limites das plataformas e remove mencoes a outras redes."""
    yt, ig, tk = (meta.get(k) if isinstance(meta.get(k), dict) else {} for k in ("youtube", "instagram", "tiktok"))
    title = re.sub(r"[<>]", "", _trim(yt.get("title", ""), LIMITS["youtube"]["title"]))
    return {
        "youtube": {"title": title,
                    "description": re.sub(r"[<>]", "", _trim(yt.get("description", ""), 4500)),
                    "hashtags": clean_hashtags(yt.get("hashtags", []), "youtube", LIMITS["youtube"]["hashtags"])},
        "instagram": {"caption": _trim(ig.get("caption", ""), 2000),
                      "hashtags": clean_hashtags(ig.get("hashtags", []), "instagram", LIMITS["instagram"]["hashtags"])},
        "tiktok": {"caption": _trim(tk.get("caption", ""), 2000),
                   "hashtags": clean_hashtags(tk.get("hashtags", []), "tiktok", LIMITS["tiktok"]["hashtags"])},
        "cover_text": _trim(meta.get("cover_text", ""), 40),
        "source": meta.get("source", ""),
        "title_patterns": meta.get("title_patterns", []),
    }


STREAMER_URLS = {
    "twitch": "https://twitch.tv/{h}", "kick": "https://kick.com/{h}", "youtube": "https://youtube.com/@{h}",
    "tiktok": "https://tiktok.com/@{h}", "instagram": "https://instagram.com/{h}",
}


def streamer_url(streamer: dict | None) -> str:
    s = streamer or {}
    handle = re.sub(r"[^A-Za-z0-9_.-]", "", str(s.get("handle") or "").lstrip("@"))
    tpl = STREAMER_URLS.get(str(s.get("platform") or ""))
    return tpl.format(h=handle) if handle and tpl else ""


def credit_line(streamer: dict | None, rights: str = "own") -> str:
    """Linha de creditos que vai em toda descricao/legenda.

    E atribuicao, nao autorizacao: credito nao torna legal o uso sem permissao (Lei 9.610/98) nem livra do
    "conteudo reutilizado" do YouTube. Canal de fas nunca se apresenta como oficial.
    """
    s = streamer or {}
    name = str(s.get("name") or "").strip()
    url = streamer_url(s)
    if not name and not url:
        return ""
    who = " — ".join(x for x in (name, url) if x)
    if rights == "own":
        return f"🎥 Live completa: {who}" if url else ""
    line = f"Créditos: {who}"
    if not s.get("official"):
        line += " · canal de cortes não oficial"
    return line


def with_credit(meta: dict, line: str, first: tuple[str, ...] = ()) -> dict:
    """Acrescenta os creditos ao texto de cada plataforma, sem estourar os limites.

    No fim, por padrao; nas plataformas de `first`, na primeira linha (corte longo: a descricao do YouTube abre
    com o credito e o link da live completa, como nos canais de cortes oficiais).
    """
    if not line:
        return meta
    out = dict(meta)
    for plat, key, limit in (("youtube", "description", 4500), ("instagram", "caption", 2000),
                             ("tiktok", "caption", 2000)):
        block = dict(out.get(plat) or {})
        text = str(block.get(key) or "").strip()
        if line in text:
            continue
        room = limit - len(line) - 2
        if not text:
            block[key] = line
        elif plat in first:
            block[key] = (line + "\n\n" + _trim(text, room)).strip()
        else:
            block[key] = (_trim(text, room) + "\n\n" + line).strip()
        out[plat] = block
    return out


# ----------------------------------------------------------------------------- estilo dos cortes de live
TITLE_STYLES = ("cortes", "normal")
FORMATS = ("vertical", "horizontal")
TITLE_MAX = LIMITS["youtube"]["title"]
# o nome do streamer precisa aparecer ate aqui: e o que cabe no feed antes de o titulo ser cortado
NAME_WITHIN = 40
# assunto do titulo heuristico: com nome, emoji e sufixo, o titulo fica perto dos 80 caracteres
HEURISTIC_TOPIC = 60

_EMOJI_CHARS = "\U0001F000-\U0001FAFF☀-➿⬀-⯿⌀-⏿"
_EMOJI_MODS = "️\U0001F3FB-\U0001F3FF"
EMOJI_RE = re.compile(f"[{_EMOJI_CHARS}][{_EMOJI_MODS}]*(?:‍[{_EMOJI_CHARS}][{_EMOJI_MODS}]*)*")
TITLE_HASHTAG_RE = re.compile(r"(?<![\w&])#\w+")
CORTES_SUFFIX_RE = re.compile(r"\s*[|\-–—]+\s*cortes\s+d[oae]s?\s+[^|]*$", re.I)
OFFICIAL_TAG_RE = re.compile(r"\s*[\[(]\s*oficial\s*[\])]", re.I)
OFFICIAL_WORD_RE = re.compile(r"(?<!não )(?<!nao )(?<!não-)(?<!nao-)\boficia(?:l|is)\b", re.I)
REACT_RE = re.compile(r"\b(reage|reagindo|reagiu|reagir|react|reacts|reacting)\b", re.I)
# deteccao automatica do formato react: so o streamer assistindo algo ("REAGE AO VIDEO", "REAGINDO", "REACT").
# "o chat reagiu" ou "reagiu mal a derrota" sao reacoes a um lance, nao viram "NOME REAGE: ..."
REACT_HINT_RE = re.compile(r"(?<!chat )\b(reage|reagindo|react|reacts|reacting)\b(?!\s+(?:mal|bem|com)\b)", re.I)
# "GAULES VE O NEYMAR..." vira "GAULES REAGE: NEYMAR...": o verbo de assistir repetiria o REAGE
WATCH_RE = re.compile(r"^(?:v[eê]|vendo|viu|assiste|assistindo|assistiu)\s+(?:(?:ao|aos|à|às|a|o|os|as)\s+)?"
                      r"(?!que\b)", re.I)
# comeco de assunto que pede dois-pontos depois do nome no corte longo ("GAULES: QUANDO O TIME...")
NAME_COLON_STARTERS = {"quando", "como", "onde", "porque", "quem", "qual"}
QUOTE_RE = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|«[^»\n]*»")
WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*")
# ofensas que nunca vao para titulo ou legenda (alem dos palavroes de media/profanity.py)
INSULTS = ("otari", "idiota", "imbecil", "retardad", "babaca", "escrot", "vagabund", "corno", "lixohumano")
# palavras que nao podem terminar um titulo cortado ("... E", "... DO")
CONNECTORS = {"a", "o", "as", "os", "e", "ou", "de", "do", "da", "dos", "das", "em", "no", "na", "nos", "nas",
              "com", "que", "pra", "para", "por", "pelo", "pela", "um", "uma", "ao", "aos", "se", "mas", "the",
              "and", "of", "to", "in"}
# emoji fixo por tipo de momento no titulo sem IA (os canais usam emoji de risada/caveira/susto no fim)
KIND_EMOJI = (("engraçad", "😂"), ("fail", "💀"), ("susto", "😱"))


def _style(title_style: str) -> str:
    return "cortes" if title_style == "cortes" else "normal"


def _fmt(fmt: str) -> str:
    return "horizontal" if fmt == "horizontal" else "vertical"


def _plain(text: str) -> str:
    """Minusculas sem acento, com o mesmo numero de caracteres (para achar o nome dentro do titulo)."""
    text = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _offensive(word: str) -> bool:
    w = re.sub(r"[^a-z0-9]", "", _plain(word))
    return is_profane(word) or any(w.startswith(s) for s in INSULTS)


def _clean_offensive(text: str, *, drop: bool) -> str:
    """Tira as citacoes que contem ofensa (nunca citar xingamento contra alguem) e os palavroes: no titulo a
    palavra sai; na descricao e nas legendas vira p***a."""
    def quote(m: re.Match) -> str:
        return "" if any(_offensive(w) for w in WORD_RE.findall(m.group(0))) else m.group(0)

    def word(m: re.Match) -> str:
        w = m.group(0)
        return ("" if drop else mask(w)) if _offensive(w) else w

    return WORD_RE.sub(word, QUOTE_RE.sub(quote, str(text or "")))


def _no_official_claim(text: str, official: bool, *, title: bool) -> str:
    """'[OFICIAL]' so vale no nome do canal (nunca no titulo do video); canal de fas nunca se diz oficial."""
    if title or not official:
        text = OFFICIAL_TAG_RE.sub("", text)
    if not official:
        text = OFFICIAL_WORD_RE.sub("", text)
    return text


def _tidy_line(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text or ""))
    text = re.sub(r"\"\s*\"|“\s*”|«\s*»|\(\s*\)|\[\s*\]", "", text)
    text = re.sub(r"\s+([,.!?;:…])", r"\1", text)
    return re.sub(r"\s+", " ", text).strip(" -–—|:,;")


def _tidy_text(text: str) -> str:
    text = re.sub(r"\"\s*\"|“\s*”|«\s*»", "", str(text or ""))
    text = re.sub(r"[ \t]{2,}", " ", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def _drop_dangling(words: list[str]) -> list[str]:
    while len(words) > 1 and re.sub(r"\W", "", _plain(words[-1])) in CONNECTORS:
        words = words[:-1]
    return words


def _fit_words(text: str, limit: int) -> str:
    """Corta em fim de palavra (sem reticencias) e nao deixa conectivo solto no fim."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = text[:limit + 1]
    cut = head.rsplit(" ", 1)[0] if " " in head else ""
    if len(cut) < limit // 2:  # palavra gigante: corta nela mesma
        return text[:limit].rstrip(" -–—|:,;")
    return " ".join(_drop_dangling(cut.split())).rstrip(" -–—|:,;")


def _name_index(text: str, name: str) -> int:
    """Posicao do nome como palavra inteira (sem caixa nem acento) ou -1: o streamer 'Ed' nao esta em 'QUEDA'."""
    if not name.strip():
        return -1
    m = re.search(rf"(?<![^\W_]){re.escape(_plain(name.strip()))}(?![^\W_])", _plain(text))
    return m.start() if m else -1


def _without_name(text: str, name: str) -> str:
    """Tira o nome do comeco do assunto ('GAULES VE O VIDEO' -> 'VE O VIDEO') para nao repetir no prefixo."""
    if name and _name_index(text, name) == 0:
        rest = text[len(name):].lstrip(" :-–—,")
        return rest or text
    return text


def _react_topic(text: str, name: str) -> str:
    """Assunto do 'NOME REAGE: ...' sem o nome e sem o verbo de assistir do comeco."""
    rest = _without_name(text, name)
    m = WATCH_RE.match(rest)
    if m and len(rest[m.end():].split()) >= 2:
        return rest[m.end():]
    return rest


def _name_sep(topic: str, fmt: str) -> str:
    """Entre o nome e o assunto. Short: 'GAULES: ...'. Corte longo: '{STREAMER} {TOPICO}' ('GAULES ALASTROU O
    BT'), com dois-pontos so quando o assunto comeca por artigo, conectivo, pergunta ou aspas."""
    if fmt != "horizontal":
        return ": "
    first = topic.split()[0] if topic.split() else ""
    if not first[:1].isalnum():
        return ": "
    word = re.sub(r"\W", "", _plain(first))
    return ": " if word in CONNECTORS or word in NAME_COLON_STARTERS else " "


def _is_react(react: bool | None, *texts: str) -> bool:
    if react is not None:
        return bool(react)
    return any(REACT_HINT_RE.search(str(t or "")) for t in texts)


def _clean_title(raw: str, *, official: bool) -> str:
    """Seguranca comum aos dois estilos: sem ofensa citada, sem palavrao e sem se dizer oficial."""
    text = _no_official_claim(str(raw or ""), official, title=True)
    cleaned = _tidy_line(_clean_offensive(text, drop=True))
    if cleaned != _tidy_line(text):  # tirou palavra: nao deixa "... DE" pendurado no fim
        cleaned = " ".join(_drop_dangling(cleaned.split())).rstrip(" -–—|:,;")
    return cleaned


def _cortes_title(raw: str, *, who: str, official: bool, react: bool, fallback: str,
                  fmt: str = "vertical") -> str:
    """Titulo no padrao dos canais de cortes BR: CAIXA ALTA, nome do streamer nos primeiros 40 caracteres,
    ate 2 emojis so no fim e " | CORTES DO {NOME}" apenas em canal oficial. Idempotente.

    Corte longo: '{STREAMER} {TOPICO}' (react: '{STREAMER} REAGE: {TOPICO}'); Short: '{STREAMER}: {TOPICO}'."""
    emojis: list[str] = []

    def strip(text: str) -> str:
        text = TITLE_HASHTAG_RE.sub(" ", str(text or ""))
        text = CORTES_SUFFIX_RE.sub("", text)  # o sufixo e recolocado abaixo, so em canal oficial
        emojis.extend(EMOJI_RE.findall(text))
        text = EMOJI_RE.sub(" ", text).replace("️", "").replace("‍", "")
        return _clean_title(text, official=official)

    def empty(text: str) -> bool:  # sobrou so o nome (ex.: a citacao ofensiva saiu inteira)
        rest = _plain(text).replace(_plain(who.strip()), "") if who.strip() else _plain(text)
        return len(re.sub(r"\W", "", rest)) < 3

    text = strip(raw)
    if empty(text):
        text = strip(fallback)
    text = text.upper()  # mantem os acentos e o cedilha
    name = who.strip().upper()
    if name:
        if react and not REACT_RE.search(text):
            text = f"{name} REAGE: {_react_topic(text, name)}"
        else:
            at = _name_index(text, name)
            if at < 0 or at + len(name) > NAME_WITHIN:
                text = f"{name}{_name_sep(text, fmt)}{text}"
    keep = "".join(emojis[-2:])
    tail = f" {keep}" if keep else ""
    suffix = f" | CORTES DO {name}" if official and name else ""
    if len(text) + len(tail) + len(suffix) > TITLE_MAX:
        suffix = ""  # o sufixo sai antes de cortar palavras do assunto
    return _fit_words(text, TITLE_MAX - len(tail) - len(suffix)) + tail + suffix


def _cover_words(text: str, who: str, game: str = "", *, official: bool = False, lo: int = 3, hi: int = 6,
                 max_chars: int = 40) -> str:
    """Texto da miniatura do corte longo: 3 a 6 palavras em caixa alta, sem ofensa nem palavrao. Curto demais,
    ganha o nome do streamer na frente e, se ainda faltar, o jogo no fim ('GAULES CLUTCH NO VALORANT')."""
    text = EMOJI_RE.sub(" ", str(text or "")).replace("…", " ")
    text = _no_official_claim(CORTES_SUFFIX_RE.sub("", TITLE_HASHTAG_RE.sub(" ", text)), official, title=True)
    text = _clean_offensive(text, drop=True)
    words = [w.strip("\"“”«»()[]:;,.|-–—") for w in text.upper().split()]
    words = [w for w in words if w][:hi]
    while len(words) > 1 and (len(" ".join(words)) > max_chars
                              or re.sub(r"\W", "", _plain(words[-1])) in CONNECTORS):
        words.pop()
    name = who.strip().upper()
    if name and len(words) < lo and _name_index(" ".join(words), name) < 0:
        words = [name, *words]
    game_words = str(game or "").strip().upper().split()
    with_game = [*words, "NO", *game_words]
    if (game_words and len(words) < lo and _plain(" ".join(game_words)) not in _plain(" ".join(words))
            and len(with_game) <= hi and len(" ".join(with_game)) <= max_chars):
        words = with_game
    return " ".join(words)[:max_chars].strip()


def _package(out: dict, *, style: str, fmt: str, who: str, official: bool, react: bool, fallback_title: str,
             fallback_caption: str = "", game: str = "") -> dict:
    """Aplica o estilo do titulo, a seguranca dos textos e a capa do formato a metadados ja saneados."""
    yt = out["youtube"]
    if style == "cortes":
        yt["title"] = _cortes_title(yt["title"], who=who, official=official, react=react, fallback=fallback_title,
                                    fmt=fmt)
    else:
        yt["title"] = _clean_title(yt["title"], official=official) or _clean_title(fallback_title, official=official)
    yt["description"] = _tidy_text(_clean_offensive(_no_official_claim(yt["description"], official, title=False),
                                                    drop=False))
    for plat in ("instagram", "tiktok"):
        caption = _tidy_text(_clean_offensive(_no_official_claim(out[plat]["caption"], official, title=False),
                                              drop=False))
        rest = EMOJI_RE.sub("", _plain(caption).replace(_plain(who), "") if who else _plain(caption))
        if len(re.sub(r"\W", "", rest)) < 3:  # a citacao ofensiva era a legenda inteira
            caption = _clean_title(fallback_caption or fallback_title, official=official)
        out[plat]["caption"] = caption
    if fmt == "horizontal":
        out["cover_text"] = _cover_words(out.get("cover_text") or yt["title"], who, game, official=official)
    else:
        # sugestao de capa do Short: a mesma regra do titulo (sem ofensa citada, sem palavrao, sem "[OFICIAL]");
        # no estilo cortes, em CAIXA ALTA como o titulo
        out["cover_text"] = _clean_title(EMOJI_RE.sub(" ", str(out.get("cover_text") or "")), official=official)
        if style == "cortes":
            out["cover_text"] = out["cover_text"].upper()
    return out


def whole_sentences(text: str, limit: int) -> str:
    """Comeco do texto ate `limit` caracteres sem parar no meio de uma frase: frases inteiras; se a primeira ja passa
    do limite, ela e cortada na ultima palavra inteira, com reticencias."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    out = ""
    for sentence in re.split(r"(?<=[.!?…])\s+", text):
        cand = f"{out} {sentence}".strip()
        if len(cand) > limit:
            break
        out = cand
    return out or _trim(text, limit)


# ----------------------------------------------------------------------------- fidelidade dos textos
# Jargao interno dos sinais (o "motivo" tecnico da selecao) nunca vai para texto publico: a IA copiava "pico de
# audio e movimento", "momento visual, sem fala" e "visual peak at 1:33" para titulo e descricao (TS-04)
JARGON_RE = re.compile(
    r"(pico de [áa]udio|picos? de (?:[áa]udio|movimento|chat)|pulsos? de|[áa]udio e movimento|[áa]udio/movimento|"
    r"movimento intens|momento visual|sem fala|sem di[áa]logo|visual peak|\bpeak\b|silent moment|without (?:any )?"
    r"(?:dialogue|speech|talking)|no dialogue|\bmotion\b|\bmovement\b|bordas ajustadas|selecionado como|"
    r"\b\d{1,2}:\d{2}(?:\.\d)?\b)", re.I)
# sentencas do motivo que so fazem sentido no painel (origem do corte, ajuste de bordas, substituicao)
INTERNAL_REASON_RE = re.compile(r"(marcou este momento|sugerido pelo chat|selecionado como|bordas ajustadas|"
                                r"substitu[ií]|pega o lance inteiro|nenhum lance|pico mais pr[óo]ximo|t[íi]tulo "
                                r"reescrito|confira antes)", re.I)
# palavras que denunciam texto em ingles num canal pt-BR ("CELLBIT MAKES A STUNNING MOVE")
ENGLISH_WORDS = {"the", "of", "with", "this", "that", "is", "makes", "make", "and", "his", "her", "for", "you",
                 "at", "an", "stunning", "witness", "incredible", "insane", "moment", "move", "moves", "jump",
                 "reacts", "watch", "when", "what", "gets", "into", "from", "visual", "epic", "funny", "clip"}
# hashtags genericas em ingles que nada dizem num canal BR (#funny, #clips, #streamcutter)
EN_GENERIC_TAGS = {"funny", "clips", "clip", "streamcutter", "streamclips", "impressive", "coolmoves", "gaming",
                   "gamer", "epic", "insane", "moments", "highlights", "twitchclips", "stream", "streamer", "lol",
                   "wow", "reaction", "react", "cellbitgame", "cellbitgames"}
# o tipo do momento como hashtag nao diz do que o corte trata (a IA punha #reacao num fim de painel)
MOMENT_TAGS = {"reacao", "reacoes", "fail", "fails", "momentoengracado", "momentosengracados", "engracado",
               "momentoepico", "momento", "momentos", "jogada", "historia", "susto", "vitoria", "derrota", "dica"}
# grafias da mesma tag (a IA alternava "cortesdolive" e "cortesdelive" entre cortes do mesmo canal)
TAG_SPELLING = {"cortesdolive": "cortesdelive", "cortesdalive": "cortesdelive", "cortedelive": "cortesdelive",
                "cortesdelives": "cortesdelive", "cortesdaslives": "cortesdelive"}
TEXT_STOP = {"que", "isso", "esse", "essa", "este", "esta", "aqui", "agora", "para", "pra", "pelo", "pela", "como",
             "mais", "muito", "muita", "todo", "toda", "tudo", "nada", "ainda", "depois", "antes", "sobre", "entre",
             "mesmo", "voce", "voces", "eles", "elas", "dele", "dela", "momento", "corte", "live", "video", "olha",
             "reage", "reagiu", "reagindo", "quando", "porque", "numa", "num", "uma", "com", "sem", "nao", "sim",
             "chat", "streamer", "acontece", "acontecimento", "inesperado", "inesperada", "historia", "reacao",
             "engracado", "jogada", "impressionante", "durante", "enquanto", "seu", "sua", "seus", "suas", "the",
             "with", "this", "that"}


def _words(text: str) -> set[str]:
    """Radicais (5 letras, sem acento) das palavras com conteudo do texto."""
    return {w[:5] for w in re.findall(r"[a-z0-9]{4,}", _plain(text)) if w not in TEXT_STOP}


def public_reason(reason: str) -> str:
    """Motivo da selecao sem o que e interno: origem do corte, ajuste de bordas e jargao dos sinais."""
    parts = re.split(r"(?<=[.!?])\s+", str(reason or "").strip())
    keep = [p for p in parts if p and not INTERNAL_REASON_RE.search(p) and not JARGON_RE.search(p)]
    return " ".join(keep).strip()


def looks_english(text: str) -> bool:
    words = re.findall(r"[a-z]+", _plain(text))
    if len(words) < 2:
        return False
    hits = sum(1 for w in words if w in ENGLISH_WORDS)
    return hits >= 2 and hits / len(words) >= 0.25


def chat_note(chat: dict | None) -> str:
    """O assunto do chat para o pedido a IA (so palavras e frases que o publico repetiu)."""
    c = chat or {}
    words = [str(w) for w in (c.get("palavras") or [])][:6]
    phrases = [str(f) for f in (c.get("frases") or [])][:3]
    if not words and not phrases:
        return ""
    out = ("O que o chat da live repetiu neste momento (é o assunto do corte; use para entender o que aconteceu e "
           "para a grafia dos nomes, que a transcrição erra):\n")
    if phrases:
        out += "- frases: " + "; ".join(f"“{f}”" for f in phrases) + "\n"
    if words:
        out += "- palavras: " + ", ".join(words) + "\n"
    if float(c.get("risadas") or 0) >= 0.3:
        out += "- muita risada no chat\n"
    return out


# ----------------------------------------------------------------------------- regras por jogo: GTA VI
GTA6_REQUEST = (
    "Regras do GTA 6 (formatos dos cortes de live que mais viralizaram na 1ª semana do lançamento):\n"
    "- o título inteiro tem de 35 a 60 caracteres (sem contar o emoji; vale no lugar do tamanho pedido acima), "
    "como os cortes mais vistos, e “GTA 6” "
    "fecha a frase, perto do fim e nunca depois do caractere 60; corte palavras em vez de passar disso. Ele "
    "conta o fato específico do trecho com a virada, num destes formatos: NOME + VERBO FORTE + O QUE ACONTECEU + NO GTA 6 + emoji (“NOME ACHOU QUE ERA ÁGUA E PULOU DA "
    "TORRE NO GTA 6 💀”, “NOME PERDEU A MISSÃO NO ÚLTIMO SEGUNDO NO GTA 6 💀”); pergunta com superlativo (“NOME "
    "SOFRE O ACIDENTE MAIS ABSURDO DO GTA 6?! 💀”); desabafo ou opinião com reticências (“NOME 100% SINCERO SOBRE "
    "O CHAT... | GTA 6”, “NOME PAROU A GAMEPLAY PRA FALAR ISSO DO GTA 6”); aparição ou easter egg (“NOME ENCONTROU "
    "O PRÓPRIO SÓSIA NO GTA 6 🤯”);\n"
    "- termos que puxam clique, só quando forem verdade no trecho: PRIMEIRA VEZ, NO ÚLTIMO SEGUNDO, MAIS ABSURDO, "
    "100% SINCERO, PAROU A GAMEPLAY, NÃO ACREDITOU;\n"
    "- emoji no fim conforme o momento: 💀 fail ou absurdo, 😱 susto ou choque, 🤯 descoberta ou aparição, 😭 "
    "perrengue engraçado, 😂 zoeira;\n"
    "- nada de título vago que serviria para qualquer corte (“OLHA ISSO NO GTA 6”, “ESPERA O FINAL”, “MOMENTO "
    "ENGRAÇADO NO GTA 6”, “NOME JOGANDO GTA 6”): os cortes com esse tipo de título ficaram com quase nenhuma view;\n"
    "- nada de spoiler no título nem no cover_text: nenhum nome de missão, morte de personagem, final ou "
    "reviravolta da história;\n"
    "- nem tudo na live é o jogo: quando o momento é conversa, chat ou assunto de fora do jogo, não escreva “no "
    "GTA 6” como se tivesse acontecido no jogo; escreva “na live de GTA 6” (ex.: “NOME FALOU DO EFEITO STREISAND "
    "NA LIVE DE GTA 6”); quando o lance acontece no jogo (personagem, carro, NPC, missão), escreva “no GTA 6”, "
    "nunca “na live”;\n"
    "- a descrição conta só o que a fala e o motivo mostram: não diga que algo aparece no mapa ou no jogo sem "
    "isso estar na fala;\n"
    "- youtube.description: a 1ª frase conta o que aconteceu com a virada (“NOME só precisava levar o carro até a "
    "oficina, mas…”) e a última é uma pergunta sobre ESTE momento, não genérica (“Foi barbeiragem ou a física do "
    "GTA 6 exagerou?”, “Você teria descido pra conferir?”); a legenda do Instagram/TikTok termina com a mesma "
    "pergunta;\n"
    "- hashtags: gta6 e gtavi (o nome do streamer entra sozinho na frente).\n")
# Playbook GTA 6 (5B item 5 e secao 0, cortes da 1a semana): "GTA 6" nos primeiros 60 caracteres do titulo (os
# cortes mais vistos poem "... NO GTA 6 💀" perto do caractere 50), hashtags [nome, gta6, gtavi], descricao com a
# linha da Rockstar e uma pergunta sobre o momento, nada de spoiler no titulo e na capa.
GTA6 = "GTA VI"
GTA6_IN_TITLE = "GTA 6"
GTA6_WITHIN = 60
GTA6_TAGS = ("gta6", "gtavi")
GTA6_OWNER_LINE = "GTA VI é da Rockstar Games/Take-Two."
GTA6_QUESTION = "E você, o que achou desse momento da live de GTA 6? Comenta aí!"
# pergunta de reserva por tipo de momento (as descricoes dos cortes mais vistos perguntam sobre o lance, nao "o que
# achou"): chave = comeco do tipo de momento sem acento
GTA6_KIND_QUESTIONS = (
    (("fail", "derrota"), "Foi barbeiragem ou culpa do GTA 6? Comenta aí!"),
    (("susto",), "Você também teria se assustado? Comenta aí!"),
    (("jogada", "vitoria"), "Você conseguiria fazer igual no GTA 6? Comenta aí!"),
    (("engracad",), "Qual foi a melhor parte? Comenta aí!"),
    (("dica",), "Você já sabia disso no GTA 6? Comenta aí!"),
)


# tags de busca do YouTube (o campo "tags" do envio, que aceita frases com espaco), como os canais de cortes de GTA 6
# que mais renderam ("gta 6, gta vi, alanzoka gta 6, cortes gta 6, gta 6 gameplay, fail gta 6"); o tipo de momento
# acrescenta a busca dele
GTA6_SEARCH_TAGS = ("gta 6", "gta vi", "cortes gta 6", "gta 6 gameplay", "gta 6 brasil", "grand theft auto 6")
GTA6_KIND_TAGS = ((("fail", "derrota"), "fail gta 6"), (("engracad",), "momentos engraçados gta 6"),
                  (("susto",), "susto gta 6"), (("reac",), "reação gta 6"))
YT_TAGS_MAX_CHARS = 450  # o YouTube recusa acima de 500 caracteres somados


def gta6_search_tags(who: str = "", kind_label: str = "") -> list[str]:
    name = re.sub(r"\s+", " ", str(who or "")).strip().lower()
    kind = _plain(kind_label)
    extra = [t for keys, t in GTA6_KIND_TAGS if any(k in kind for k in keys)]
    tags = [*([name, f"{name} gta 6", f"cortes {name}"] if name else []), *GTA6_SEARCH_TAGS, *extra]
    out: list[str] = []
    for t in tags:
        if t and t not in out and len(", ".join([*out, t])) <= YT_TAGS_MAX_CHARS:
            out.append(t)
    return out


def gta6_question(kind_label: str = "") -> str:
    kind = _plain(kind_label)
    return next((q for keys, q in GTA6_KIND_QUESTIONS if any(k in kind for k in keys)), GTA6_QUESTION)
# outras grafias do jogo no titulo viram "GTA 6" (o que o publico procura)
GTA6_SPELLING_RE = re.compile(r"\b(?:gta[\s-]?vi|gta-6|gta6|grand theft auto (?:vi|6))\b", re.I)
GTA6_TITLE_RE = re.compile(r"\bgta 6\b", re.I)
# hashtags do jogo errado (a IA punha #gtav/#gta5 num corte do GTA 6)
GTA6_WRONG_TAGS = {"gtav", "gta5", "gtaonline", "gtarp", "grandtheftautov", "grandtheftauto5"}
# spoiler no titulo ou na capa: final, morte de personagem, reviravolta, revelacao da historia
SPOILER_RE = re.compile(
    r"(spoiler|plot twist|reviravolta|final (?:do jogo|da hist[oó]ria|do gta|secreto|verdadeiro)|"
    r"\bfinal de gta|zerou o (?:jogo|gta)|cr[eé]ditos finais|morte d[oae]s? (?:jason|lucia|l[uú]cia)|"
    r"\b(?:jason|lucia|l[uú]cia) morre|\bmata(?:m|ram)? (?:o|a) (?:jason|lucia|l[uú]cia)\b|trai[cç][aã]o|\btraiu\b|"
    r"traidor|revela[cç][aã]o|\brevela (?:o|a|quem)\b|[uú]ltima miss[aã]o|miss[aã]o final|\bending\b)", re.I)


def is_gta6(game: str) -> bool:
    return bool(game) and games_mod.canonical(str(game)) == GTA6


def _gta6_title(title: str, who: str, *, upper: bool, fallback: str) -> str:
    """'GTA 6' nos primeiros 60 caracteres. Sem ele ali, o titulo vira 'NOME: O QUE ACONTECEU | GTA 6' quando o
    "GTA 6" do fim cabe nos 60 primeiros, senao 'GTA 6 | NOME: ...'. Nunca 'NOME NO GTA 6: ...': o momento pode ser
    conversa ou chat, nao o jogo (o corte do efeito Streisand saiu "NO GTA 6"). Spoiler no titulo: fica so o titulo
    seguro de reserva. O " | CORTES DO NOME" do canal oficial nao conta: sai antes e volta no fim, depois do emoji
    (como em _cortes_title), e cai se nao couber. Idempotente."""
    text = GTA6_SPELLING_RE.sub(GTA6_IN_TITLE, str(title or ""))
    if SPOILER_RE.search(_plain(text)) or SPOILER_RE.search(text):
        text = fallback
    emojis = "".join(EMOJI_RE.findall(text)[-2:])
    body = _tidy_line(EMOJI_RE.sub(" ", text).replace("️", "").replace("‍", ""))
    cortes = CORTES_SUFFIX_RE.search(body)
    suffix = f" | {_tidy_line(cortes.group(0))}" if cortes and cortes.start() > 0 else ""
    if suffix:
        body = _tidy_line(body[:cortes.start()])
    m = GTA6_TITLE_RE.search(body)
    if m is None or m.end() > GTA6_WITHIN:
        if m is not None:  # "GTA 6" tarde demais: sai de onde esta e volta no fim (ou na frente)
            body = _tidy_line(re.sub(r"\s*(?:\b(?:no|do|em|de)\s+)?\bgta 6\b", " ", body, count=1, flags=re.I))
        body = body.strip(" |:-–—,")
        tag = f" | {GTA6_IN_TITLE}"
        if not body:
            body = GTA6_IN_TITLE
        elif len(body) + len(tag) <= GTA6_WITHIN:
            body = f"{body}{tag}"
        else:
            body = f"{GTA6_IN_TITLE} | {body}"
    if upper:
        body, suffix = body.upper(), suffix.upper()
    tail = f" {emojis}" if emojis else ""
    if len(body) + len(tail) + len(suffix) > TITLE_MAX:
        suffix = ""  # o sufixo sai antes de cortar palavras do assunto
    return _fit_words(body, TITLE_MAX - len(tail) - len(suffix)) + tail + suffix


def apply_gta6(out: dict, *, who: str, style: str, fmt: str = "vertical", kind_label: str = "") -> dict:
    """Regras do GTA VI nos metadados ja empacotados (antes dos creditos). Idempotente. Sem pergunta na descricao,
    entra a de reserva do tipo de momento (`kind_label`)."""
    upper = style == "cortes"
    yt = out["youtube"]
    safe = f"{who} jogando GTA 6" if who else "Jogando GTA 6"
    yt["title"] = _gta6_title(yt.get("title", ""), who, upper=upper, fallback=safe)
    yt["tags"] = gta6_search_tags(who, kind_label)
    cover = str(out.get("cover_text") or "")
    if SPOILER_RE.search(cover):
        cover = GTA6_IN_TITLE if fmt == "vertical" else (f"{who.upper()} | GTA 6" if who else "GTA 6")
    out["cover_text"] = GTA6_SPELLING_RE.sub(GTA6_IN_TITLE, cover)
    first = slug_tag(who).lower() if who else ""
    for plat in ("youtube", "instagram", "tiktok"):
        block = out[plat]
        rest = [t.lower() for t in block.get("hashtags", []) if t.lower() not in GTA6_WRONG_TAGS]
        block["hashtags"] = clean_hashtags([*(x for x in (first, *GTA6_TAGS) if x), *rest], plat,
                                           LIMITS[plat]["hashtags"])
        key = "description" if plat == "youtube" else "caption"
        text = str(block.get(key) or "")
        text = GTA6_SPELLING_RE.sub(GTA6_IN_TITLE, text) if plat != "youtube" else text
        if plat == "youtube":
            lines = [text.strip()] if text.strip() else []
            if "?" not in text:
                lines.append(gta6_question(kind_label))
            if GTA6_OWNER_LINE not in text:
                lines.append(GTA6_OWNER_LINE)
            text = "\n\n".join(lines)
        block[key] = text
    return out


def heuristic_metadata(*, title: str, transcript: str, game: str, kind_label: str, language: str,
                       channel: str = "", streamer: dict | None = None, title_style: str = "normal",
                       fmt: str = "vertical", hook_text: str = "", react: bool | None = None) -> dict:
    style, fmt = _style(title_style), _fmt(fmt)
    base_title = (title or transcript[:70] or kind_label).strip().rstrip(".")
    game_tag = slug_tag(game) if game else ""
    who = str((streamer or {}).get("name") or "").strip()
    official = bool((streamer or {}).get("official"))
    is_react = fmt == "horizontal" and bool(who) and _is_react(react, title, hook_text)
    generic = ["gaming", "games", "gameplay"] if not language.startswith("pt") else ["games", "gameplay", "jogos"]
    # do mais especifico para o generico: com teto de 3 a 5, as primeiras vagas ficam com streamer, jogo, canal e
    # momento (nos cortes de live, o nome do streamer e o que o publico procura)
    # "#Momento" e "#Historia" (primeira palavra do tipo) nao dizem nada; no estilo cortes entra "#cortesdo{nome}"
    kind_word = slug_tag(kind_label.split(" ")[0]) if _plain(kind_label.split(" ")[0]) not in (
        "momento", "historia") else ""
    cortes_tag = f"cortesdo{slug_tag(who).lower()}" if who and style == "cortes" else ""
    tags = [t for t in [slug_tag(who).lower(), cortes_tag, game_tag, slug_tag(channel), kind_word, *generic] if t]
    topic = _fit_words(base_title, HEURISTIC_TOPIC) if style == "cortes" else base_title
    yt_title = topic
    # no estilo cortes o nome (e o "REAGE:") entra em _cortes_title, com o separador do formato
    if style == "normal" and is_react:
        yt_title = f"{who} reage: {_react_topic(topic, who)}"
    elif style == "normal" and who and _name_index(yt_title, who) < 0:
        yt_title = f"{who}: {yt_title}"
    elif game and game.lower() not in yt_title.lower() and not (style == "cortes" and who):
        # no estilo cortes o nome do streamer ja identifica o corte: o jogo fica na hashtag
        yt_title = f"{yt_title} | {game}"
    caption = base_title
    if style == "cortes":
        emoji = next((e for key, e in KIND_EMOJI if key in kind_label.lower()), "")
        if emoji:
            yt_title, caption = f"{yt_title} {emoji}", f"{caption} {emoji}"
    desc = whole_sentences(transcript, 240)
    if not desc and title and _plain(title) != _plain(kind_label):
        # sem fala: a descricao conta o assunto (o titulo de trabalho vem do chat), sem inventar nada
        desc = f"{who}: {base_title}." if who else f"{base_title}."
    out = sanitize({
        "youtube": {"title": yt_title, "description": desc, "hashtags": tags},
        "instagram": {"caption": caption, "hashtags": tags},
        "tiktok": {"caption": caption, "hashtags": tags},
        "cover_text": (hook_text or base_title) if fmt == "horizontal" else _fit_words(base_title, 32),
        "source": "heurística (sem IA): texto tirado da própria transcrição",
    })
    named = f"{who}: {kind_label}" if who else kind_label
    out = _package(out, style=style, fmt=fmt, who=who, official=official, react=is_react,
                   fallback_title=named if style == "normal" else kind_label, fallback_caption=named, game=game)
    return apply_gta6(out, who=who, style=style, fmt=fmt, kind_label=kind_label) if is_gta6(game) else out


def _request_block(style: str, fmt: str, who: str, official: bool, react: bool) -> str:
    """O que pedir a IA conforme o estilo do titulo e o formato do corte."""
    if style == "normal" and fmt == "vertical":
        return (
            "Gere:\n- youtube.title (de preferência 20 a 40 caracteres, no máximo 60; jogo ou canal e o que acontece "
            "nas primeiras palavras; sem hashtags no título; no máximo uma palavra em caixa alta e um ponto de "
            "exclamação), youtube.description (1 a 2 frases) e 3 hashtags;\n"
            "- instagram.caption (a primeira frase, até 125 caracteres, diz o jogo e o que acontece; depois um convite "
            "leve a comentar) e até 5 hashtags;\n"
            "- tiktok.caption (curta, tom de conversa, com o nome do jogo) e até 5 hashtags;\n"
            "- cover_text (até 4 palavras para a capa, que complementem o título sem repeti-lo; só com o que a fala "
            "do corte traz, sem tema ou pergunta de fora dela).\n")
    start = "o nome do streamer e o assunto nas primeiras palavras (até 40 caracteres)" if who else \
        "o assunto nas primeiras palavras"
    if style == "cortes":
        case = ("EM CAIXA ALTA (mantenha os acentos), em terceira pessoa, dizendo o que aconteceu de específico NESTE "
                "trecho (fatos da transcrição: o que foi feito, dito ou sofrido); nada de frase pronta que serviria para "
                "qualquer corte; se combinar, até 2 emojis, só no fim; não escreva 'CORTES DO ...' nem 'OFICIAL' (o "
                "Clipador completa o fim do título)")
    else:
        case = "em frase comum (sem caixa alta), sem emojis"
    viewer = ("na voz de quem assiste, casual (como o comentário de um espectador), sem se passar pelo streamer"
              if style == "cortes" else "em tom de conversa")
    if fmt == "horizontal":
        shape = "'NOME REAGE: ASSUNTO' (cite o vídeo ou canal reagido se aparecer na transcrição)" if react else \
            "'NOME ASSUNTO'"
        return (
            "É um corte LONGO e horizontal (16:9) para o YouTube: vídeo comum, não é Short.\n"
            f"Gere:\n- youtube.title {case}; de 50 a 80 caracteres, no máximo 95; {start}, no formato {shape}; "
            "sem hashtags;\n"
            "- youtube.description: 2 a 3 frases sobre o que acontece no corte, sem links (os créditos e o link da "
            "live completa entram automaticamente no começo), e 3 hashtags;\n"
            f"- instagram.caption e tiktok.caption curtas, {viewer}; até 5 hashtags cada;\n"
            "- cover_text: 3 a 6 palavras em CAIXA ALTA para a miniatura, que complementem o título sem repeti-lo, "
            "só com o que a fala do corte traz.\n")
    return (
        f"Gere:\n- youtube.title {case}; de 30 a 70 caracteres, no máximo 80; {start}; sem hashtags; "
        "youtube.description (1 a 2 frases) e 3 hashtags;\n"
        f"- instagram.caption {viewer}; a primeira frase, até 125 caracteres, diz o que acontece; depois um "
        "convite leve a comentar; até 5 hashtags;\n"
        f"- tiktok.caption curta, {viewer}; até 5 hashtags;\n"
        "- cover_text (até 4 palavras para a capa, que complementem o gancho e o título sem repeti-los; só com o "
        "que a fala do corte traz, sem tema ou pergunta de fora dela).\n")


def generate_metadata(*, title: str, hook_text: str, reason: str, transcript: str, game: str, kind_label: str,
                      language: str, tone: str = "", niche: str = "", audience: str = "", channel: str = "",
                      title_patterns: list[str] | None = None, variant_hint: str = "",
                      streamer: dict | None = None, rights: str = "own", title_style: str = "normal",
                      fmt: str = "vertical", react: bool | None = None, chat: dict | None = None) -> dict:
    """Gera os textos com IA; se indisponivel, usa a heuristica. Os creditos do streamer entram nos dois casos.

    `chat`: o assunto do chat no trecho ({palavras, frases, risadas}), que diz do que o corte trata quando nao ha
    fala. Sem fala e sem chat, a IA nao e chamada: ela inventava o tema ("ARBORETO", "objeto estranho", TS-03).
    O texto da IA e conferido: jargao dos sinais, texto em ingles num canal pt-BR e (sem fala) titulo que nao bate
    com nada do chat voltam para o texto heuristico.

    `title_style`: "cortes" (CAIXA ALTA com o nome do streamer) ou "normal". O padrao aqui e "normal" para quem
    chama sem o parametro; o projeto usa a preferencia `title_style` (padrao "cortes").
    `fmt`: "vertical" ou "horizontal" (corte longo). `react`: None = descobre pelo titulo, gancho e motivo.
    """
    style, fmt = _style(title_style), _fmt(fmt)
    who = str((streamer or {}).get("name") or "").strip()
    official = bool((streamer or {}).get("official"))
    is_react = fmt == "horizontal" and bool(who) and _is_react(react, title, hook_text, reason)
    credit = credit_line(streamer, rights)
    lead = ("youtube",) if fmt == "horizontal" else ()
    base = heuristic_metadata(title=title, transcript=transcript, game=game, kind_label=kind_label,
                              language=language, channel=channel, streamer=streamer, title_style=style, fmt=fmt,
                              hook_text=hook_text, react=is_react)
    fallback = with_credit(base, credit, first=lead)
    if not llm.available():
        return fallback
    spoken = bool(str(transcript or "").strip())
    about = chat_note(chat)
    if not spoken and not about:
        return fallback  # nada fiel para a IA descrever: o texto sai do titulo de trabalho, sem inventar
    reason = public_reason(reason)
    patterns = "\n".join(f"- {p}" for p in (title_patterns or [])) or "- (sem referências analisadas)"
    kind_of_video = "vídeos curtos" if fmt == "vertical" and style == "normal" else "cortes de lives"
    system = (
        f"Você escreve títulos, descrições e legendas para um canal brasileiro de {kind_of_video}. A live pode ser "
        "de jogo, conversa, react, podcast, entrevista, notícia ou painel; escreva para quem não viu a live.\n\n"
        "Fidelidade: baseie-se só no que acontece no trecho (transcrição, chat e contexto); entre aspas, só "
        "palavras ditas exatamente assim no trecho. A transcrição é "
        "automática e erra nomes: quando o chat escreve um nome parecido com o da fala (fala “álbum”, chat “alan”), "
        "use a grafia do chat; se não tiver certeza de um nome, não o cite. Escreva nomes e termos na forma correta "
        "e consagrada (“Barbra Streisand”, “efeito Streisand”, “Linha Internacional de Data”). Não presuma gênero "
        "nem cargo de quem fala: use nome ou cargo só se forem ditos; sem isso, escreva sem marcar gênero (“quem "
        "fala”, “a fala”, “no painel”).\n\n"
        "Estilo dos canais de cortes do Brasil: o título conta o fato específico do trecho e cria curiosidade sem "
        "entregar a resposta, como “GAULES PERDE O ROUND NO ÚLTIMO SEGUNDO E NÃO ACREDITA”, “CASIMIRO DESCOBRE QUE "
        "O AMIGO MENTIU POR 10 ANOS” ou “‘A CONTA NÃO FECHA’: ECONOMISTA EXPLICA POR QUE O ARROZ SUBIU”. Nada de "
        "título genérico (“FALA SOBRE…”, “DISCURSO SOBRE…”) nem frase pronta que serviria para qualquer corte.\n\n"
        "Proibido: clickbait enganoso, fatos inventados, promessas de resultado, citar outras redes sociais, copiar "
        "títulos de outros criadores, citar xingamentos ou ofensas contra alguém (nem entre aspas), usar palavra "
        "ofensiva mesmo sem alvo (“idiota”, “otário”; descreva a reação com outras palavras, como “se revolta” ou "
        "“acha absurdo”), palavrões no título e dizer que o canal é oficial quando não é. Os padrões de referência "
        "são apenas inspiração de formato."
    )
    if who:
        channel_kind = ("Canal de cortes: oficial (autorizado pelo streamer)\n" if official else
                        "Canal de cortes: NÃO oficial (canal de fãs): nunca diga nem sugira que é oficial\n")
        who_line = (
            f"Streamer ou canal da live: {who} (é corte de live: o nome aparece no começo do título e é a primeira "
            "hashtag. Se for uma emissora, empresa ou programa e não uma pessoa, o nome do canal fica fora do título "
            "e da descrição, porque já vai nos créditos e na primeira hashtag: abra o título com quem fala, pelo "
            "nome ou cargo ditos, ou com a frase mais forte ou o tema, como “‘A CONTA NÃO FECHA’: O ALERTA SOBRE O "
            "PREÇO DO ARROZ”)\n")
        name_fields = (
            f"- display_name: “{who}” escrito como o público conhece (espaços e maiúsculas: “CNN Brasil” para "
            "“CNNbrasil”), sem trocar nenhuma letra; is_person: true se é uma pessoa (streamer, apresentador), false "
            "se é emissora, empresa ou programa.\n")
    else:
        channel_kind = who_line = ""
        name_fields = "- display_name vazio e is_person true.\n"
    user = (
        f"Idioma de saída: {'português do Brasil' if language.startswith('pt') else language}\n"
        f"Jogo: {game or 'nenhum (live de conversa, react, notícia, painel ou outro formato)'}\n"
        f"Tipo de momento: {kind_label}\n"
        + who_line + channel_kind
        + f"Canal: {channel or 'não informado'}\nNicho: {niche or 'cortes de live'}\nPúblico: {audience or 'geral'}\n"
        f"Tom de voz: {tone or 'natural e direto'}\n"
        f"Título de trabalho: {title}\n"
        f"Gancho na tela: {hook_text or '(nenhum)'}"
        + (" (o título e o cover_text complementam o gancho: não o repitam)\n" if hook_text else "\n")
        + f"Por que o trecho foi escolhido: {reason or '(o público reagiu forte neste momento)'}\n"
        f"Transcrição do corte:\n{transcript[:3000] or '(ninguém fala neste trecho)'}\n\n"
        + (about + "\n" if about else "")
        + ("Não há fala: escreva só o que o chat mostra; não invente objetos, lugares, jogadas nem acontecimentos. "
           "Nunca mencione métricas, horários do vídeo, picos, movimento, áudio ou a falta de fala.\n\n"
           if not spoken else "Nunca mencione métricas, horários do vídeo, picos, movimento ou áudio.\n\n")
        + f"Padrões de formato observados em referências (hipóteses, não regras):\n{patterns}\n\n"
        f"{variant_hint}\n"
        + _request_block(style, fmt, who, official, is_react)
        + (GTA6_REQUEST if is_gta6(game) else "")
        + name_fields
        + "Hashtags sem o símbolo #, sem espaços, da mais específica para a mais geral: pessoas e assuntos do "
        "trecho, jogo, canal ou criador. Nada de hashtags genéricas como fyp, viral ou shorts, nem do tipo de "
        "momento (reacao, fail, momentoengracado). Não coloque hashtags dentro da legenda."
        + (" Tudo em português do Brasil, inclusive as hashtags; nada de hashtag de jogo se o jogo não foi informado."
           if language.startswith("pt") else "")
    )
    try:
        data = llm.complete_json(system, user, SCHEMA, purpose="metadados", effort="low", max_tokens=4000)
    except llm.LLMError:
        return fallback
    resolved = llm.resolve()
    data["source"] = f"IA ({resolved.provider}:{resolved.model})"
    data["title_patterns"] = title_patterns or []
    shown = display_name(who, data.get("display_name"))
    person = data.get("is_person") is not False
    for plat in ("youtube", "instagram", "tiktok"):
        block = data.get(plat)
        if isinstance(block, dict) and isinstance(block.get("hashtags"), list):
            # antes do teto de 3 a 5: a tag do tipo de momento nao pode ocupar a vaga de uma tag do assunto; tudo
            # em minusculas, como os canais de cortes escrevem (a IA alternava "FracassoEscolar" e "educacao")
            low = (slug_tag(str(x).lstrip("#")).lower() for x in block["hashtags"])
            block["hashtags"] = [t for t in (TAG_SPELLING.get(x, x) for x in low) if t and t not in MOMENT_TAGS]
    out = sanitize(data)
    _vet(out, base, language=language, spoken=spoken, sources=" ".join(
        [title, hook_text, game, who, channel, " ".join(map(str, (chat or {}).get("palavras") or [])),
         " ".join(map(str, (chat or {}).get("frases") or []))]), game=game, who=who, channel=channel)
    out["youtube"]["description"] = without_offensive_sentences(out["youtube"]["description"])
    if spoken:
        for plat, key in (("youtube", "title"), ("youtube", "description"), ("instagram", "caption"),
                          ("tiktok", "caption")):
            out[plat][key] = faithful_quotes(out[plat][key], transcript)
        out["cover_text"] = faithful_quotes(out["cover_text"], transcript)
    # nunca devolve campos vazios: completa com a heuristica (antes dos creditos, que entram uma vez no fim)
    for plat, key in (("youtube", "title"), ("instagram", "caption"), ("tiktok", "caption")):
        if plat != "youtube":
            out[plat][key] = without_offensive_sentences(out[plat][key])
        if not out[plat][key]:
            out[plat][key] = base[plat][key]
        if not out[plat]["hashtags"]:
            out[plat]["hashtags"] = base[plat]["hashtags"]
        if who:
            # corte de live: o nome do streamer e a primeira hashtag (e o que o publico procura), em minusculas
            first = slug_tag(shown).lower()
            rest = [t for t in out[plat]["hashtags"] if t.lower() != first]
            out[plat]["hashtags"] = clean_hashtags([first, *rest], plat, 30)
    if not out["cover_text"]:
        out["cover_text"] = base["cover_text"]
    # emissora/empresa/programa: o titulo abre com quem fala ou com o tema (o nome do canal fica nos creditos e
    # na primeira hashtag)
    out = _package(out, style=style, fmt=fmt, who=shown if person else "", official=official,
                   react=is_react and person, fallback_title=base["youtube"]["title"],
                   fallback_caption=f"{shown}: {kind_label}" if shown else kind_label, game=game)
    if is_gta6(game):
        out = apply_gta6(out, who=shown if person else "", style=style, fmt=fmt, kind_label=kind_label)
        if who and not person:  # emissora: o nome nao abre o titulo, mas segue como 1a hashtag
            for plat in ("youtube", "instagram", "tiktok"):
                first = slug_tag(shown).lower()
                out[plat]["hashtags"] = clean_hashtags(
                    [first, *(t for t in out[plat]["hashtags"] if t.lower() != first)], plat,
                    LIMITS[plat]["hashtags"])
            out["youtube"]["tags"] = gta6_search_tags(shown, kind_label)  # o nome do canal tambem e busca
    return with_credit(out, credit_line({**(streamer or {}), "name": shown}, rights) if who else credit, first=lead)


ANY_QUOTE_RE = re.compile(r"\"([^\"\n]+)\"|“([^”\n]+)”|«([^»\n]+)»|‘([^’\n]+)’|(?<!\w)'([^'\n]{3,})'(?!\w)")


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _plain(text))


def faithful_quotes(text: str, transcript: str) -> str:
    """Aspas so em fala dita exatamente assim: a IA escrevia "‘PRECISAMOS DESNATURALIZAR...’" para "a gente precisa
    desnaturalizar". Citacao que nao esta na transcricao perde as aspas e fica como parafrase."""
    said = f" {' '.join(_tokens(transcript))} "

    def check(m: re.Match) -> str:
        inner = next(g for g in m.groups() if g is not None)
        toks = _tokens(inner)
        return m.group(0) if not toks or f" {' '.join(toks)} " in said else inner

    return ANY_QUOTE_RE.sub(check, str(text or ""))


def display_name(who: str, proposal: object) -> str:
    """Nome do canal como o publico escreve ("CNN Brasil"), aceito so se tiver as mesmas letras do nome configurado
    ("CNNbrasil"): a IA so muda espaco e maiuscula, nunca troca o nome."""
    name = re.sub(r"\s+", " ", str(proposal or "")).strip()
    if who and name and len(name) <= 40 and slug_tag(name).lower() == slug_tag(who).lower():
        return name
    return who


def without_offensive_sentences(text: str) -> str:
    """Tira do texto da IA as frases com palavra ofensiva ("termina achando tudo uma ideia idiota"): mascarada,
    ela virava "i****a" na descricao. Se todas tiverem, o texto fica e a mascara de _package resolve."""
    text = str(text or "")
    parts = re.split(r"(?<=[.!?…])\s+", text.strip())
    keep = [p for p in parts if not any(_offensive(w) for w in WORD_RE.findall(QUOTE_RE.sub("", p)))]
    if len(keep) == len(parts) or not keep:
        return text
    return " ".join(keep)

def _vet(out: dict, base: dict, *, language: str, spoken: bool, sources: str, game: str, who: str,
         channel: str) -> None:
    """Confere o texto da IA (no lugar): o que falhar volta para o texto heuristico do mesmo campo."""
    pt = language.startswith("pt")
    known = _words(sources)
    yt = out["youtube"]
    title_words = _words(yt["title"]) - _words(who)
    bad_title = (bool(JARGON_RE.search(yt["title"])) or (pt and looks_english(yt["title"]))
                 or (not spoken and title_words and not (title_words & known)))
    if bad_title:
        yt["title"] = base["youtube"]["title"]
        out["cover_text"] = base["cover_text"]
    cover = str(out.get("cover_text") or "")
    if JARGON_RE.search(cover) or (pt and looks_english(cover)) or (
            not spoken and (_words(cover) - _words(who)) and not ((_words(cover) - _words(who)) & known)):
        out["cover_text"] = base["cover_text"]
    if JARGON_RE.search(yt["description"]) or (pt and looks_english(yt["description"])):
        yt["description"] = base["youtube"]["description"]
    for plat in ("instagram", "tiktok"):
        cap = out[plat]["caption"]
        if JARGON_RE.search(cap) or (pt and looks_english(cap)):
            out[plat]["caption"] = base[plat]["caption"]
    # hashtag escrita dentro da legenda/descricao sai do texto e vai para a lista (a publicacao junta as duas: a
    # mesma tag saia duas vezes, com e sem acento, TS-11)
    for plat, key in (("youtube", "description"), ("instagram", "caption"), ("tiktok", "caption")):
        text = str(out[plat][key] or "")
        inline = TITLE_HASHTAG_RE.findall(text)
        if inline:
            out[plat][key] = _tidy_text(TITLE_HASHTAG_RE.sub("", text))
            out[plat]["hashtags"] = clean_hashtags([*out[plat]["hashtags"], *inline], plat, 30)
    # hashtags: em pt-BR nada de generica em ingles; jogo so o informado (o nome do streamer nao e jogo)
    game_tag = slug_tag(game).lower() if game else ""
    allowed_names = {slug_tag(x).lower() for x in (who, channel, game) if x}
    for plat in ("youtube", "instagram", "tiktok"):
        tags = []
        for tag in out[plat]["hashtags"]:
            tag = TAG_SPELLING.get(tag.lower(), tag)
            low = tag.lower()
            if pt and low in EN_GENERIC_TAGS:
                continue
            if low in MOMENT_TAGS:
                continue  # "#reacao" numa fala de painel, "#fail", "#momentoengracado": nao dizem o assunto
            if who and low.startswith(slug_tag(who).lower()) and low not in allowed_names \
                    and not low.startswith("cortesd") and low != f"{slug_tag(who).lower()}cortes":
                continue  # "#cellbitgame", "#cellbitjump": o nome do streamer virou jogo/jogada
            if not spoken and low not in allowed_names and low != game_tag and not (_words(low) & known) \
                    and not low.startswith("cortesd"):
                continue  # sem fala, so hashtag que o chat ou o projeto confirmam
            tags.append(tag)
        out[plat]["hashtags"] = tags
