"""Palavroes em pt-BR (e os mais comuns em ingles) para o bipe opcional dos cortes.

Corte de live tem muito palavrao. As diretrizes de anuncios do YouTube tratam palavrao forte no comeco do video
(e em titulo e miniatura) com mais rigor que no meio dele, por isso o padrao do Clipador e bipar so o comeco; o
usuario pode bipar o corte todo ou desligar. A lista e editavel pelo glossario de palavras a bipar do projeto.
"""

from __future__ import annotations

import re
import unicodedata

# radicais: casam com variacoes (porra/porraaa, caralho/caralhoo, fodase/foda-se, puta/putaria...)
STRONG_PT = (
    "porra", "caralh", "cacete", "buceta", "boceta", "foda", "fode", "fodi", "fudid", "fudeu", "puta", "putaria",
    "merda", "arrombad", "cuzao", "cuzão", "fdp", "pqp", "vsf", "vtnc", "tnc", "krl", "piroca", "xota", "xoxota",
    "viado", "viadinho",
)
STRONG_EN = ("fuck", "shit", "bitch", "motherf", "asshole", "cunt")
EXACT = {"cu", "foda-se", "fodase"}
# palavras que comecam igual a um radical mas sao comuns e inofensivas
SAFE = {"putz", "viaduto", "merdinha-de-nada"}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9-]", "", text)


def is_profane(word: str, extra: tuple[str, ...] = ()) -> bool:
    w = _norm(word)
    if not w:
        return False
    if w in EXACT:
        return True
    if any(w.startswith(_norm(s)) for s in SAFE):
        return False
    stems = (*STRONG_PT, *STRONG_EN, *extra)
    return any(w.startswith(_norm(s)) for s in stems if _norm(s))


def mask(word: str) -> str:
    """'porra!' -> 'p***a!' (mantem a primeira e a ultima letra e a pontuacao)."""
    m = re.match(r"^(\W*)(\w)(\w*)(\w)(\W*)$", word, flags=re.UNICODE)
    if not m:
        return re.sub(r"\w", "*", word)
    lead, first, middle, last, tail = m.groups()
    return f"{lead}{first}{'*' * max(1, len(middle))}{last}{tail}"
