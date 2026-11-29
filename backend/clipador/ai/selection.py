"""Selecao dos melhores momentos combinando transcricao, audio e movimento.

1. Sinais (volume + movimento) apontam picos mesmo sem fala.
2. A IA le a transcricao com os picos marcados e propoe trechos com comeco, meio e fim.
3. Um pos-processamento deterministico garante as regras: duracao, nao cortar frases, manter a
   preparacao da jogada, evitar repeticao e respeitar palavras proibidas.
4. Regras de quem corta lives: o pedido falado do streamer ("clipa isso") vira candidato e marca o fim do
   momento; trechos mutados pela plataforma ficam de fora; o corte nao abre em saudacao ("fala galera"), termina
   na reacao ao desfecho e o gancho segue as regras de texto curto que conta o que esta em jogo.
Sem IA disponivel, a etapa 2 e substituida por heuristicas (e isso fica registrado na justificativa).
"""

from __future__ import annotations

import copy
import math
import re
import unicodedata
from dataclasses import dataclass, field

import numpy as np

from ..chat import ChatSignal, blend_curve

# excesso de mensagens que conta como reacao do chat (~3 desvios acima do normal da propria live); abaixo disso e
# flutuacao comum de uma live movimentada
CHAT_SIGNIFICANT = 1.0
from ..media.analysis import Signals, excitement_curve, find_peaks, muted_spans, reaction_end
from ..media.profanity import is_profane
from ..profiles import BASE_PROFILES, KIND_TO_PROFILE, MOMENT_KINDS
from ..twitch import heat_score, hot_spans
from . import games as games_mod
from . import llm
from .bordas import EDGE_WEIGHT, SEARCH_AFTER, SEARCH_BEFORE, Edges, Fit, end_kind_ok, start_kind_ok
from .transcribe import Transcript

PAD_IN, PAD_OUT = 0.35, 0.45  # folga antes da primeira e depois da ultima palavra (a mesma do snap)

# Pedido de corte falado: o clipe da plataforma pega o que ja passou, entao o pedido marca o FIM do momento.
# Comparado sem acento, sem caixa e sem pontuacao, palavra por palavra da transcricao.
CLIP_COMMANDS = ("clipa isso", "clipa ai", "clipa essa", "clipem isso", "alguem clipa", "corta isso",
                 "isso vai pro corte", "isso vai para o corte", "clip that", "clip this", "clip it")
COMMAND_LOOKBACK = 45.0  # quanto do que veio antes do pedido entra no corte
COMMAND_GAP = 0.2  # o corte termina antes do pedido: ele nunca aparece no video
COMMAND_BONUS = 15.0  # o pedido do streamer vale mais que um pico isolado de audio/movimento
COMMAND_MARGIN = 10.0  # o pedido so perde a vaga para um trecho sobreposto com nota claramente maior
# momento marcado na gravacao da live (tecla de atalho): quem marca aperta logo depois do lance. Sem nenhum sinal
# do lance (chat, audio, movimento), a janela fica fixa nessa faixa; com sinal, ela vai do comeco do lance ao fim
# da reacao (ver _mark_span)
MARK_LOOKBACK = 40.0
MARK_AFTER = 8.0
MARK_SEARCH_BEFORE = 30.0  # o lance que motivou a tecla veio ate 30 s antes dela...
MARK_SEARCH_AFTER = 25.0  # ...e o chat (ja deslocado para o lance) explode ate 25 s depois dela
MARK_NEAR = 60.0  # sem lance na faixa acima: o pico mais proximo ate 1 min dali (dentro do recorte da marca)
MARK_PEAK_MIN = 0.45  # forca minima de um pico de audio/movimento para contar como o lance da marca
FORCED_SOURCES = ("comando", "marca")
# sugestao do chat ao vivo (pico de risada/hype na Twitch): candidata forte, mas sem forcar vaga; o instante ja
# vem deslocado para o lance (o chat reage depois)
HINT_SOURCE = "chat_ao_vivo"
HINT_BEFORE, HINT_AFTER = 20.0, 10.0
# clipes que os espectadores fizeram da VOD na Twitch (ideia do OpenShorts, MIT): ate um terco das vagas fica
# reservado aos momentos mais clipados pelo publico; o resto disputa a vaga pela nota, como os outros
VIEWER_SOURCE = "espectadores"
VIEWER_RESERVE = 1 / 3
NEGATIONS = {"nao", "nunca", "never", "dont"}

# saudacao e vinheta do canal nos primeiros segundos matam o gancho: o corte comeca na frase seguinte
GREETINGS = ("fala galera", "fala pessoal", "e ai galera", "salve", "boa noite chat", "bom dia chat",
             "boa tarde chat", "hoje a gente vai", "nesse video", "se inscreve", "deixa o like")
GREETING_WINDOW = 3.0
NOT_A_GREETING_AFTER_SALVE = {"o", "a", "os", "as", "esse", "essa", "este", "esta", "isso", "aquilo", "meu",
                              "minha", "seu", "sua", "tudo"}  # "salve o jogo" e verbo

# perfis em que o desfecho e um pico de reacao (grito, risada): o corte termina quando a reacao acaba
REACTION_PROFILES = ("competitive", "funny", "horror")

# gancho na tela: curto, com o que esta em jogo; rotulo de cena nao diz nada a quem nao viu a live
HOOK_MAX_CHARS = 40
HOOK_MAX_WORDS = 7
HOOK_SHOW_S = 4.5  # o gancho fica na tela nos primeiros ~4 s: a legenda desse trecho nao pode ser o gancho
SCENE_LABELS = ("momento engracado", "olha isso", "que jogada", "momento epico", "olha so", "vejam isso",
                "assista ate o final", "voce nao vai acreditar")

KIND_HINTS: dict[str, tuple[str, ...]] = {
    "dica": ("dica", "truque", "macete", "tutorial", "como fazer", "passo a passo", "sempre ", "nunca ",
             "o segredo", "aprenda", "tip", "how to"),
    "fail": ("caí", "cai do", "morri", "errei", "que vergonha", "não, não", "nao, nao", "perdi", "bugou",
             "que burro", "fail"),
    "susto": ("susto", "que medo", "assustei", "meu coração", "socorro", "corre", "ai!", "jumpscare"),
    "engracado": ("kkk", "haha", "hahaha", "rsrs", "que isso", "não acredito", "mano do céu", "tá maluco"),
    "vitoria": ("ganhamos", "ganhei", "vitória", "vitoria", "vencemos", "subimos", "campeão", "win", "gg"),
    "jogada": ("que jogada", "olha isso", "clutch", "ace", "headshot", "de uma vez", "absurda", "insano",
               "que tiro", "triple", "quadra", "penta"),
    "derrota": ("perdemos", "fomos eliminados", "eliminado", "derrota"),
    "reacao": ("meu deus", "caramba", "nossa", "oh my god", "what"),
}

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["clips"],
    "properties": {"clips": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["first_line", "last_line", "context_line", "payoff_line", "start", "end", "kind", "title",
                     "hook_text", "reason", "score"],
        "properties": {
            "first_line": {"type": "integer"}, "last_line": {"type": "integer"},
            "context_line": {"type": "integer"}, "payoff_line": {"type": "integer"},
            "start": {"type": "number"}, "end": {"type": "number"},
            "kind": {"type": "string", "enum": list(MOMENT_KINDS)},
            "title": {"type": "string"}, "hook_text": {"type": "string"},
            "reason": {"type": "string"}, "score": {"type": "number"},
        }}}},
}


@dataclass
class Candidate:
    start: float
    end: float
    kind: str
    title: str = ""
    hook_text: str = ""
    reason: str = ""
    score: float = 0.0
    source: str = "sinais"
    peaks: list[float] = field(default_factory=list)
    signals: dict = field(default_factory=dict)
    profile_key: str = ""
    profile_reason: str = ""
    proposed: tuple[float, float] | None = None  # trecho que a IA propos (antes dos ajustes de borda)
    retext: bool = False  # titulo/gancho nao batem com o trecho final: reescrever a partir da fala
    chat_only: bool = False  # so o chat apontou o momento: o tempo exato do lance e incerto
    label: str = ""  # rotulo dado por quem marcou o momento na live (dica de titulo e gancho)
    chat_end: float | None = None  # o chat voltou ao normal aqui (fim da reacao): o corte nao termina antes
    replaces: list[int] = field(default_factory=list)  # cortes ja feitos (de outro video da live) que este substitui
    no_lance: bool = False  # marca sem nenhum sinal de lance: sai com nota baixa e aviso, sem aprovacao automatica
    anchor: float | None = None  # instante que originou o corte (tecla da marca, sugestao do chat, pedido falado)
    origin_reason: str = ""  # a parte do motivo que diz a origem (marca, pedido): fica quando o texto e reescrito
    judged: bool = False  # corte achado pelos sinais que a IA ja leu e aprovou (titulo, gancho e nota dela)
    # ajuste unico de bordas (bordas.py) e auditoria
    core: tuple[float | None, float | None] = (None, None)  # nucleo que tem de ficar no corte (contexto, fecho)
    ctx_t: float | None = None  # inicio da linha de contexto indicada pela IA (o corte nao comeca depois dela)
    pay_t: float | None = None  # fim da linha do fecho indicada pela IA (o corte nao termina antes dela)
    base_score: float | None = None  # nota sem o bonus de origem (marca/pedido): compara cortes do mesmo lance
    edge_pts: float = 0.0  # pontos das bordas (0 = comeca e termina em frase inteira)
    edge_kinds: tuple[str, str] = ("", "")
    origin_t: float | None = None  # instante que originou o corte (pico dos sinais, sugestao do chat)
    prop_id: int | None = None  # proposta da IA (stats["propostas_ia"]) que originou este corte
    trail: list[str] = field(default_factory=list)  # ajustes feitos na janela, para a auditoria
    fate: str = ""  # por que o candidato saiu (auditoria das propostas da IA)
    ai_score: float | None = None  # nota que a IA deu a proposta (antes de misturar com os sinais)
    whole: bool = True  # contem inteiros os cortes que substitui (o motivo so diz "pega o lance inteiro" assim)

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class SelectionPrefs:
    min_duration: float = 15.0
    max_duration: float = 59.0
    max_clips: int = 6
    priorities: list[str] = field(default_factory=list)
    avoid_words: list[str] = field(default_factory=list)
    themes: str = ""
    language: str = "pt"
    # vagas a mais so para picos fortes do chat (gravacao de live): a cota pela duracao da parte (1 corte em 5 min)
    # deixava de fora o maior pico da live enquanto uma marca sem lance entrava
    burst_clips: int = 0


def fmt_ts(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{s:04.1f}"


def sentence_bounds(tr: Transcript) -> list[tuple[float, float]]:
    """Frases como (inicio, fim), quebrando em pontuacao final, pausas longas ou num novo segmento da transcricao
    que comeca com maiuscula ou numero (com audio de live o reconhecimento as vezes nao pontua: "Agora." /
    "1, 2, 3" / "Que jogada absurda" / "Pegou todo mundo" viravam uma frase so)."""
    out: list[tuple[float, float]] = []
    cur_start: float | None = None
    prev_end = 0.0
    words = [(w, i == 0) for seg in tr.segments for i, w in enumerate(seg.get("words", []))]
    for w, seg_first in words:
        lead = w["text"].lstrip(" \"'“‘(¿¡-")[:1]
        if cur_start is None:
            cur_start = w["t0"]
        elif w["t0"] - prev_end > 0.9 or (seg_first and (lead.isupper() or lead.isdigit())):
            out.append((cur_start, prev_end))
            cur_start = w["t0"]
        prev_end = w["t1"]
        if w["text"].rstrip().endswith((".", "!", "?", "…")):
            out.append((cur_start, w["t1"]))
            cur_start = None
    if cur_start is not None:
        out.append((cur_start, prev_end))
    return out


def snap(start: float, end: float, sentences: list[tuple[float, float]], total: float,
         prefs: SelectionPrefs, anchor: list[float] | None = None) -> tuple[float, float]:
    """Ajusta as bordas para nao cortar frases e respeitar a duracao configurada."""
    pad_in, pad_out = 0.35, 0.45
    # inicio: se cair dentro de uma frase, recua ate o comeco dela
    for a, b in sentences:
        if a - 0.05 < start < b:
            start = a
            break
    # fim: se cair dentro de uma frase, avanca ate o final dela
    for a, b in sentences:
        if a < end < b + 0.05:
            end = b
            break
    start, end = max(0.0, start - pad_in), min(total, end + pad_out)

    # curto demais: cresce incluindo frases vizinhas (primeiro para tras, que da contexto)
    guard = 0
    while end - start < prefs.min_duration and guard < 40:
        guard += 1
        before = [s for s in sentences if s[1] <= start + 0.4]
        after = [s for s in sentences if s[0] >= end - 0.5]
        grew = False
        if before and (start - before[-1][0]) < 12 and guard % 2 == 1:
            start = max(0.0, before[-1][0] - pad_in)
            grew = True
        elif after and (after[0][1] - end) < 12:
            end = min(total, after[0][1] + pad_out)
            grew = True
        if not grew:
            need = prefs.min_duration - (end - start)
            start = max(0.0, start - need * 0.6)
            end = min(total, end + (prefs.min_duration - (end - start)))
            break

    # longo demais: apara pelas frases, preservando os picos (anchor)
    guard = 0
    while end - start > prefs.max_duration and guard < 60:
        guard += 1
        inside = [s for s in sentences if s[0] >= start - 0.4 and s[1] <= end + 0.5]
        first_anchor = min(anchor) if anchor else (start + end) / 2
        last_anchor = max(anchor) if anchor else (start + end) / 2
        cut_tail = len(inside) > 1 and inside[-1][0] > last_anchor + 1.5
        cut_head = len(inside) > 1 and inside[0][1] < first_anchor - 3.0
        if cut_tail and (not cut_head or (end - last_anchor) > (first_anchor - start)):
            end = inside[-2][1] + pad_out
        elif cut_head:
            start = inside[1][0] - pad_in
        else:
            # sem frase para apoiar: centraliza a janela no pico
            center = (first_anchor + last_anchor) / 2
            start = max(0.0, min(start + (end - start - prefs.max_duration), center - prefs.max_duration * 0.6))
            end = start + prefs.max_duration
            break
    start, end = _no_bleed(start, end, sentences)
    return round(max(0.0, start), 2), round(min(total, end), 2)


def _no_bleed(start: float, end: float, sentences: list[tuple[float, float]]) -> tuple[float, float]:
    """A folga depois da ultima palavra (e antes da primeira) nunca entra na frase vizinha: com a fala colada, o
    corte 10 terminava em "Isso faz tempo, tá? Tanto é" (a folga de 0,45 s pegava o comeco da frase seguinte, que
    aparecia na legenda)."""
    for a, b in sentences:
        if end - PAD_OUT - 0.02 < a < end and a > start + 1.0:
            end = max(a - 0.06, max((y for _, y in sentences if y <= a), default=a - 0.06))
            break
    for a, b in reversed(sentences):
        if start < b < start + PAD_IN + 0.02 and b < end - 1.0:
            start = min(b + 0.06, min((x for x, _ in sentences if x >= b), default=b + 0.06))
            break
    return start, end


# ----------------------------------------------------------------------------- texto falado
def _fold(text: str) -> str:
    """Minusculas e sem acento ("Clipa AÍ" -> "clipa aí" -> "clipa ai")."""
    text = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _fold(text))


def _word_tokens(words: list[dict]) -> list[tuple[str, float, float, int]]:
    """(token, inicio, fim, indice da palavra). Uma "palavra" do glossario pode ter mais de um token."""
    out = []
    for i, w in enumerate(words):
        for tok in _tokens(w.get("text", "")):
            out.append((tok, float(w["t0"]), float(w["t1"]), i))
    return out


def _phrases(items: tuple[str, ...]) -> list[tuple[str, ...]]:
    return sorted({tuple(_tokens(p)) for p in items}, key=len, reverse=True)  # a mais longa ganha


_COMMAND_PHRASES = _phrases(CLIP_COMMANDS)
_GREETING_PHRASES = _phrases(GREETINGS)


def _match_at(toks: list, i: int, phrases: list[tuple[str, ...]]) -> tuple[str, ...] | None:
    for ph in phrases:
        if tuple(t[0] for t in toks[i:i + len(ph)]) == ph:
            return ph
    return None


def _ends_clause(word: dict) -> bool:
    return str(word.get("text", "")).rstrip().endswith((",", ".", "!", "?", "…", ";", ":"))


def _negated(toks: list, i: int, words: list[dict]) -> bool:
    """"nao clipa isso" e o contrario de um pedido; "Nao, nao! Clipa isso!" (com pausa) continua sendo pedido."""
    if i == 0 or _ends_clause(words[toks[i - 1][3]]):
        return False
    prev = toks[i - 1][0]
    if prev in NEGATIONS:
        return True
    return prev == "t" and i > 1 and toks[i - 2][0] in ("don", "doesn", "didn")  # "don't clip that"


def find_clip_commands(tr: Transcript) -> list[dict]:
    """Pedidos de corte falados pelo streamer, em ordem: {t (inicio do pedido), end (fim), said (como foi dito)}.

    Repeticoes seguidas ("clipa isso, clipa isso!") viram um pedido so, marcado pelo primeiro.
    """
    words = tr.words()
    toks = _word_tokens(words)
    out: list[dict] = []
    i = 0
    while i < len(toks):
        ph = _match_at(toks, i, _COMMAND_PHRASES)
        if ph is None:
            i += 1
            continue
        j = i + len(ph) - 1
        if not _negated(toks, i, words):
            t0, t1 = toks[i][1], toks[j][2]
            idx = sorted({toks[k][3] for k in range(i, j + 1)})
            said = re.sub(r"^[\W_]+|[\W_]+$", "", " ".join(words[k]["text"].strip() for k in idx).lower())
            if out and t0 - out[-1]["end"] <= 10.0:
                out[-1]["end"] = round(max(out[-1]["end"], t1), 2)
            else:
                out.append({"t": round(t0, 2), "end": round(t1, 2), "said": said})
        i = j + 1
    return out


def _inside(t: float, sentences: list[tuple[float, float]]) -> tuple[float, float] | None:
    for a, b in sentences:
        if a + 0.05 < t < b - 0.05:
            return a, b
    return None


def _start_forward(start: float, sentences: list[tuple[float, float]], limit: float) -> float:
    """Inicio no meio de uma frase avanca para a frase seguinte (sem passar de `limit`)."""
    if _inside(start, sentences) is None:
        return start
    nxt = next((a for a, _ in sentences if a >= start), None)
    if nxt is None or nxt >= limit:
        return start
    return _no_bleed(max(start, nxt - PAD_IN), limit, sentences)[0]


def _start_back(start: float, sentences: list[tuple[float, float]], lo: float) -> float:
    """Inicio no meio de uma frase recua para o comeco dela (sem passar de `lo`)."""
    hit = _inside(start, sentences)
    if hit is None or hit[0] - PAD_IN < lo - 1e-6:
        return start
    return max(lo, hit[0] - PAD_IN)


def _end_back(end: float, sentences: list[tuple[float, float]], lo: float) -> float:
    """Fim no meio de uma frase recua para o fim da frase anterior (sem passar de `lo`)."""
    if _inside(end, sentences) is None:
        return end
    prev = [b for _, b in sentences if b <= end]
    if not prev or prev[-1] + PAD_OUT <= lo:
        return end
    return _no_bleed(lo, min(end, prev[-1] + PAD_OUT), sentences)[1]


def _end_forward(end: float, sentences: list[tuple[float, float]], hi: float) -> float:
    """Fim no meio de uma frase avanca ate o fim dela (sem passar de `hi`)."""
    hit = _inside(end, sentences)
    if hit is None or hit[1] + PAD_OUT > hi + 1e-6:
        return end
    return hit[1] + PAD_OUT


def _command_span(cmd: dict, sentences: list[tuple[float, float]], prefs: SelectionPrefs) -> tuple[float, float] | None:
    """[pedido - 45 s, pedido - 0,2 s], com o inicio no comeco de uma frase e o fim sempre antes do pedido."""
    end = math.floor((cmd["t"] - COMMAND_GAP) * 100 + 1e-6) / 100
    if end <= 1.0:
        return None
    start = _start_forward(max(0.0, cmd["t"] - COMMAND_LOOKBACK), sentences, end)
    if end - start > prefs.max_duration:
        start = _start_forward(end - prefs.max_duration, sentences, end)
    if end - start < prefs.min_duration:
        start = _start_back(max(0.0, end - prefs.min_duration), sentences, 0.0)
    return round(max(0.0, start), 2), end


def _command_reason(cmd: dict) -> str:
    return (f"O streamer pediu este corte na live (disse “{cmd['said']}” em {fmt_ts(cmd['t'])}); o trecho mostra o "
            "que veio antes do pedido e termina antes dele.")


def _live_ts(t: float, live_offset: float | None) -> str:
    """Instante para o motivo: o minuto da live quando o video e um pedaco dela (marca, parte), senao do video."""
    if live_offset is None:
        return f"em {fmt_ts(t)}"
    return f"{fmt_ts(t + float(live_offset))} da live"


def _mark_reason(m: float, label: str, meta: dict, live_offset: float | None) -> str:
    """Motivo de um momento marcado: a sugestao do chat aceita nao e "você marcou", e o tempo e o da live (a
    posicao dentro do recorte de 80 s da marca, "1:00.0", nao diz nada)."""
    said = f" com o rótulo “{label}”" if label else ""
    if meta.get("live_t") is not None:
        when = f"{fmt_ts(float(meta['live_t']))} da live"
    else:
        when = _live_ts(m, live_offset)
    if meta.get("source") == "chat":
        note = str(meta.get("note") or "").strip().rstrip(".")
        return f"Sugerido pelo chat ao vivo ({when}){said}." + (f" {note}." if note else "")
    if live_offset is None and meta.get("live_t") is None:
        return f"Você marcou este momento durante a gravação da live (em {fmt_ts(m)}){said}."
    return f"Você marcou este momento durante a gravação da live ({when}){said}."


def _greeting_end(tr: Transcript, start: float) -> float | None:
    """Fim da saudacao ou vinheta do canal que comeca nos primeiros segundos do corte (None se nao houver)."""
    words = tr.words(start, start + GREETING_WINDOW + 4.0)
    toks = _word_tokens(words)
    for i, (_, t0, _, _) in enumerate(toks):
        if t0 >= start + GREETING_WINDOW:
            break
        if t0 < start - 0.4:
            continue
        ph = _match_at(toks, i, _GREETING_PHRASES)
        if ph is None:
            continue
        if ph == ("salve",) and i + 1 < len(toks) and toks[i + 1][0] in NOT_A_GREETING_AFTER_SALVE \
                and not _ends_clause(words[toks[i][3]]):
            continue
        return toks[i + len(ph) - 1][2]
    return None


def _skip_greeting(start: float, end: float, tr: Transcript, sentences: list[tuple[float, float]],
                   prefs: SelectionPrefs, anchors: list[float]) -> float:
    """Leva o inicio para a frase seguinte a uma saudacao de abertura, se o corte continuar com a duracao minima
    e a preparacao do momento (o pico) continuar dentro."""
    for _ in range(3):
        g_end = _greeting_end(tr, start)
        if g_end is None:
            break
        cur = next(((a, b) for a, b in sentences if a - 0.05 <= g_end <= b + 0.05), None)
        after = cur[1] if cur else g_end
        nxt = next((a for a, _ in sentences if a >= after - 0.01 and a > g_end), None)
        if nxt is None:
            break
        new_start = max(after, nxt - PAD_IN)
        if end - new_start < prefs.min_duration or (anchors and new_start > min(anchors) - 1.0):
            break
        start = round(new_start, 2)
    return start


def _fit_outside(start: float, end: float, spans: list[tuple[float, float]], sentences: list[tuple[float, float]],
                 prefs: SelectionPrefs, anchors: list[float], total: float, *,
                 snap_end: bool = True) -> tuple[float, float, bool] | None:
    """Encaixa o corte fora dos trechos proibidos (mutados pela plataforma, pedido de corte falado).

    Fica o pedaco com o pico (ou o maior), com as bordas para dentro sem cortar frase; se ficar curto, cresce
    para o lado livre. Devolve (inicio, fim, mudou) ou None quando nao sobra um corte com a duracao minima.
    """
    hits = sorted((a, b) for a, b in spans if a < end - 0.01 and b > start + 0.01)
    if not hits:
        return start, end, False
    pieces: list[tuple[float, float]] = []
    cur = start
    for a, b in hits:
        if a > cur:
            pieces.append((cur, a))
        cur = max(cur, b)
    if cur < end:
        pieces.append((cur, end))
    if not pieces:
        return None
    s, e = max(pieces, key=lambda p: (any(p[0] <= t <= p[1] for t in anchors), p[1] - p[0]))
    lo = max([b for _, b in spans if b <= s + 0.01] + [0.0])
    hi = min([a for a, _ in spans if a >= e - 0.01] + [total])
    if s > start:
        s = _start_forward(s, sentences, e)
    if e < end and snap_end:
        e = _end_back(e, sentences, s)
    need = prefs.min_duration - (e - s)
    if need > 0:
        s = _start_back(max(lo, s - need), sentences, lo)
        need = prefs.min_duration - (e - s)
        if need > 0:
            e = _end_forward(min(hi, e + need), sentences, hi)
    if e - s < prefs.min_duration - 0.05:
        return None
    return round(s, 2), round(e, 2), True


REACTION_GAP = 0.8  # fala que comeca ate 0,8 s depois do fim ainda e a reacao ("Que jogada absurda. Pegou todo mundo")
REACTION_EXTRA = 4.0  # no maximo 4 s a mais por causa dela


def _reaction_speech(start: float, end: float, sentences: list[tuple[float, float]], total: float,
                     prefs: SelectionPrefs) -> float:
    """O fim pela reacao do audio pode cair na pausa entre duas frases da mesma reacao: a frase colada entra."""
    limit = min(total, end + REACTION_EXTRA, start + prefs.max_duration)
    for a, b in sentences:
        if a < end - PAD_OUT - 0.05:
            continue
        if a - (end - PAD_OUT) > REACTION_GAP or b + PAD_OUT > limit:
            break
        end = round(b + PAD_OUT, 2)
    return end


def _payoff(anchors: list[float], strength: dict[float, float]) -> float:
    """O desfecho: o ultimo pico forte do trecho (pelo menos 60% do mais forte)."""
    top = max(strength.get(t, 0.0) for t in anchors)
    strong = [t for t in anchors if strength.get(t, 0.0) >= 0.6 * top]
    return max(strong or anchors)


# pico do chat realinhado ao lance: um pico de audio/movimento claro (forca >= REANCHOR_MIN na curva sem o chat) na
# janela em que o lance pode ter acontecido
REANCHOR_MIN = 0.55
REANCHOR_BEFORE = 8.0  # o chat pode demorar mais que o atraso configurado: o lance veio antes
REANCHOR_SLACK = 3.0  # a contagem do chat e suavizada em 10 s: o pico dela tem alguns segundos de folga


def reanchor_chat_peaks(peaks: list[dict], base_curve: np.ndarray, rate: int, lag: float, *,
                        min_gap_s: float) -> tuple[list[dict], int]:
    """Leva cada pico puxado pelo chat para o lance que o chat comentou.

    O horario do chat ja vem deslocado pelo atraso configurado (chat_lag_s), mas o atraso real varia muito de uma
    live para outra (2 a 35 s). Com o atraso configurado maior que o real, o pico do chat caia antes do lance (o
    corte terminava antes da reacao); com ele menor, depois. Se ha um pico claro de audio/movimento na janela
    possivel (de REANCHOR_BEFORE s antes ate o momento em que o chat de fato reagiu), o pico passa para ele; sem
    lance claro, fica onde o chat apontou. Picos que caem no mesmo lance viram um so (o mais forte, com o chat).
    """
    if not len(base_curve):
        return peaks, 0
    base_peaks = find_peaks(base_curve, rate, min_gap_s=3.0, limit=400, min_z=REANCHOR_MIN)
    moved = 0
    out: list[dict] = []
    for p in peaks:
        q = dict(p)
        if (q.get("chat") or {}).get("chat_excesso", 0) >= CHAT_SIGNIFICANT:
            lo, hi = q["t"] - REANCHOR_BEFORE, q["t"] + max(0.0, lag) + REANCHOR_SLACK
            near = [b for b in base_peaks if lo <= b["t"] <= hi]
            if near:
                best = max(near, key=lambda b: (b["strength"], -abs(b["t"] - q["t"])))
                i = int(q["t"] * rate)
                here = float(base_curve[max(0, i - rate):i + rate + 1].max()) if i < len(base_curve) else 0.0
                if abs(best["t"] - q["t"]) > 1.0 and here < 0.7 * best["strength"]:
                    q["chat_t"], q["t"] = q["t"], best["t"]
                    moved += 1
        out.append(q)
    # dois picos no mesmo lance: fica o mais forte, com o chat de qualquer um deles
    out.sort(key=lambda x: x["strength"], reverse=True)
    merged: list[dict] = []
    for q in out:
        twin = next((m for m in merged if abs(m["t"] - q["t"]) < min_gap_s * 0.5), None)
        if twin is None:
            merged.append(q)
        elif q.get("chat") and not twin.get("chat"):
            twin["chat"] = q["chat"]
    merged.sort(key=lambda x: x["t"])
    return merged, moved


def guess_kind(text: str, strength: float, *, talk: bool = False) -> str:
    """Tipo do momento pelas palavras faladas. Sem palavra que diga o tipo, um pico forte so vira "jogada" numa live
    de jogo: em conversa, podcast ou mesa de estudio (`talk`) ele e uma reacao."""
    low = text.lower()
    best, hits = "", 0
    for kind, hints in KIND_HINTS.items():
        n = sum(low.count(h) for h in hints)
        if n > hits:
            best, hits = kind, n
    if best:
        return best
    if strength >= 0.45:
        return "reacao" if talk else "jogada"
    return "historia"


# ----------------------------------------------------------------------------- imagem e som da gravacao
# Tela preta (janela minimizada, cena vazia do OBS) ou imagem congelada (captura parada) nao e corte: o motor
# chegou a publicar um corte 100% preto com legenda por cima. Medido nas curvas da analise (brilho medio e
# diferenca entre quadros, 4 por segundo), sem decodificar o video de novo.
BLACK_LEVEL = 12.0  # brilho medio (0..255) abaixo disso: quadro preto (cena escura de jogo fica acima de ~20)
BLACK_MIN_S = 1.5  # fade curto para preto nao conta
FROZEN_MOTION = 0.12  # diferenca entre quadros abaixo disso: imagem parada (webcam de pessoa parada passa de 0,3)
FROZEN_MIN_S = 3.0
FROZEN_LONG_S = 10.0  # imagem parada com som por mais que isso: a captura travou
DEAD_MAX_FRACTION = 0.2  # corte com mais que isso de imagem morta e descartado
# Cutscene sem reacao: fala do jogo em outro idioma (Transcript.foreign_seconds) em boa parte do corte e o streamer
# quase calado. Medido nos cortes da live de GTA 6 do alanzoka: os de cutscene tinham 68-75% de fala do jogo e no
# maximo 0,14 palavra/s do streamer; os bons, ate 9% de jogo e pelo menos 0,38 palavra/s.
CUTSCENE_GAME_SHARE = 0.4
CUTSCENE_MAX_WORDS_PER_S = 0.4
SILENT_DB = -70.0  # silencio digital (o mesmo limiar dos trechos mutados)
SILENT_FRACTION = 0.8  # corte com 80% ou mais de silencio digital: "sem som"


def _runs(mask: np.ndarray, need: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    i, n = 0, len(mask)
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        if j - i >= need:
            out.append((i, j))
        i = j
    return out


def dead_picture_spans(sig: Signals) -> list[tuple[float, float]]:
    """Trechos (s) de tela preta (>= 1,5 s) ou imagem congelada (>= 3 s), juntos e em ordem."""
    n = min(len(sig.brightness), len(sig.motion))
    if n == 0:
        return []
    rate = sig.rate
    black = np.asarray(sig.brightness[:n], dtype=np.float32) < BLACK_LEVEL
    frozen = np.asarray(sig.motion[:n], dtype=np.float32) < FROZEN_MOTION
    rms = np.asarray(sig.rms_db[:n], dtype=np.float32)
    quiet = rms <= SILENT_DB
    runs = _runs(black, max(1, int(BLACK_MIN_S * rate)))
    if len(rms) and float(quiet.mean()) < 0.95:
        # imagem parada so e "morta" com som na gravacao para comparar: captura congelada calada, ou parada por 10 s
        # ou mais. Video sem audio nenhum (ou com a faixa zerada) pode ser so uma tela fixa de proposito
        for a, b in _runs(frozen, max(1, int(FROZEN_MIN_S * rate))):
            if float(quiet[a:b].mean()) >= 0.8 or (b - a) >= FROZEN_LONG_S * rate:
                runs.append((a, b))
    runs.sort()
    merged: list[list[int]] = []
    for a, b in runs:
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(round(a / rate, 2), round(b / rate, 2)) for a, b in merged]


def _span_fraction(spans: list[tuple[float, float]], start: float, end: float) -> float:
    if end <= start:
        return 0.0
    cover = sum(max(0.0, min(b, end) - max(a, start)) for a, b in spans)
    return min(1.0, cover / (end - start))


def silent_fraction(sig: Signals, start: float, end: float) -> float:
    """Fracao do trecho em silencio digital (audio da captura zerado)."""
    a, b = int(start * sig.rate), int(end * sig.rate)
    seg = sig.rms_db[a:b]
    return float((seg <= SILENT_DB).mean()) if len(seg) else 1.0


# trocas de camera: numa producao com varias cameras (podcast, mesa, talk show) a troca de plano e um salto enorme
# de diferenca entre quadros que nao e lance nenhum; acima deste ritmo a live e tratada como estudio
MULTICAM_CUTS_PER_MIN = 3.0


def lance_signals(sig: Signals) -> tuple[Signals, bool]:
    """Curvas sem o salto de movimento das trocas de camera. Devolve (sinais, estudio com varias cameras).

    O quadro da troca de plano deixa de contar como movimento (vale a mediana da vizinhanca); com trocas
    frequentes (estudio), a densidade de cortes de cena tambem deixa de contar como lance."""
    cuts = np.asarray(sig.cuts, dtype=np.float32)
    if not len(cuts) or not len(sig.motion):
        return sig, False
    minutes = max(len(sig.motion) / sig.rate / 60.0, 1e-6)
    multicam = len(cuts) / minutes >= MULTICAM_CUTS_PER_MIN and len(cuts) >= 3
    motion = np.array(sig.motion, dtype=np.float32, copy=True)
    n = len(motion)
    for t in cuts:
        i = int(round(float(t) * sig.rate))
        lo, hi = max(0, i - 1), min(n, i + 2)
        around = np.concatenate([motion[max(0, i - 8):lo], motion[hi:min(n, i + 9)]])
        if len(around):
            motion[lo:hi] = np.float32(np.median(around))
    out = Signals(rate=sig.rate, rms_db=sig.rms_db, motion=motion, cols=sig.cols, brightness=sig.brightness,
                  cuts=np.zeros(0, np.float32) if multicam else cuts)
    return out, multicam


# ----------------------------------------------------------------------------- reacao do chat
CHAT_CALM = 0.3  # atividade do chat (excesso sobre o normal da live) abaixo disso: chat no ritmo normal
CHAT_STRONG = 2.0  # pico forte do chat: ganha uma das vagas extras da parte (burst_clips)
AI_STRONG = 65.0  # proposta da IA com nota a partir daqui tambem disputa as vagas extras da parte
CHAT_SETUP = 10.0  # o corte comeca uns segundos antes de o chat comecar a subir (a preparacao do lance)
CHAT_TAIL = 4.0  # e termina uns segundos depois de o chat voltar ao normal (o fim da reacao na tela vem antes)
CHAT_REACT_MAX = 30.0  # a reacao do chat medida no maximo ate 30 s depois do pico


def chat_span(chat: ChatSignal, t: float, *, back: float = 30.0, fwd: float = CHAT_REACT_MAX) -> tuple[float, float]:
    """(comeco da subida, volta ao normal) do pico do chat em `t`, nos horarios ja deslocados para o lance.

    A subida e o lance (as primeiras mensagens vem logo depois dele); a volta ao normal e o fim da reacao: o
    pico de mensagens costuma vir 15 a 25 s depois do lance, com a mesa ainda rindo."""
    act = chat.activity
    rate = chat.rate
    n = len(act)
    i = min(max(0, int(t * rate)), max(0, n - 1))
    if n == 0:
        return t, t
    lo = max(0, i - int(back * rate))
    j = i
    while j > lo and act[j - 1] >= CHAT_CALM:
        j -= 1
    hi = min(n, i + int(fwd * rate))
    k = i
    while k < hi - 1 and act[k + 1] >= CHAT_CALM:
        k += 1
    return round(j / rate, 2), round((k + 1) / rate, 2)


def _chat_peak(chat: ChatSignal | None, lo: float, hi: float) -> tuple[float, float] | None:
    """(instante, atividade) do maior excesso do chat em [lo, hi]."""
    if chat is None or not len(chat.activity):
        return None
    a, b = max(0, int(lo * chat.rate)), min(len(chat.activity), int(hi * chat.rate) + 1)
    if b <= a:
        return None
    j = a + int(np.argmax(chat.per10s[a:b] if float(chat.activity[a:b].max()) >= 2.4 else chat.activity[a:b]))
    return round(j / chat.rate, 2), float(chat.activity[j])


def _scene_start(start: float, cuts: np.ndarray, before: float) -> float:
    """Inicio numa troca de cena proxima (ate 4 s), se ela vem antes do lance: o corte abre num plano limpo."""
    near = [float(c) for c in cuts if abs(float(c) - start) <= 4.0 and float(c) <= before - 2.0]
    if not near:
        return start
    return round(min(near, key=lambda c: abs(c - start)) + 0.05, 2)


def _chat_window(chat: ChatSignal, t: float, pre: float, total: float,
                 prefs: SelectionPrefs) -> tuple[float, float, float]:
    """Janela (inicio, fim, fim da reacao do chat) de um lance apontado pelo chat em `t`."""
    on, calm = chat_span(chat, t)
    start = min(t - pre, on - CHAT_SETUP)
    end = max(t + 3.0, calm + CHAT_TAIL)
    if end - start > prefs.max_duration:
        start = max(start, min(on - 5.0, t - pre))
        end = min(end, start + prefs.max_duration)
    return max(0.0, round(start, 2)), min(total, round(end, 2)), min(total, calm + CHAT_TAIL)


def _mark_span(m: float, peaks: list[dict], chat: ChatSignal | None, total: float,
               prefs: SelectionPrefs) -> dict:
    """Janela de um momento marcado na live (tecla ou sugestao do chat aceita).

    Antes era fixa (40 s antes, 8 s depois): comecava 20 s antes do lance e cortava a reacao. Agora:
    - com o chat explodindo perto da tecla: do comeco da subida (menos a preparacao) ate o chat voltar ao normal;
    - com um pico de audio/movimento logo antes da tecla: de uns segundos antes dele ate depois da tecla;
    - sem nada perto, o pico mais proximo dentro do recorte (com aviso no motivo);
    - sem nenhum sinal: a janela fixa, marcada como "sem lance detectado"."""
    out = {"start": max(0.0, m - MARK_LOOKBACK), "end": min(total, m + MARK_AFTER), "peaks": [],
           "chat_end": None, "moved_to": None, "no_lance": False}
    near_chat = _chat_peak(chat, m - MARK_SEARCH_BEFORE, m + MARK_SEARCH_AFTER)
    # pico fraco (troca de plano, gente se mexendo) nao e lance: so conta pico claro
    peaks = [p for p in peaks if p["strength"] >= MARK_PEAK_MIN]
    inside = [p for p in peaks if m - MARK_SEARCH_BEFORE <= p["t"] <= m + 4.0]
    if near_chat is not None and near_chat[1] >= CHAT_SIGNIFICANT:
        a, b, calm = _chat_window(chat, near_chat[0], 10.0, total, prefs)
        # o lance veio antes da tecla: o corte nunca comeca depois de 10 s antes dela
        out.update(start=min(a, max(0.0, m - 10.0)), end=max(b, min(total, m + 4.0)), chat_end=calm)
        if out["end"] - out["start"] > prefs.max_duration:
            out["start"] = max(out["start"], out["end"] - prefs.max_duration)
        out["peaks"] = [p["t"] for p in peaks if out["start"] <= p["t"] <= out["end"]]
        return out
    if not inside:
        wide = [p for p in peaks if m - MARK_NEAR <= p["t"] <= m + MARK_SEARCH_AFTER]
        if wide:
            best = min(wide, key=lambda p: (abs(p["t"] - m), -p["strength"]))
            out["moved_to"] = best["t"]
            inside = [best]
    if inside:
        top = max(inside, key=lambda p: p["strength"])
        a = max(0.0, top["t"] - 10.0)
        b = min(total, max(top["t"] + MARK_AFTER, m + 4.0 if out["moved_to"] is None else top["t"] + MARK_AFTER))
        out.update(start=a, end=b, peaks=[p["t"] for p in inside])
        return out
    out["no_lance"] = True
    return out


# ----------------------------------------------------------------------------- cortes ja feitos na live
EXISTING_GAP = 3.0  # corte novo colado (ate 3 s) num corte ja feito e o mesmo lance continuando
MERGE_MIN_GAIN = 5.0  # so substitui o corte antigo se o novo pegar pelo menos 5 s a mais do lance


def _fit_ending(c: Candidate, old_end: float, sentences: list[tuple[float, float]],
                max_duration: float) -> tuple[float, float] | None:
    """Janela de ate `max_duration` que termina no fim de uma frase perto do fim do corte antigo (ate 6 s antes) e
    comeca no comeco de uma frase, o mais cedo possivel dentro da janela da IA. None se nao houver uma que ainda
    guarde pelo menos metade da janela da IA."""
    ends = [b for _, b in sentences if old_end - 6.0 <= b <= old_end + 0.1]
    best: tuple[float, float] | None = None
    for b in sorted(ends, reverse=True):
        hi = b + PAD_OUT
        starts = [a for a, _ in sentences if a >= c.start - 0.5 and hi - (a - PAD_IN) <= max_duration and a < b]
        if not starts:
            continue
        lo = max(0.0, min(starts) - PAD_IN)
        if best is None or lo < best[0] - 0.01:
            best = (lo, hi)
    if best is None:
        return None
    keep = min(best[1], c.end) - max(best[0], c.start)
    if keep < 0.5 * max(0.1, c.end - c.start):
        return None
    return _no_bleed(best[0], best[1], sentences)


QUALITY_TIE = 1.0  # diferenca de qualidade ate aqui e empate: fica o corte da parte (mais contexto)


def _wins(c: Candidate, e: dict, live_kind: str) -> bool:
    """Regra simetrica para dois cortes do mesmo lance vindos de videos diferentes da live: fica o de maior
    qualidade (nota sem o bonus de origem + bordas); no empate, o da parte (transcricao com mais contexto), e entre
    dois do mesmo tipo, o que ja existe. Assim o resultado nao depende da ordem em que os videos foram refeitos."""
    # comecar (e terminar) numa frase vem antes da nota: um corte que comeca em "porque muitas vezes a gente não
    # se comove" ganhava pela qualidade (61,2 x 56,1) de um que comecava em "A gente precisa desnaturalizar...",
    # e a ordem do "Refazer com IA" decidia qual ficava (claude-v3, ordem inversa)
    for mine, theirs in ((start_kind_ok(c.edge_kinds[0]), start_kind_ok(e.get("start_kind"))),
                         (end_kind_ok(c.edge_kinds[1]), end_kind_ok(e.get("end_kind")))):
        if mine is not None and theirs is not None and mine != theirs:
            return mine
    qc, qe = quality(c), float(e.get("quality") or 0.0)
    if qc > qe + QUALITY_TIE:
        return True
    if qc < qe - QUALITY_TIE:
        return False
    return live_kind == "segment" and e.get("kind") == "mark"


def _keep_old_ending(c: Candidate, e0: float, e1: float, edges: Edges) -> bool:
    """Ajusta `c` para terminar no fecho do corte antigo [e0, e1] (o ultimo fim de frase ate o fim dele),
    comecando num comeco de frase: com o contexto do candidato se couber, senao o comeco que caiba nos 59 s.
    False (sem mexer em `c`) se nao houver janela assim."""
    ends = [x for x in edges.ends if x.ok and e1 - 8.0 <= x.t <= e1 + 0.1 and x.t > c.end - 0.5]
    if not ends:
        return False
    t_end = max(x.t for x in ends)
    cs, ce = c.core
    ce = max(t_end, ce) if ce is not None else t_end
    desired = (c.start, max(c.end, e1))
    for core in ((cs, ce), (None, ce)):
        res, _ = edges.fit_window(desired, core, peaks=c.peaks)
        if res is not None and res.end >= t_end:
            _set_fit(c, res, desired, " (fecho do corte antigo)")
            c.core = (core[0], ce)
            c.trail.append(f"janela levada até o fecho do corte antigo ({fmt_ts(t_end)})")
            return True
    return False


MARK_NEED_BEFORE, MARK_NEED_AFTER = 5.0, 2.0  # o momento marcado: tecla -5 s .. tecla +2 s


def _mark_need(t: float, a: float, b: float) -> tuple[float, float]:
    """Trecho que nenhum corte pode tirar de uma marca do operador: tecla -5 s .. +2 s (ou a janela, se menor).
    Tecla fora da janela (a IA escolheu o lance antes da tecla, como a marca "Bug" da r3 do GTA 6: corte termina
    16 s antes da tecla): o trecho protegido e a janela inteira do corte da marca. Antes o trecho saia invertido
    (inicio > fim) e qualquer candidato passava por "contem o momento marcado"."""
    lo, hi = max(a, t - MARK_NEED_BEFORE), min(b, t + MARK_NEED_AFTER)
    return (lo, hi) if lo < hi else (a, b)


def _against_existing(c: Candidate, existing: list[dict], prefs: SelectionPrefs, total: float,
                      sentences: list[tuple[float, float]] | None = None, *, live_kind: str = "",
                      edges: Edges | None = None) -> str:
    """Marca do operador (F8 ou rotulo) e intencao humana: sempre fica um corte ativo com o momento marcado. Uma
    marca nova so sai (ou perde o momento) se um corte que existe ja tem o momento marcado inteiro."""
    if c.source != "marca" or c.anchor is None:
        return _against_existing_raw(c, existing, prefs, total, sentences, live_kind=live_kind, edges=edges)
    saved = (c.start, c.end, list(c.replaces), c.whole, c.fate, list(c.trail), c.edge_pts, c.edge_kinds, c.core,
             dict(c.signals))
    need = _mark_need(float(c.anchor), c.start, c.end)
    verdict = _against_existing_raw(c, existing, prefs, total, sentences, live_kind=live_kind, edges=edges)
    if verdict != "drop" and c.start <= need[0] + 0.05 and c.end >= need[1] - 0.05:
        return verdict
    if verdict == "drop" and any(float(e["start"]) <= need[0] + 0.05 and float(e["end"]) >= need[1] - 0.05
                                 for e in existing):
        return verdict  # outro corte da live ja tem o momento marcado inteiro
    (c.start, c.end, c.replaces, c.whole, c.fate, c.trail, c.edge_pts, c.edge_kinds, c.core, c.signals) = saved
    c.trail.append("marca do operador: fica com o próprio corte (nenhum corte da live tem o momento marcado inteiro)")
    return "ok"


def _against_existing_raw(c: Candidate, existing: list[dict], prefs: SelectionPrefs, total: float,
                          sentences: list[tuple[float, float]] | None = None, *, live_kind: str = "",
                          edges: Edges | None = None) -> str:
    """Confronta o candidato com os cortes que outros videos da mesma live ja fizeram ({id, start, end,
    replaceable}, em segundos deste video). Devolve "ok", "drop" (ja cortado) ou "merged" (o candidato virou o
    lance inteiro e substitui o corte antigo, em `c.replaces`).

    Antes, o melhor lance da live saiu partido em dois cortes vizinhos (um sem a reacao, outro sem a causa) e a
    sugestao mais forte do chat foi descartada por cair colada no primeiro.

    Com a qualidade do corte que existe (`quality`, gravada pela selecao que o fez), dois cortes do mesmo lance
    (sobreposicao de mais da metade do menor) sao comparados pela regra simetrica de `_wins`: antes a marca ganhava
    sempre (+15 de bonus e "forte" por origem) e o candidato dentro de um corte existente saia qualquer que fosse a
    qualidade, entao "Refazer com IA" dava resultados diferentes conforme a ordem dos videos."""
    for e in sorted(existing, key=lambda e: e["start"]):
        e0, e1 = float(e["start"]), float(e["end"])
        inter = min(c.end, e1) - max(c.start, e0)
        if inter < -EXISTING_GAP:
            continue
        if e.get("mark_t") is not None:
            # corte de uma marca do operador: so e trocado por um corte que tem o momento marcado inteiro
            need = _mark_need(float(e["mark_t"]), e0, e1)
            if not (c.start <= need[0] + 0.05 and c.end >= need[1] - 0.05):
                if inter <= 0:
                    continue  # vizinho: nao junta com a marca (a junção a trocaria sem o momento marcado)
                if c.start >= e0 - 2.0 and c.end <= e1 + 2.0:
                    return "drop"  # ja esta no corte da marca
                before = (round(c.start, 2), round(c.end, 2))
                lo, hi = (e1, None) if c.start >= e0 else (None, e0)
                want = (e1, c.end) if c.start >= e0 else (c.start, e0)
                if edges is not None:
                    res, _ = edges.fit_window(want, (None, None), lo=lo, hi=hi,
                                              peaks=[p for p in c.peaks if want[0] <= p <= want[1]])
                    if res is None or res.start < e1 - 0.05 and res.end > e0 + 0.05:
                        c.fate = f"o corte {e.get('id')} é de uma marca do operador e este não tem o momento marcado"
                        return "drop"
                    _set_fit(c, res, want, " (fora do corte da marca)")
                    c.core = (None, None)
                else:
                    c.start, c.end = round(want[0], 2), round(want[1], 2)
                if c.duration < prefs.min_duration - 0.05:
                    c.fate = f"o corte {e.get('id')} é de uma marca do operador; fora dela sobra pouco"
                    return "drop"
                c.signals["aparado_por"] = int(e["id"])
                c.signals["janela_antes_do_aparo"] = list(before)
                c.trail.append(f"fora do corte {e.get('id')} (marca do operador, que este não contém)")
                continue
            if e.get("label"):
                c.label = c.label or str(e["label"])
        symmetric = e.get("quality") is not None
        same = inter > 0.5 * min(c.duration, e1 - e0)
        if symmetric and same:
            def lost(why: str = "") -> str:
                c.fate = why or (f"o corte {e.get('id')} da live já tem este lance com qualidade igual ou maior "
                                 f"({quality(c):.1f} vs {float(e['quality']):.1f})")
                return "drop"

            if not e.get("replaceable"):
                return lost()
            if edges is not None and e1 - c.end > EXISTING_GAP + 2.0:
                # o corte antigo vai alem do novo: o fim dele e o fecho do lance. Antes o candidato trocava o antigo
                # com a propria janela e perdia o fecho (corte 10 da claude-v3 trocou o 9 e terminou em "Isso faz
                # tempo, tá?", sem "Tanto é que o nome disso é efeito Streisand... absolutamente mais."). Agora a
                # janela vai ate o fecho do antigo, comecando numa frase; se nao couber, fica o corte antigo.
                if not _keep_old_ending(c, e0, e1, edges):
                    return lost(f"o corte {e.get('id')} da live termina no fecho do lance, que não cabe neste corte "
                                f"com começo e fim de frase")
            if (edges is not None and c.end - e1 > EXISTING_GAP + 2.0 and start_kind_ok(c.edge_kinds[0])
                    and end_kind_ok(c.edge_kinds[1])):
                # o novo vai alem do antigo e comeca e termina numa frase: o fecho do lance esta nele, e o antigo
                # (refeito antes) nao tem como crescer ate ele. E o espelho do caso acima: qualquer que seja a ordem
                # do "Refazer com IA", fica a janela que chega ao fecho
                c.trail.append(f"tem o fecho do lance, que o corte {e.get('id')} não tem")
            elif not _wins(c, e, live_kind):
                return lost()
            # o mesmo lance com bordas melhores: o candidato fica com a propria janela (ja ajustada) e troca o antigo
            c.replaces.append(int(e["id"]))
            if not (c.start <= e0 + 1.0 and c.end >= e1 - 1.0):
                c.whole = False
            continue
        else:
            if c.start >= e0 - 2.0 and c.end <= e1 + 2.0:
                return "drop"  # ja esta inteiro no corte que existe
            if symmetric:
                # lance vizinho: a marca so força a juncao quando o instante dela ainda nao esta no corte antigo
                anchor_out = c.anchor is not None and not e0 - 1.0 <= c.anchor <= e1 + 1.0
                strong = (c.signals.get("chat_excesso", 0) >= CHAT_SIGNIFICANT
                          or (c.source in FORCED_SOURCES and anchor_out) or _wins(c, e, live_kind))
            else:
                strong = (c.signals.get("chat_excesso", 0) >= CHAT_SIGNIFICANT or c.source in FORCED_SOURCES
                          or c.score >= float(e.get("score") or 0))
        if e.get("replaceable") and strong:
            lo, hi = max(0.0, min(c.start, e0)), min(total, max(c.end, e1))
            if hi - lo > prefs.max_duration:
                if c.source == "ia":
                    # a IA escolheu as bordas lendo a fala (o comeco tem o contexto, o fim a conclusao): juntar o
                    # corte antigo e cortar o comeco para caber tirava quem e "ela" do efeito Streisand
                    lo, hi = c.start, c.end
                    alt = (_fit_ending(c, e1, sentences, prefs.max_duration)
                           if sentences and e1 - c.end > EXISTING_GAP + 2.0 else None)
                    if alt is not None:
                        # ...mas a janela da IA (presa aos 59 s) perdia o fim do corte antigo, onde o lance fecha:
                        # o corte 10 trocou o 9 e terminou em "Isso faz tempo, tá?", sem a definicao do efeito
                        # Streisand. Fica a janela que termina com o corte antigo e comeca numa frase inteira.
                        lo, hi = alt
                else:
                    # o lance inteiro nao cabe: fica a parte do candidato (o desfecho e a reacao, se ele vem depois)
                    lo, hi = (hi - prefs.max_duration, hi) if c.end >= e1 else (lo, lo + prefs.max_duration)
            covered = max(0.0, min(hi, e1) - max(lo, e0)) / max(0.1, e1 - e0)
            gain = max(0.0, e0 - lo) + max(0.0, hi - e1)
            if covered >= 0.5 and gain < MERGE_MIN_GAIN and inter > 0:
                return "drop"  # praticamente o mesmo corte: nao troca um corte pronto por outro igual
            if covered >= 0.5:
                c.start, c.end = round(lo, 2), round(hi, 2)
                c.replaces.append(int(e["id"]))
                if not (c.start <= e0 + 1.0 and c.end >= e1 - 1.0):
                    c.whole = False
                continue
        if inter > 0.5 * min(c.duration, e1 - e0):
            return "drop"
        if inter > 0:
            # sobra um pedaco fora do corte que existe: so fica se tiver a duracao minima. A janela de antes fica
            # registrada: se o corte que limitou este for trocado depois, o trecho entre os dois pode ter sumido
            c.signals.setdefault("aparado_por", int(e["id"]) if e.get("id") is not None else None)
            c.signals.setdefault("janela_antes_do_aparo", [round(c.start, 2), round(c.end, 2)])
            if c.start < e0:
                c.end = round(e0, 2)
            else:
                c.start = round(e1, 2)
            if c.duration < prefs.min_duration - 0.05:
                return "drop"
    return "merged" if c.replaces else "ok"


def _signal_stats(sig: Signals, curve: np.ndarray, start: float, end: float) -> dict:
    a, b = int(start * sig.rate), max(int(start * sig.rate) + 1, int(end * sig.rate))
    seg = curve[a:b]
    return {
        "pico": round(float(seg.max()) if len(seg) else 0.0, 2),
        "media": round(float(seg.mean()) if len(seg) else 0.0, 2),
        "movimento": round(float(sig.motion[a:b].mean()) if b > a else 0.0, 2),
        "volume_db": round(float(sig.rms_db[a:b].mean()) if b > a else -90.0, 1),
    }


def _peak_cause(p: dict) -> str:
    chat = p.get("chat") or {}
    if not chat or chat.get("chat_excesso", 0) < CHAT_SIGNIFICANT:
        return "áudio alto e/ou muito movimento"
    extra = []
    if chat.get("chat_risadas", 0) >= 0.2:
        extra.append(f"{round(chat['chat_risadas'] * 100)}% das mensagens com risada")
    if chat.get("chat_hype", 0) >= 0.2:
        extra.append(f"{round(chat['chat_hype'] * 100)}% com espanto/hype")
    detail = f" ({', '.join(extra)})" if extra else ""
    return f"chat explodiu: {chat.get('chat_msgs_10s', 0)} mensagens em 10 s{detail}"


HOOK_RULES = (
    "até 7 palavras e 40 caracteres; diga o que está em jogo, o que quem não viu a live não sabe pela fala "
    "(ex.: “Sozinho contra 4 com 1 de HP”, “Ela tentou esconder a própria casa”), descrevendo fielmente o que "
    "acontece; crie vontade de ver até o fim: não entregue a resposta nem o desfecho e não prometa o que o trecho "
    "não entrega; números em algarismos (“1v4”, “1 de HP”, “3 kills”); sem emoji; escreva com suas palavras: a "
    "legenda já mostra a fala, então não copie nenhuma frase do trecho e não repita a primeira fala do trecho; "
    "nunca use rótulos genéricos como “momento engraçado”, “momento épico”, “olha isso”, “olha só”, "
    "“que jogada”, “vejam isso”, “assista até o final” ou “você não vai acreditar”; nunca cite um xingamento "
    "sobre outra pessoa"
)

# Contexto comum aos pedidos de selecao e de texto. A live pode ser de jogo, conversa, react, podcast, noticia ou
# painel: os prompts presos em "games" faziam a IA baixar a nota de um bom trecho de painel e escrever no motivo
# "nao e conteudo de game" (avaliacao com a CNN Brasil).
EDITOR_BRIEF = (
    "Você é editor de um canal brasileiro de cortes de lives. A live pode ser de jogo, conversa, react, podcast, "
    "entrevista, notícia ou painel; todos esses formatos rendem bons cortes, e o que conta é o trecho funcionar "
    "sozinho para quem não viu a live, em Shorts, Reels e TikTok.\n"
    "A transcrição é automática e erra nomes e termos: escreva-os na forma correta quando tiver certeza (o chat "
    "costuma escrever o nome certo; “efeito Streisand”, “Linha Internacional de Data”) e, na dúvida, não cite o "
    "nome. Não presuma gênero nem cargo de quem fala: use nome ou cargo só se forem ditos no trecho; sem isso, "
    "escreva sem marcar gênero (“quem fala”, “no painel”)."
)


# Briefing por jogo (playbook GTA 6, 5B item 2): vai na linha de contexto da live, que entra na selecao, na revisao
# dos cortes dos sinais e na escrita dos textos. Os vetos tambem valem no codigo (GAME_VETOS): corte vetado nao sai.
GAME_BRIEFS: dict[str, str] = {
    "GTA VI": (
        "Briefing do GTA 6 (o público quer a reação do streamer, não o jogo sozinho).\n"
        "Momentos mais fortes, nesta ordem (o que mais viralizou na 1ª semana do lançamento):\n"
        "1. o streamer PARA a gameplay para desabafar ou dar uma opinião forte sobre o jogo ou o chat (o que não "
        "gostou, o que achou incrível, bronca no chat);\n"
        "2. acidente, bug, física absurda ou fuga da polícia que dá errado, com reação (a expectativa, a falha e a "
        "reação);\n"
        "3. aparição ou easter egg com reação: personagem de outro GTA, sósia do streamer, o Brasil ou o próprio "
        "streamer dentro do jogo (música brasileira no rádio, memes BR na rede social do jogo, alguém parecido na "
        "TV); TV ou rádio do jogo só vale com o streamer reagindo por cima;\n"
        "4. fail no último segundo: missão perdida ou plano que dá errado bem no fim (com a construção curta antes);\n"
        "5. perrengue fora do jogo: perdeu o save, desligou o console sem querer, quebrou o setup;\n"
        "6. primeira vez de algo (primeiro carro roubado, primeira perseguição, abrir o mapa, primeira missão);\n"
        "7. expectativa vs realidade: o streamer tenta recriar uma cena do trailer ou compara com o trailer;\n"
        "8. reação forte ao gráfico, ao realismo ou a um detalhe do jogo;\n"
        "9. fail ou comentário engraçado do streamer.\n"
        "VETOS (o trecho nunca vira corte):\n"
        "- cutscene ou diálogo da história sem reação do streamer;\n"
        "- final ou revelação da história (spoiler);\n"
        "- TV ou rádio do jogo por mais de 10 s sem reação do streamer;\n"
        "- nudez ou strip club;\n"
        "- matança de NPC ou violência gratuita como atração do corte;\n"
        "- tiro, sangue ou morte nos primeiros 7 s do corte (abra pela fala ou pela reação).\n"
        "Duração ideal de 20 a 35 s. O corte começa no meio do momento, no máximo 1 a 2 s antes do pico, sem "
        "preparação, e termina logo depois do fecho da reação. Desabafo ou opinião pode passar de 35 s até o máximo "
        "do projeto, para a fala ter começo e conclusão. Título e gancho nunca contam a história nem o final.\n"
        "Nem tudo na live é o jogo: quando o lance é conversa, chat ou assunto de fora do jogo, não escreva “no GTA "
        "6” como se tivesse acontecido no jogo (escreva “na live de GTA 6”) e não diga que algo aparece no mapa ou "
        "no jogo se a fala não mostrar isso.\n"
        "Gancho (hook_text) neste jogo: FRASE (complemento), a frase com até 40 caracteres e, entre parênteses no "
        "fim, um complemento de até 28 caracteres que dá o contexto, como nos cortes de GTA 6 mais vistos: "
        "“Nem tudo é como na propaganda (caiu no bait do trailer)”, “Viu o mapa pela primeira vez (e não esperava "
        "esse tamanho)”, “Desabafo sobre o GTA 6 (fizeram de novo)”."
    ),
}
# jogos cujo gancho pode ter a 2a linha menor entre parenteses (o perfil do jogo liga `sub_line` no render)
HOOK_SUB_GAMES = frozenset({"GTA VI"})
HOOK_PAREN_MAX_CHARS = 30  # com os parenteses (media/captions.HOOK_PAREN_MAX)
# codigo do veto -> o que ele quer dizer (a IA devolve o codigo no campo "veto"; vazio = sem veto)
GAME_VETOS: dict[str, dict[str, str]] = {
    "GTA VI": {
        "cutscene": "cutscene ou diálogo da história sem reação do streamer",
        "spoiler": "final ou revelação da história (spoiler)",
        "tv_radio": "TV ou rádio do jogo por mais de 10 s sem reação",
        "nudez": "nudez ou strip club",
        "violencia_gratuita": "matança de NPC ou violência gratuita como atração",
        "violencia_inicio": "tiro, sangue ou morte nos primeiros 7 s do corte",
    },
}
# vetos que dizem respeito so a janela proposta (outra janela do mesmo lance pode abrir pela reacao)
WINDOW_VETOS = frozenset({"violencia_inicio"})
GAME_IDEAL_DURATION: dict[str, tuple[float, float]] = {"GTA VI": (20.0, 35.0)}


def ideal_duration(game: str, prefs: SelectionPrefs | None = None,
                   duration_hints: dict[str, dict] | None = None) -> tuple[float, float] | None:
    """Faixa ideal de duracao do jogo (GTA VI: 20 a 35 s), ou None. O perfil do jogo pode trazer a faixa
    ("duration": {"ideal_min", "ideal_max"}); o fim da faixa nunca passa da duracao maxima do perfil nem do projeto,
    e o comeco nunca fica abaixo da minima."""
    base = GAME_IDEAL_DURATION.get(_game_key(game))
    if not base:
        return None
    lo, hi = base
    maxes: list[float] = []
    mins: list[float] = []
    for vals in (duration_hints or {}).values():
        dur = vals.get("duration") if isinstance(vals, dict) else None
        if not isinstance(dur, dict):
            continue
        try:
            if dur.get("ideal_min") is not None:
                lo = float(dur["ideal_min"])
            if dur.get("ideal_max") is not None:
                hi = float(dur["ideal_max"])
            if dur.get("max") is not None:
                maxes.append(float(dur["max"]))
            if dur.get("min") is not None:
                mins.append(float(dur["min"]))
        except (TypeError, ValueError):
            continue
    if maxes:
        hi = min(hi, max(maxes))
    if mins:
        lo = max(lo, min(mins))
    if prefs is not None:
        hi = min(hi, float(prefs.max_duration))
        lo = max(lo, float(prefs.min_duration))
    if hi < lo or hi <= 0:
        return None
    return lo, hi


def _game_key(game: str) -> str:
    return games_mod.canonical(game) if game else ""


def game_vetos(game: str) -> dict[str, str]:
    """Vetos do jogo ({codigo: descricao}); vazio para jogos sem briefing."""
    return GAME_VETOS.get(_game_key(game), {})


def _veto_rule(game: str) -> str:
    vetos = game_vetos(game)
    if not vetos:
        return ""
    codes = "; ".join(f"“{k}” = {v}" for k, v in vetos.items())
    return ("veto: vazio quando o trecho pode virar corte; se ele cair num VETO do briefing do jogo, o código do "
            f"veto ({codes})")


def _with_veto(schema: dict, game: str, path: tuple[str, ...]) -> dict:
    """Copia do schema com o campo obrigatorio "veto" nos itens (so para jogos com vetos)."""
    vetos = game_vetos(game)
    if not vetos:
        return schema
    out = copy.deepcopy(schema)
    item = out
    for key in path:
        item = item[key]
    item["properties"]["veto"] = {"type": "string", "enum": ["", *vetos]}
    item["required"] = [*item["required"], "veto"]
    return out


def _row_veto(row: dict, game: str) -> str:
    code = str(row.get("veto") or "").strip()
    return code if code in game_vetos(game) else ""


def hook_sub(game: str) -> bool:
    """O gancho deste jogo aceita o formato "FRASE (complemento)"."""
    return _game_key(game) in HOOK_SUB_GAMES


def _hook_cap(hook: str, sub: bool) -> str:
    return hook[:HOOK_MAX_CHARS + 1 + HOOK_PAREN_MAX_CHARS] if sub else hook[:60]


def _live_line(game: str) -> str:
    if game:
        brief = GAME_BRIEFS.get(_game_key(game), "")
        return f"Jogo da live: {game}" + (f"\n{brief}" if brief else "")
    return "Jogo da live: nenhum identificado (live de conversa, react, notícia, painel ou outro formato)"


def _line_span(c: dict, segments: list[dict], shown: set[int]) -> tuple[float, float] | None:
    """Trecho pelas linhas citadas (first_line/last_line), se forem linhas mostradas nesta janela."""
    try:
        a, b = int(c["first_line"]), int(c["last_line"])
    except (KeyError, TypeError, ValueError):
        return None
    if a not in shown or b not in shown or b < a:
        return None
    return float(segments[a]["start"]), float(segments[b]["end"])


def _line_time(value, segments: list[dict], shown: set[int], edge: str) -> float | None:
    """Inicio ou fim de uma linha citada pela IA (context_line/payoff_line), se for uma linha mostrada."""
    try:
        i = int(value)
    except (TypeError, ValueError):
        return None
    if i < 0 or i not in shown or i >= len(segments):
        return None
    return float(segments[i][edge])


def resolve_span(c: dict, segments: list[dict], shown: set[int], total: float) -> tuple[tuple[float, float] | None, bool]:
    """(trecho, corrigido). Ideia do AutoClip (github.com/artbyjazi/autoclip, MIT): modelo de linguagem erra conta,
    mas copia um numero que ve. As linhas citadas mandam; os segundos so valem quando concordam com elas e apenas
    alargam o trecho (lance sem fala antes ou depois). Sem linhas validas, ficam os segundos."""
    span = None
    try:
        s0, s1 = float(c["start"]), float(c["end"])
        if 0 <= s0 < s1 <= total + 2:
            span = (s0, min(total, s1))
    except (KeyError, TypeError, ValueError):
        pass
    lines = _line_span(c, segments, shown)
    if lines is None:
        return span, False
    if span and span[0] <= lines[0] + 1.0 and span[1] >= lines[1] - 1.0 and \
            (span[1] - span[0]) - (lines[1] - lines[0]) <= 20.0:
        return span, False
    return (lines[0], min(total, lines[1])), "start" in c or "end" in c  # os segundos dados foram descartados


def _viewer_note(views: int, clips: int) -> str:
    who = "1 espectador clipou" if clips == 1 else f"{clips} espectadores cliparam"
    return f"{who} este momento na Twitch ({views} visualizaç{'ão' if views == 1 else 'ões'})"


def _llm_candidates(tr: Transcript, peaks: list[dict], prefs: SelectionPrefs, game: str, total: float,
                    want: int, *, muted: list[tuple[float, float]] | None = None,
                    viewer: list[dict] | None = None, stats: dict | None = None,
                    labels: list[tuple[float, str]] | None = None,
                    live_offset: float | None = None,
                    duration_hints: dict[str, dict] | None = None) -> list[Candidate]:
    out: list[Candidate] = []
    proposals = stats.setdefault("propostas_ia", []) if stats is not None else []
    window, overlap = 600.0, 45.0
    t = 0.0
    kinds = "\n".join(f"- {k}: {v}" for k, v in MOMENT_KINDS.items())
    system = (
        f"{EDITOR_BRIEF}\n\n"
        "Você escolhe os trechos da live que viram cortes. Um bom corte:\n"
        "- tem começo, desenvolvimento e conclusão, com a preparação que dá sentido à jogada, à piada ou à fala "
        "(a pergunta que foi respondida, quem é a pessoa de quem se fala);\n"
        "- começa no início de uma frase e termina no fim de uma frase, logo depois da reação ou da conclusão, "
        "antes de passar para outro assunto;\n"
        "- não começa em saudação ou aviso do canal (“fala galera”, “boa noite chat”, “se inscreve”);\n"
        "- quando o streamer pede o corte em voz alta (“clipa isso”, “clip that”), mostra o que veio antes do "
        "pedido e termina antes dele;\n"
        "- não usa trechos sem som e não inventa nada que não esteja na transcrição ou nos sinais;\n"
        "- quem não viu a live entende de quem e do que se fala desde a primeira frase: não comece em “ela”, "
        "“isso”, “nessa” sem a frase que diz quem ou o quê;\n"
        "- pergunta entra com a resposta; se a resposta não couber, não proponha o trecho.\n"
        "Encerramentos, agradecimentos, avisos e falas soltas no meio de um assunto não são cortes.\n\n"
        "context_line: a linha que apresenta o assunto ou a pessoa de quem se fala (o corte nunca começa depois "
        "dela). payoff_line: a linha do fecho (conclusão, desfecho ou reação; o corte nunca termina antes dela). Do "
        "começo de context_line ao fim de payoff_line tem de caber na duração máxima: escolha a última linha que "
        "ainda apresenta o assunto e o primeiro fecho completo.\n\n"
        "score (0 a 100): quanto o trecho prende quem não viu a live, comparado aos outros trechos desta live. O "
        "formato da live não muda a nota.\n"
        "reason: uma frase com o que acontece no trecho e por que ele se sustenta sozinho, citando só o que está "
        "entre first_line e last_line; não comente o formato da live nem a nota.\n"
        f"hook_text (texto do gancho na tela): {HOOK_RULES}.\n"
        "Responda em português do Brasil."
    )
    while t < total:
        t_end = min(total, t + window)
        shown = {i for i, s in enumerate(tr.segments) if s["end"] > t and s["start"] < t_end}
        lines = [f"L{i} [{fmt_ts(s['start'])} → {fmt_ts(s['end'])}] {s['text']}"
                 for i, s in enumerate(tr.segments) if i in shown]
        local_peaks = [p for p in peaks if t <= p["t"] <= t_end]
        local_viewer = [v for v in (viewer or []) if v["end"] > t and v["start"] < t_end]
        viewer_txt = ("Momentos que os espectadores cliparam na Twitch (forte sinal de que o momento é bom; o lance "
                      "fica dentro do trecho do clipe):\n"
                      + "\n".join(f"- {fmt_ts(v['start'])} a {fmt_ts(v['end'])}: {_viewer_note(v['views'], v['clips'])}"
                                  for v in local_viewer) + "\n\n") if local_viewer else ""
        local_labels = [(m, lab) for m, lab in (labels or []) if t <= m <= t_end and lab]
        labels_txt = ("Momentos marcados durante a live por quem corta, com o rótulo que ele deu (dica do assunto; "
                      "use só se a transcrição confirmar):\n"
                      + "\n".join(f"- {fmt_ts(m)}: “{lab}”" for m, lab in local_labels) + "\n\n") if local_labels else ""
        if not lines and not local_peaks:
            t += window - overlap
            continue
        n_here = max(2, round(want * (t_end - t) / max(total, 1)) + 1)
        peaks_txt = "\n".join(f"- {fmt_ts(p['t'])} (força {p['strength']:.2f}: {_peak_cause(p)})"
                              for p in local_peaks) or "- nenhum pico forte neste intervalo"
        local_muted = [(a, b) for a, b in (muted or []) if b > t and a < t_end]
        muted_txt = ("Trechos sem som (mutados pela plataforma; não use nem atravesse): "
                     + ", ".join(f"{fmt_ts(a)} a {fmt_ts(b)}" for a, b in local_muted) + "\n\n") if local_muted else ""
        ideal = ideal_duration(game, prefs, duration_hints)
        ideal_txt = (f"Duração ideal neste jogo: de {ideal[0]:.0f} a {ideal[1]:.0f} segundos (o máximo de "
                     f"{prefs.max_duration:.0f} s é só para um lance cuja reação ainda não acabou). O trecho começa "
                     "no máximo 1 a 2 s antes do lance, sem preparação, e termina logo depois do fecho da reação; "
                     f"passe de {ideal[1]:.0f} s só quando o lance e a reação não cabem em menos ou quando é um "
                     "desabafo ou opinião que precisa da conclusão.\n"
                     if ideal else "")
        veto_txt = (f"Para cada trecho informe também o {_veto_rule(game)}. Trecho vetado não vira corte.\n"
                    if game_vetos(game) else "")
        user = (
            f"{_live_line(game)}\n"
            f"Intervalo analisado: {fmt_ts(t)} a {fmt_ts(t_end)} (o vídeo tem {fmt_ts(total)}).\n"
            f"Duração de cada corte: entre {prefs.min_duration:.0f} e {prefs.max_duration:.0f} segundos.\n"
            + ideal_txt + veto_txt +
            f"Tipos de momento prioritários: {', '.join(prefs.priorities) or 'sem preferência'}.\n"
            f"Temas prioritários: {prefs.themes or 'sem preferência'}.\n"
            f"Assuntos ou palavras a evitar: {', '.join(prefs.avoid_words) or 'nenhum'}.\n\n"
            f"Tipos possíveis (campo kind):\n{kinds}\n\n"
            f"Picos detectados por áudio e movimento (podem indicar um lance ou uma reação sem fala):\n{peaks_txt}\n\n"
            + muted_txt + viewer_txt + labels_txt +
            "Transcrição: número da linha (L), tempo (minuto:segundo) e fala:\n"
            + ("\n".join(lines) or "(sem fala neste intervalo)") + "\n\n"
            f"Escolha até {n_here} trechos. Para cada um informe first_line e last_line (os números L da primeira e "
            "da última fala do trecho, copiados da transcrição; sem fala no trecho, use a linha mais próxima), "
            "context_line e payoff_line (números L entre first_line e last_line, como descrito nas instruções; "
            "-1 se não houver fala), "
            "start e end em SEGUNDOS desde o início do vídeo (podem ir além das falas para incluir um lance sem "
            "fala), kind, title (título curto e fiel), hook_text (para aparecer na tela nos primeiros segundos, seguindo "
            "as regras do gancho: até 7 palavras e 40 caracteres, com o que está em jogo; ou vazio), reason e score "
            "(como descrito nas instruções). Se nada for bom neste intervalo, devolva a lista vazia."
        )
        try:
            data = llm.complete_json(system, user, _with_veto(SCHEMA, game, ("properties", "clips", "items")),
                                     purpose="selecao_cortes", effort="medium")
        except llm.LLMError:
            raise
        for c in data.get("clips", []) or []:
            if not isinstance(c, dict):
                continue
            span, fixed = resolve_span(c, tr.segments, shown, total)
            if span is None:
                continue
            s0, s1 = span
            if s1 - s0 < 3:
                continue
            if fixed and stats is not None:
                stats["tempos_pela_linha"] = stats.get("tempos_pela_linha", 0) + 1
            kind = c.get("kind") if c.get("kind") in MOMENT_KINDS else "historia"
            s1 = min(total, s1)
            ctx_t = _line_time(c.get("context_line"), tr.segments, shown, "start")
            pay_t = _line_time(c.get("payoff_line"), tr.segments, shown, "end")
            if ctx_t is not None and not s0 - 30.0 <= ctx_t <= s1 - 1.0:
                ctx_t = None
            if pay_t is not None and not s0 + 1.0 <= pay_t <= s1 + 20.0:
                pay_t = None
            if ctx_t is not None and pay_t is not None and pay_t <= ctx_t:
                ctx_t = pay_t = None
            try:
                score = max(0.0, min(100.0, float(c.get("score", 50) or 50)))
            except (TypeError, ValueError):
                score = 50.0
            cand = Candidate(start=s0, end=s1, kind=kind, title=str(c.get("title", ""))[:120],
                             hook_text=_hook_cap(str(c.get("hook_text", "")), hook_sub(game)), reason=str(c.get("reason", ""))[:400],
                             score=score, source="ia", proposed=(s0, s1), ctx_t=ctx_t, pay_t=pay_t,
                             prop_id=len(proposals), ai_score=score)
            entry = {"id": cand.prop_id, "linhas": [c.get("first_line"), c.get("last_line")],
                     "linha_contexto": c.get("context_line"), "linha_fecho": c.get("payoff_line"),
                     "janela": [round(s0, 2), round(s1, 2)], "nota": score, "titulo": cand.title,
                     "motivo": cand.reason[:200], "corrigida_pela_linha": bool(fixed), "destino": ""}
            if live_offset is not None:
                entry["janela_live"] = [round(s0 + live_offset, 2), round(s1 + live_offset, 2)]
            proposals.append(entry)
            code = _row_veto(c, game)
            if code:
                # veto do briefing do jogo: o trecho nao vira corte, e (fora os vetos so da janela) nenhum outro
                # candidato que cubra o mesmo lance entra no lugar dele (_drop_game_vetoed)
                why = game_vetos(game)[code]
                entry["destino"] = f"vetado pelas regras do jogo: {why}"
                if stats is not None:
                    stats.setdefault("vetos_do_jogo", []).append(
                        {"janela": [round(s0, 2), round(s1, 2)], "veto": code, "motivo": why})
                continue
            out.append(cand)
        if t_end >= total:
            break
        t += window - overlap
    return out


def select_clips(tr: Transcript, sig: Signals, prefs: SelectionPrefs, *, game: str = "",
                 duration_hints: dict[str, dict] | None = None,
                 kind_bonus: dict[str, float] | None = None,
                 chat: ChatSignal | None = None,
                 marks: list[float] | None = None,
                 viewer_clips: list[dict] | None = None,
                 mark_labels: list[str] | None = None,
                 own: tuple[float, float] | None = None,
                 exclude: list[tuple[float, float]] | None = None,
                 hints: list[dict] | None = None,
                 existing: list[dict] | None = None,
                 mark_meta: list[dict] | None = None,
                 live_offset: float | None = None,
                 talk: bool = False,
                 live_kind: str = "") -> tuple[list[Candidate], dict]:
    """Devolve os cortes escolhidos (em ordem cronologica) e um resumo de como a selecao foi feita.

    Com o chat da live, os picos de mensagens (risadas, spam de emote) entram na curva junto com audio e
    movimento: muitos dos melhores cortes de live sao falas calmas que so o chat mostra que foram engracadas.
    O pedido falado do streamer ("clipa isso") vira candidato forcado; trechos mutados pela plataforma ficam de
    fora; o corte nao abre em saudacao e termina quando a reacao ao desfecho acaba. `marks` sao momentos marcados
    durante a gravacao da live (segundos deste video): cada um tambem vira candidato forcado. `viewer_clips` sao os
    clipes que o publico fez da VOD na Twitch ({start, end, views} em segundos deste video): clipes sobrepostos viram
    um momento so, que vira candidato e tem ate um terco das vagas reservado.

    Gravacao da live: `mark_labels` sao os rotulos das marcas (alinhados a `marks`), usados como dica de titulo e
    gancho; `own` e a parte do trecho que e dele (so ficam cortes com o centro ali, menos as marcas); `exclude` sao
    faixas ja cortadas a parte (momentos marcados); `hints` sao sugestoes do chat ao vivo ({t, score, label}), que
    entram como candidatas fortes sem forcar vaga. Os filtros de `own` e `exclude` vem antes da escolha (L07).

    `existing` sao os cortes que outros videos da mesma live ja fizeram ({id, start, end, score, replaceable}, em
    segundos deste video): um candidato que ja esta dentro de um deles sai; um lance mais forte colado num deles
    vira o lance inteiro e o substitui (`Candidate.replaces`), em vez de sair um corte com metade do lance.
    `mark_meta` (alinhado a `marks`): {source, live_t, note} de cada marca, para o motivo dizer a origem (tecla ou
    sugestao do chat) e o minuto da live; `live_offset` e o inicio deste video na live (minuto da live nos motivos).
    `talk`: live de conversa (sem jogo): pico sem fala vira reacao, nao jogada.
    `live_kind`: "segment" (parte) ou "mark" (momento marcado) quando o video e um pedaco da gravacao da live: no
    empate entre dois cortes do mesmo lance, fica o da parte (mais contexto), qualquer que seja a ordem.

    Toda janela final, de qualquer origem, passa pelo mesmo ajuste de bordas (bordas.Edges): comeca no inicio de
    uma frase com contexto, termina no fim de uma frase, cabe na duracao maxima e leva a resposta de uma pergunta;
    o que nao cabe e vetado. As propostas da IA e as decisoes sobre elas ficam em info["propostas_ia"], e a revisao
    dos cortes dos sinais em info["revisao"] (auditoria).
    """
    total = min(sig.duration, tr.duration or sig.duration) if tr.duration else sig.duration
    total = max(total, 1.0)
    # troca de camera de estudio nao e lance: o salto de movimento dela sai da curva
    lsig, multicam = lance_signals(sig)
    talk = bool(talk or multicam)
    base_curve = excitement_curve(lsig)
    curve = blend_curve(base_curve, chat)
    peaks = find_peaks(curve, sig.rate, min_gap_s=max(10.0, prefs.min_duration * 0.8),
                       limit=max(12, (prefs.max_clips + prefs.burst_clips) * 4))
    # pico dentro de trecho mutado: o som (e o comentario) sumiu ali, o momento nao se sustenta
    muted = muted_spans(sig)
    in_muted = [p for p in peaks if any(a <= p["t"] <= b for a, b in muted)]
    peaks = [p for p in peaks if p not in in_muted]
    # tela preta ou imagem congelada: nao e momento (e a volta da imagem parece um "pico de movimento")
    dead = dead_picture_spans(sig)
    peaks = [p for p in peaks if not any(a - 1.0 <= p["t"] <= b + 1.0 for a, b in dead)]
    dead_total = round(sum(b - a for a, b in dead), 1)
    silent_all = silent_fraction(sig, 0.0, total) >= 0.95 and bool(len(sig.rms_db))
    reanchored = 0
    if chat is not None:
        for p in peaks:
            p["chat"] = chat.at(p["t"])
        peaks, reanchored = reanchor_chat_peaks(peaks, base_curve, sig.rate, chat.lag,
                                                min_gap_s=max(10.0, prefs.min_duration * 0.8))
    strength = {p["t"]: p["strength"] for p in peaks}
    sentences = sentence_bounds(tr)
    commands = find_clip_commands(tr)
    info = {"picos": len(peaks), "ia": False, "provedor": "", "aviso": "", "chat": chat is not None,
            "comandos": len(commands), "trechos_mutados": len(muted), "picos_do_chat_realinhados": reanchored,
            "segundos_mutados": round(sum(b - a for a, b in muted), 1), "picos_mutados": len(in_muted)}
    cands: list[Candidate] = []
    viewer = [v for v in hot_spans([c for c in (viewer_clips or []) if 0 <= c["start"] < total])
              if v["end"] - v["start"] >= 3.0]
    info["clipes_espectadores"] = len(viewer_clips or [])
    info["momentos_espectadores"] = len(viewer)
    labels = list(mark_labels or [])
    labeled = sorted((float(x), str(labels[i]).strip() if i < len(labels) else "")
                     for i, x in enumerate(marks or []) if 0 <= float(x) <= total)

    resolved = llm.resolve()
    if resolved.provider != "none":
        try:
            cands += _llm_candidates(tr, peaks, prefs, game, total, prefs.max_clips, muted=muted, viewer=viewer,
                                     stats=info, labels=[(m, lab) for m, lab in labeled if lab],
                                     live_offset=live_offset, duration_hints=duration_hints)
            info.update(ia=True, provedor=f"{resolved.provider}:{resolved.model}")
        except llm.LLMError as exc:
            info["aviso"] = f"IA indisponível nesta execução ({exc}); seleção feita por sinais e heurísticas."
    else:
        info["aviso"] = "Nenhum provedor de IA configurado; seleção feita por sinais de áudio/vídeo e heurísticas."

    # candidatos por sinais: garantem cobertura de momentos sem fala
    for p in peaks:
        text_near = tr.text_between(p["t"] - 8, p["t"] + 6)
        kind = guess_kind(text_near, p["strength"], talk=talk)
        if (p.get("chat") or {}).get("chat_risadas", 0) >= 0.3 and kind in ("jogada", "historia", "reacao"):
            kind = "engracado"  # o chat rindo diz mais sobre o momento do que o volume do audio
        base = (duration_hints or {}).get(KIND_TO_PROFILE[kind]) or BASE_PROFILES[KIND_TO_PROFILE[kind]]
        pre, post = float(base.get("pre_roll", 5)), float(base.get("post_roll", 3))
        idx = min(len(base_curve) - 1, int(p["t"] * sig.rate)) if len(base_curve) else 0
        chat_hot = (p.get("chat") or {}).get("chat_excesso", 0) >= CHAT_SIGNIFICANT
        chat_only = chat_hot and (not len(base_curve) or base_curve[idx] < 0.3)
        a, b, chat_end = max(0.0, p["t"] - pre), min(total, p["t"] + post), None
        if chat_hot and chat is not None:
            # o chat explodiu: o corte vai do comeco do lance (o chat comecando a subir, menos a preparacao) ate o
            # chat voltar ao normal, em vez de uma janela fixa centrada no pico (que cortava a reacao). Pico do chat
            # realinhado a um pico de audio/movimento: a reacao medida e a do chat, e o pico realinhado fica dentro
            t_chat = float(p.get("chat_t", p["t"]))
            a, b, chat_end = _chat_window(chat, t_chat, pre + (10.0 if chat_only else 0.0), total, prefs)
            a = max(0.0, min(a, p["t"] - pre))
            b = min(total, max(b, p["t"] + post))
            if b - a > prefs.max_duration:
                a = max(a, b - prefs.max_duration)
            a = _scene_start(a, sig.cuts, min(p["t"], t_chat, b))
        cands.append(Candidate(start=a, end=b, kind=kind,
                               score=35 + 40 * min(1.0, p["strength"]), source="sinais", peaks=[p["t"]],
                               chat_only=chat_only, chat_end=chat_end, origin_t=float(p["t"])))
    # sem picos e sem IA: trechos de fala mais densos
    if not cands and sentences:
        step = max(prefs.min_duration, 20.0)
        t = 0.0
        while t < total:
            words = tr.words(t, t + step)
            if len(words) >= 12:
                cands.append(Candidate(start=t, end=min(total, t + step),
                                       kind=guess_kind(tr.text_between(t, t + step), 0.2),
                                       score=20 + min(30, len(words) / 2), source="fala"))
            t += step
    # pedido de corte falado: o momento e o que veio antes dele
    for cmd in commands:
        span = _command_span(cmd, sentences, prefs)
        if span is None:
            continue
        a, b = span
        inside = [p for p in peaks if a <= p["t"] <= b]
        top = max((p["strength"] for p in inside), default=0.0)
        cands.append(Candidate(start=a, end=b, kind=guess_kind(tr.text_between(a, b), top),
                               reason=_command_reason(cmd), score=60.0, source="comando",
                               peaks=[p["t"] for p in inside], anchor=float(cmd["t"])))
    command_spans = [(round(cmd["t"] - COMMAND_GAP, 2), round(cmd["end"] + 0.1, 2)) for cmd in commands]
    # momento marcado na gravacao: o lance veio logo antes da tecla (ou e a sugestao do chat aceita); a janela vai
    # do comeco do lance ao fim da reacao (_mark_span)
    meta_by_t: dict[float, dict] = {}
    for i, x in enumerate(marks or []):
        if mark_meta and i < len(mark_meta) and isinstance(mark_meta[i], dict):
            meta_by_t.setdefault(float(x), mark_meta[i])
    no_lance_marks = 0
    mark_lances: dict[float, list[float]] = {}  # instantes do lance de cada marca (picos da janela dela)
    for m, label in labeled:
        span = _mark_span(m, peaks, chat, total, prefs)
        a, b = span["start"], span["end"]
        inside = span["peaks"]
        mark_lances[m] = [float(t) for t in inside] or ([float(span["moved_to"])] if span["moved_to"] is not None
                                                         else [])
        top = max((strength.get(t, 0.0) for t in inside), default=0.0)
        meta = meta_by_t.get(m) or {}
        if span["moved_to"] is not None:
            # sem lance perto da tecla: o motor sugere o pico mais proximo e diz isso no motivo
            label_note = f" Nenhum lance logo antes da tecla; o corte usa o pico mais próximo ({_live_ts(span['moved_to'], live_offset)})."
        else:
            label_note = ""
        reason = _mark_reason(m, label, meta, live_offset) + label_note
        c = Candidate(start=a, end=b, kind=guess_kind(tr.text_between(a, b), top, talk=talk), reason=reason,
                      score=60.0, source="marca", peaks=list(inside), label=label, chat_end=span["chat_end"],
                      anchor=m)
        if span["no_lance"]:
            c.no_lance = True
            no_lance_marks += 1
            c.reason += " Nenhum lance detectado nesta janela (sem pico de chat, áudio ou movimento): confira antes de publicar."
        cands.append(c)
    info["marcas"] = len(marks or [])
    info["marcas_sem_lance"] = no_lance_marks
    # sugestao do chat ao vivo: o chat explodiu ali; disputa a vaga pela nota, com um empurrao
    for h in sorted((h for h in (hints or []) if 0 <= float(h.get("t", -1)) <= total), key=lambda h: float(h["t"])):
        m = float(h["t"])
        a, b, chat_end = max(0.0, m - HINT_BEFORE), min(total, m + HINT_AFTER), None
        near = _chat_peak(chat, m - 10.0, m + 20.0)
        if near is not None and near[1] >= CHAT_SIGNIFICANT:
            a, b, chat_end = _chat_window(chat, near[0], 10.0, total, prefs)
            a = min(a, max(0.0, m - 5.0))
        inside = [p for p in peaks if min(a, m - 10.0) <= p["t"] <= max(b, m + 6.0)]
        top = max((p["strength"] for p in inside), default=0.0)
        cands.append(Candidate(start=a, end=b, kind=guess_kind(tr.text_between(a, b), top, talk=talk),
                               reason=f"O chat ao vivo reagiu forte aqui ({_live_ts(m, live_offset)}).", score=60.0,
                               source=HINT_SOURCE, peaks=[p["t"] for p in inside],
                               label=str(h.get("label") or "").strip(), chat_end=chat_end, anchor=m, origin_t=m))
    info["sugestoes_do_chat"] = len(hints or [])
    # momento que o publico clipou na Twitch: o clipe ja contem o lance; com muitos clipes sobrepostos a uniao fica
    # longa, e entao vale o trecho do clipe mais visto
    for v in viewer:
        a, b = v["start"], min(total, v["end"])
        if b - a > prefs.max_duration + 15.0:
            a, b = v["top"][0], min(total, v["top"][1])
        inside = [p for p in peaks if a <= p["t"] <= b]
        top = max((p["strength"] for p in inside), default=0.0)
        cands.append(Candidate(start=a, end=b, kind=guess_kind(tr.text_between(a, b), top),
                               reason=_viewer_note(v["views"], v["clips"]) + ".",
                               score=heat_score(v["views"], v["clips"]), source=VIEWER_SOURCE,
                               peaks=[p["t"] for p in inside], signals={"espectadores": v["clips"],
                                                                         "visualizacoes": v["views"]}))

    cands = _drop_game_vetoed(cands, info)
    avoid = [w.strip().lower() for w in prefs.avoid_words if w.strip()]
    done: list[Candidate] = []
    dropped_avoid = dropped_muted = trimmed_muted = greetings = too_short = dropped_dead = trimmed_dead = 0
    dropped_cutscene = 0

    chat_median = max(1.0, float(np.median(chat.per10s))) if chat is not None and len(chat.per10s) else 1.0

    def fill_signals(c: Candidate) -> None:
        c.peaks = [p["t"] for p in peaks if c.start <= p["t"] <= c.end]
        keep = {k: c.signals[k] for k in ("espectadores", "visualizacoes", "sem_lance", "sem_som", "aparado_por",
                                                  "janela_antes_do_aparo") if k in c.signals}
        c.signals = {**_signal_stats(sig, curve, c.start, c.end), **keep}
        c.signals["palavras"] = len(tr.words(c.start, c.end))
        if chat is not None:
            inside = [p for p in peaks if c.start <= p["t"] <= c.end and p.get("chat")]
            best = max(inside, key=lambda p: p["chat"].get("chat_excesso", 0), default=None)
            if best is not None:
                c.signals.update(best["chat"])
            # o maior excesso do chat dentro do corte (o pico pode ter sido juntado a um pico de audio vizinho), sem
            # a cauda final: ali o chat ja pode estar subindo para o lance seguinte
            a, b = int(c.start * chat.rate), int(max(c.start + 1.0, c.end - CHAT_TAIL - 1.0) * chat.rate) + 1
            if b > a and len(chat.activity[a:b]):
                c.signals["chat_max"] = round(float(chat.activity[a:b].max()), 2)
                # quantas vezes o ritmo normal do chat (mensagens em 10 s no pico / mediana da live)
                c.signals["chat_ritmo"] = round(float(chat.per10s[a:b].max()) / chat_median, 1)

    # GTA VI: a janela que passa da faixa ideal (35 s) tenta perder o que vem antes do contexto e depois do fecho
    ideal = ideal_duration(game, prefs, duration_hints)
    edges = Edges(tr, total, prefs.min_duration, prefs.max_duration, energy=sig,
                  ideal_max=ideal[1] if ideal else None)
    blocked_all = muted + command_spans + dead
    edge_vetoes = 0
    ai_cands = [c for c in cands if c.prop_id is not None]
    for c in cands:
        desired0 = None
        if c.source == "comando":
            anchors = list(c.peaks)  # bordas ja definidas pelo pedido: o fim fica antes dele
        else:
            # Um pico logo depois do fim significa que o trecho pararia antes do desfecho: ele entra no corte.
            anchors = c.peaks or [p["t"] for p in peaks if c.start - 1 <= p["t"] <= c.end + 2.5]
            profile_key = KIND_TO_PROFILE.get(c.kind, "story")
            post = float(BASE_PROFILES[profile_key].get("post_roll", 3.0))
            out, t_pay = None, None
            if anchors and profile_key in REACTION_PROFILES and not c.chat_only:
                t_pay = _payoff(anchors, strength)
                # a IA pode ter escolhido um desfecho depois do pico (historia que continua): so mexe no fim
                # quando o pico esta na parte final do trecho proposto
                if c.source != "ia" or t_pay >= c.start + 0.6 * c.duration:
                    out = reaction_end(sig, t_pay)
            if out is not None:
                # termina na reacao ao desfecho, antes de o streamer seguir para outra coisa
                c.end = min(total, max(out, t_pay + 0.6))
            elif anchors and c.end < max(anchors) + post:
                c.end = min(total, max(anchors) + post)
            if c.chat_end is not None and c.end < c.chat_end:
                # o chat ainda estava reagindo (a mesa rindo, o streamer com a mao na cabeca): a reacao entra
                c.end = min(total, c.chat_end, c.start + prefs.max_duration)
            desired0 = (c.start, c.end)
            c.core = _core_of(c, anchors, t_pay if out is not None else None, total)
            c.start, c.end = snap(c.start, c.end, sentences, total, prefs, anchors)
            if out is not None:
                c.end = _reaction_speech(c.start, c.end, sentences, total, prefs)
            if out is not None and c.end < min(total, t_pay + 0.6):
                c.end = min(total, t_pay + 0.6)  # nunca antes do desfecho, nem para caber na duracao
                if c.duration > prefs.max_duration:
                    c.start = _start_forward(c.end - prefs.max_duration, sentences, c.end)
        new_start = _skip_greeting(c.start, c.end, tr, sentences, prefs, anchors)
        greet_lo = None
        if new_start != c.start:
            greetings += 1
            c.start = new_start
            greet_lo = new_start
        # o pedido de corte nunca aparece no video (nem em outro corte que passe por ele); no corte de um pedido, o
        # pedaco que fica e o que termina nele (com outro pedido logo antes, o pedaco anterior e o momento do outro)
        fit_anchors = [c.end] if c.source == "comando" else anchors
        fit = _fit_outside(c.start, c.end, command_spans, sentences, prefs, fit_anchors, total, snap_end=False)
        if fit is None:
            c.fate = "espremido entre pedidos de corte"
            continue  # espremido entre pedidos: o corte do proprio pedido cobre esse momento
        c.start, c.end = fit[0], fit[1]
        # tela preta ou imagem congelada nunca entra: fica o pedaco com imagem, se tiver a duracao minima
        if dead:
            fit = _fit_outside(c.start, c.end, dead + command_spans, sentences, prefs, fit_anchors, total)
            if fit is None or _span_fraction(dead, fit[0], fit[1]) > DEAD_MAX_FRACTION:
                dropped_dead += 1
                c.fate = "tela preta ou imagem congelada"
                continue
            if fit[2]:
                trimmed_dead += 1
                c.start, c.end = fit[0], fit[1]
        # os pedidos entram so como limite: ao crescer de volta para a duracao minima, o corte nao passa por eles
        fit = _fit_outside(c.start, c.end, muted + command_spans + dead, sentences, prefs, fit_anchors, total)
        if fit is None:
            dropped_muted += 1
            c.fate = "trecho sem som (mutado)"
            continue
        if fit[2]:
            trimmed_muted += 1
            c.start, c.end = fit[0], fit[1]
        if c.source != "comando" and desired0 is not None:
            # ajuste unico das bordas, o mesmo para toda origem (IA, marca, sinais, chat, espectadores)
            ds = c.start if greet_lo is not None else min(desired0[0], c.start)
            de = max(desired0[1], c.end)
            if c.source == "marca" and c.no_lance and c.anchor is not None:
                # marca sem lance: a janela de referencia e a faixa fixa da tecla (o fim pela "reacao" de um pico
                # qualquer encurtava a janela para longe do que foi dito na hora da tecla)
                ds = min(ds, max(0.0, c.anchor - MARK_LOOKBACK)) if greet_lo is None else ds
                de = max(de, min(total, c.anchor + MARK_AFTER))
            if not _apply_edges(c, edges, (ds, de), lo=greet_lo, blocked=blocked_all, peaks=anchors):
                edge_vetoes += 1
                continue
        if c.duration < min(prefs.min_duration, 6) * 0.6:
            c.fate = c.fate or "curto demais"
            continue
        if c.source not in FORCED_SOURCES and c.duration < prefs.min_duration - 0.5:
            # perto do comeco/fim do video (ou num video mais curto que a duracao minima) o corte nao cresce ate o
            # minimo do projeto; so o pedido do streamer e a marca da live ficam assim mesmo
            too_short += 1
            c.fate = f"curto demais ({c.duration:.1f} s)"
            continue
        text = tr.text_between(c.start, c.end)
        low = text.lower()
        if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low) for w in avoid):
            dropped_avoid += 1
            c.fate = "tem palavra a evitar"
            continue
        if c.source not in FORCED_SOURCES and c.duration > 0 and                 tr.foreign_seconds(c.start, c.end) >= CUTSCENE_GAME_SHARE * c.duration and                 len(tr.words(c.start, c.end)) < CUTSCENE_MAX_WORDS_PER_S * c.duration:
            dropped_cutscene += 1
            c.fate = "cutscene sem reação do streamer"
            continue
        fill_signals(c)
        if c.signals.get("chat_risadas", 0) >= 0.3 and c.kind in ("jogada", "historia", "reacao"):
            c.kind = "engracado"  # o chat rindo diz mais sobre o momento do que o volume do audio
        sig_score = 100 * min(1.0, max(0.0, c.signals["pico"]) / 0.6)
        if c.source == "ia":
            c.score = round(0.65 * c.score + 0.35 * sig_score, 1)
        elif c.source in (VIEWER_SOURCE, HINT_SOURCE):
            # o publico clipar (ou o chat explodir ao vivo) e prova mais forte que o volume: o lance pode ser
            # silencioso
            c.score = round(0.7 * c.score + 0.3 * sig_score, 1)
        else:
            c.score = round(0.5 * c.score + 0.5 * sig_score, 1)
        c.base_score = c.score  # sem o bonus de origem: compara cortes do mesmo lance vindos de videos diferentes
        if c.source in FORCED_SOURCES:
            c.score = round(min(100.0, c.score + COMMAND_BONUS), 1)
        if c.no_lance:
            # marca sem nenhum lance: entra (quem marcou pediu), mas com nota baixa e o aviso
            c.score = round(min(c.score, 35.0), 1)
            c.signals["sem_lance"] = True
        if silent_fraction(sig, c.start, c.end) >= SILENT_FRACTION:
            # audio da captura zerado: corte sem som nao serve como esta; sai marcado (e o usuario e avisado)
            c.signals["sem_som"] = True
            c.score = round(max(0.0, c.score - 20.0), 1)
        if c.kind in prefs.priorities:
            c.score = round(min(100.0, c.score + 8), 1)
        if kind_bonus and c.kind in kind_bonus:
            # empurrao leve vindo do desempenho dos proprios videos (no maximo ±5 pontos)
            c.score = round(max(0.0, min(100.0, c.score + kind_bonus[c.kind])), 1)
        if not c.title:
            c.title = _heuristic_title(tr, c.start, c.end, c.kind, c.peaks, sentences)
        if not c.reason:
            c.reason = _heuristic_reason(c, text, live_offset)
        done.append(c)

    if live_kind == "mark" and labeled:
        # video de um momento marcado: so serve um corte com o lance da marca. Se a janela da marca foi vetada nas
        # bordas (a fala colada no fim do recorte: "complicar ela ainda", sem o "mais"), outro corte qualquer do
        # recorte nao pode ocupar o lugar dela: sem corte, a parte dona refaz o momento com a fala inteira
        # O lance e o que motivou a marca: os picos da janela dela (inclusive o pico mais proximo para onde a janela
        # foi movida quando nao havia lance logo antes da tecla). Antes valia so "termina ate 10 s antes da tecla":
        # com a tecla apertada 17 s depois do lance (felps, marca 3), a proposta do Claude e a propria marca saiam
        # como "não tem o lance do momento marcado" e o melhor corte da v2 sumiu. Sem pico, vale a fala da tecla.
        def has_lance(c: Candidate, m: float) -> bool:
            pts = mark_lances.get(m) or []
            if pts:
                return any(c.start - 1.0 <= t <= c.end + 1.0 for t in pts)
            return c.start <= m + 4.0 and c.end >= m - 10.0

        kept = [c for c in done if any(has_lance(c, m) for m, _ in labeled)]
        for c in done:
            if c not in kept:
                c.fate = c.fate or "não tem o lance do momento marcado"
        done = kept
        vetoed_marks = [c for c in cands if c.source == "marca" and c.fate.startswith("vetado nas bordas")]
        if vetoed_marks and not any(c.source == "marca" for c in done):
            info["marca_vetada"] = vetoed_marks[0].fate
    # gravacao de live: filtros antes da escolha, para um corte que nao vai ficar nao ocupar a vaga de outro (L07)
    if own is not None:
        lo, hi = float(own[0]), float(own[1])
        # dono pelo instante que originou o corte (o pico, a sugestao do chat): a janela ajustada pode ter crescido
        # para o lado do vizinho (a resposta de uma pergunta) sem o lance deixar de ser desta parte
        kept = []
        for c in done:
            t_own = c.origin_t if c.origin_t is not None else (c.start + c.end) / 2
            if c.source == "marca" or lo <= t_own < hi:
                kept.append(c)
            else:
                c.fate = f"fora da parte deste vídeo (centro {fmt_ts(t_own)} fora de {fmt_ts(lo)}–{fmt_ts(hi)})"
        info["fora_da_parte_do_trecho"] = len(done) - len(kept)
        done = kept
    excl_spans = [(float(a), float(b)) for a, b in (exclude or []) if float(b) > float(a)]

    def drop_excluded(items: list[Candidate]) -> list[Candidate]:
        kept = []
        for c in items:
            if any(min(c.end, e1) - max(c.start, e0) > 0.5 * min(c.duration, e1 - e0) for e0, e1 in excl_spans):
                c.fate = "já cortado à parte (momento marcado)"
            else:
                kept.append(c)
        info["ja_cortados_a_parte"] = info.get("ja_cortados_a_parte", 0) + len(items) - len(kept)
        return kept

    if excl_spans:
        done = drop_excluded(done)
    valid = [e for e in (existing or []) if float(e.get("end", 0)) > 0 and float(e.get("start", 0)) < total
             and float(e["end"]) > float(e["start"])]
    if valid and labeled:
        # A marca fica com a janela do trecho da IA que contem o lance (_absorb_ai) ANTES de ser comparada com os
        # cortes das outras partes da live. Antes isso so acontecia na escolha (_pick), depois da comparacao: com o
        # corte da parte ja feito, a proposta da IA saia sozinha e a marca era comparada com a janela dela mesma, e
        # o resultado mudava com a ordem do "Refazer com IA" (CNN, fracasso escolar)
        for o in [c for c in done if c.source == "marca"]:
            ais = sorted((a for a in done if a.source == "ia" and _overlaps(a, o) and _covers(a, o)),
                         key=lambda a: a.score, reverse=True)
            if ais and _absorb_ai(o, ais[0]) is o and o.prop_id == ais[0].prop_id:
                ais[0].fate = "a janela e o texto passaram para o corte de origem marca"
                done = [c for c in done if c is not ais[0]]
    if valid:
        kept, merged, dup = [], 0, 0
        for c in done:
            before = (c.start, c.end)
            verdict = _against_existing(c, valid, prefs, total, sentences, live_kind=live_kind, edges=edges)
            if verdict == "drop":
                dup += 1
                c.fate = c.fate or "já cortado em outro vídeo da live"
                continue
            if verdict == "merged":
                if (c.start, c.end) != before and not _apply_edges(c, edges, (c.start, c.end), blocked=blocked_all,
                                                                   peaks=c.peaks, note="junção com o corte antigo"):
                    # a uniao com o corte antigo nao fecha com comeco e fim de frase: fica o corte que existe
                    dup += 1
                    edge_vetoes += 1
                    continue
                merged += 1
                fill_signals(c)
                # "pega o lance inteiro" so quando e verdade (o corte 10 dizia isso sem ter o fim do 9)
                c.reason = (c.reason + " " if c.reason else "") + (
                    "Pega o lance inteiro: substitui o corte da live que tinha só uma parte dele." if c.whole else
                    "Mesmo lance de outro corte da live: substitui o corte antigo.")
                c.trail.append("substitui o(s) corte(s) " + ", ".join(str(r) for r in c.replaces))
            kept.append(c)
        info["ja_cortados_a_parte"] = info.get("ja_cortados_a_parte", 0) + dup
        info["juntados_a_corte_existente"] = merged
        done = kept

    if info["ia"]:
        # cortes achados so pelos sinais (volume, movimento, chat) com fala: a IA le (com a fala de antes e de
        # depois) e veta o que nao se sustenta sozinho; falta de contexto ou de resposta estende a janela ou veta
        def refit(c: Candidate, cs: float | None, ce: float | None) -> bool:
            core = (min(x for x in (cs, c.core[0]) if x is not None) if cs is not None else c.core[0],
                    max(x for x in (ce, c.core[1]) if x is not None) if ce is not None else c.core[1])
            want = (min(c.start, cs) if cs is not None else c.start, max(c.end, ce) if ce is not None else c.end)
            old_core = c.core
            c.core = core
            if not _apply_edges(c, edges, want, blocked=blocked_all, peaks=c.peaks, note="revisão da IA"):
                c.core = old_core
                return False
            fill_signals(c)
            return True

        done, judged, vetoed = _judge_signal_cuts(done, tr, game, prefs, refit=refit, existing=valid, stats=info,
                                                  labels=[(m, lab) for m, lab in labeled if lab])
        info["avaliados_pela_ia"], info["vetados_pela_ia"] = judged, vetoed
        if excl_spans:
            # a revisao estende janelas (falta contexto/desfecho): uma que cresceu para dentro de um momento ja
            # cortado a parte ocupava a unica vaga e o pipeline a descartava depois como repetida (felps, video 4:
            # 61,44–79,72 virou 61,44–108,56 dentro da marca 3 e a parte 2 saiu sem corte)
            done = drop_excluded(done)
    chosen = _pick(done, prefs.max_clips, burst=prefs.burst_clips)
    info["vetados_pelas_bordas"] = edge_vetoes
    _audit(chosen, ai_cands, info, live_offset)
    if dead_total:
        info["segundos_sem_imagem"] = dead_total
        if dead_total >= 0.5 * total or (not chosen and dropped_dead):
            info["aviso_imagem"] = (f"Trecho sem imagem: {dead_total:.0f} s de tela preta ou imagem congelada "
                                    f"(de {total:.0f} s). Confira a captura (janela minimizada ou fonte errada).")
    if silent_all:
        info["aviso_som"] = ("A gravação está sem som (áudio zerado). Confira a fonte de áudio da captura: os cortes "
                             "saem marcados como “sem som” e não são aprovados sozinhos.")

    for c in chosen:
        _check_text_fits(c, tr)
    hooks_refused = 0
    for c in chosen:
        hooks_refused += _lint_hook(c, tr, sentences, hook_sub(game))
    wrote = resolved.provider != "none" and _fill_missing_text(chosen, tr, game, sentences)
    heuristic_hooks = 0
    for c in chosen:
        if c.retext and not c.hook_text and not c.title:
            c.title = _heuristic_title(tr, c.start, c.end, c.kind, c.peaks, sentences)
        if not wrote and not c.hook_text and c.signals.get("palavras", 0) >= 4:
            # sem IA (ou com a IA fora do ar) o corte ainda ganha o gancho na emenda, tirado da propria fala
            c.hook_text = _heuristic_hook(c, tr, sentences)
            heuristic_hooks += bool(c.hook_text)
        if c.label and resolved.provider == "none" and c.source in ("marca", HINT_SOURCE):
            c.title = c.label[:120]  # sem IA, o rotulo de quem marcou diz mais que a frase mais forte
    for c in chosen:
        c.profile_key = KIND_TO_PROFILE.get(c.kind, "story")
        c.profile_reason = (f"Tipo de momento “{MOMENT_KINDS.get(c.kind, c.kind)}” → perfil "
                            f"“{c.profile_key}”; pico {c.signals.get('pico', 0):.2f}, "
                            f"{c.signals.get('palavras', 0)} palavras faladas.")
    chosen.sort(key=lambda c: c.start)
    info["descartados_por_palavras"] = dropped_avoid
    info["descartados_por_cutscene"] = dropped_cutscene
    info["descartados_por_mudo"] = dropped_muted
    info["descartados_por_tela_preta"] = dropped_dead
    info["aparados_por_tela_preta"] = trimmed_dead
    info["estudio_varias_cameras"] = multicam
    info["descartados_por_duracao"] = too_short
    info["aparados_por_mudo"] = trimmed_muted
    info["saudacoes_puladas"] = greetings
    info["ganchos_recusados"] = hooks_refused
    info["ganchos_da_fala"] = heuristic_hooks
    info["candidatos"] = len(cands)
    return chosen, info


def _drop_game_vetoed(cands: list[Candidate], info: dict) -> list[Candidate]:
    """Trecho que a IA vetou pelas regras do jogo (spoiler, cutscene sem reacao, nudez...) nao volta por outra
    origem (pico dos sinais, marca, chat): sai todo candidato com metade ou mais dentro de um trecho vetado. O veto
    "violencia nos primeiros 7 s" vale so para a janela proposta."""
    spans = [v for v in info.get("vetos_do_jogo", []) if v.get("veto") not in WINDOW_VETOS]
    if not spans:
        return cands
    out = []
    for c in cands:
        dur = max(0.1, c.end - c.start)
        hit = next((v for v in spans if min(c.end, v["janela"][1]) - max(c.start, v["janela"][0]) >= 0.5 * dur),
                   None)
        if hit is not None:
            c.fate = f"vetado pelas regras do jogo: {hit['motivo']}"
            info["descartados_por_veto_do_jogo"] = info.get("descartados_por_veto_do_jogo", 0) + 1
            continue
        out.append(c)
    return out


def _core_of(c: Candidate, anchors: list[float], t_pay: float | None,
             total: float) -> tuple[float | None, float | None]:
    """Nucleo que o ajuste de bordas nunca tira do corte: [contexto, fecho].

    - IA: da linha de contexto ate a linha do fecho que ela indicou; sem elas, o comeco da proposta (com 2 s de
      folga) e o ultimo pico dentro dela;
    - marca: o lance antes da tecla (os picos ate 4 s depois dela; sem pico, os segundos logo antes da tecla);
    - sinais, chat, espectadores: os picos do lance;
    - com o desfecho de uma reacao (t_pay), o corte nunca termina antes dele."""
    cs: float | None = None
    ce: float | None = None
    if c.source == "ia":
        cs = c.ctx_t if c.ctx_t is not None else c.start + min(2.0, 0.1 * max(0.0, c.duration))
        inside = [p for p in anchors if c.start <= p <= c.end]
        ce = c.pay_t if c.pay_t is not None else (max(inside) + 0.6 if inside else None)
    elif c.source in ("marca", HINT_SOURCE) and c.anchor is not None:
        if c.no_lance:
            pts = [c.anchor - 4.0, c.anchor - 2.0]  # sem lance: o que estava sendo dito quando a tecla foi apertada
        else:
            pts = [p for p in c.peaks if p <= c.anchor + 4.0] or list(c.peaks) or [c.anchor - 3.0]
        cs, ce = min(pts) - 1.0, max(pts) + 0.6
    elif anchors:
        cs, ce = min(anchors) - 1.0, max(anchors) + 0.6
    if t_pay is not None:
        ce = max(ce if ce is not None else 0.0, t_pay + 0.6)
    if cs is not None:
        cs = max(0.0, cs)
    if ce is not None:
        ce = min(total, ce)
    if cs is not None and ce is not None and ce < cs:
        cs = ce = None
    return cs, ce


def _apply_edges(c: Candidate, edges: Edges, desired: tuple[float, float], *, lo: float | None = None,
                 blocked: list[tuple[float, float]] | None = None, peaks: list[float] | None = None,
                 note: str = "") -> bool:
    """Passa a janela de `c` pelo ajuste unico de bordas. False (e o motivo em c.fate) quando nao ha janela que
    comece e termine numa frase com o nucleo dentro da duracao maxima."""
    cs, ce = c.core
    if (cs is not None and cs > desired[1] + SEARCH_AFTER) or (ce is not None and ce < desired[0] - SEARCH_BEFORE):
        cs = ce = None  # nucleo longe da janela (ex.: pico que nao e deste trecho): vale so a janela
    res, why = edges.fit_window(desired, (cs, ce), lo=lo, blocked=blocked, peaks=peaks)
    label = f" ({note})" if note else ""
    if res is None:
        c.fate = f"vetado nas bordas{label}: {why}"
        c.trail.append(f"janela {fmt_ts(desired[0])}–{fmt_ts(desired[1])}: {why}")
        return False
    _set_fit(c, res, desired, label)
    return True


def _set_fit(c: Candidate, res: Fit, desired: tuple[float, float], label: str = "") -> None:
    if abs(res.start - desired[0]) > 0.05 or abs(res.end - desired[1]) > 0.05 or res.notes:
        extra = "; " + "; ".join(res.notes) if res.notes else ""
        c.trail.append(f"bordas{label}: {desired[0]:.2f}–{desired[1]:.2f} → {res.start:.2f}–{res.end:.2f} "
                       f"(início: {res.start_kind}; fim: {res.end_kind}{extra})")
    c.start, c.end = res.start, res.end
    c.edge_pts = res.points
    c.edge_kinds = (res.start_kind, res.end_kind)


def quality(c: Candidate) -> float:
    """Nota para comparar dois cortes do mesmo lance: a nota sem o bonus de origem mais as bordas."""
    base = c.base_score if c.base_score is not None else c.score
    return round(base + EDGE_WEIGHT * c.edge_pts, 1)


def _audit(chosen: list[Candidate], ai_cands: list[Candidate], info: dict, live_offset: float | None) -> None:
    """Destino de cada proposta da IA (virou corte, vetada nas bordas, ja cortada...) e o registro da janela de
    cada corte escolhido (origem, janela da IA, ajustes de borda), para auditoria."""
    props = {p["id"]: p for p in info.get("propostas_ia") or [] if isinstance(p, dict)}
    for c in ai_cands:
        p = props.get(c.prop_id)
        if p is None:
            continue
        p["destino"] = c.fate or "não escolhido (outro corte com nota maior no mesmo lugar ou sem vaga)"
        if c.trail:
            p["ajustes"] = c.trail[-6:]
    for c in chosen:
        if c.source == "marca" and c.anchor is not None:
            c.signals["marca_t"] = round(float(c.anchor), 2)  # a tecla (segundos do video): protege a marca
        off = float(live_offset) if live_offset is not None else None
        c.signals["origem_janela"] = c.source
        if c.proposed:
            c.signals["janela_ia"] = [round(c.proposed[0], 2), round(c.proposed[1], 2)]
            if off is not None:
                c.signals["janela_ia_live"] = [round(c.proposed[0] + off, 2), round(c.proposed[1] + off, 2)]
        if c.trail:
            c.signals["bordas"] = c.trail[-6:]
        if c.edge_kinds[0] or c.edge_kinds[1]:
            c.signals["borda_inicio"], c.signals["borda_fim"] = c.edge_kinds
        if c.base_score is not None:
            c.signals["nota_base"] = c.base_score
        c.signals["qualidade"] = quality(c)
        p = props.get(c.prop_id) if c.prop_id is not None else None
        if p is not None:
            p["destino"] = f"virou corte ({c.source})"
            p["janela_final"] = [c.start, c.end]
            if off is not None:
                p["janela_final_live"] = [round(c.start + off, 2), round(c.end + off, 2)]
            if c.trail:
                p["ajustes"] = c.trail[-6:]


def _overlaps(c: Candidate, o: Candidate) -> bool:
    inter = min(c.end, o.end) - max(c.start, o.start)
    # mesmo momento forte em dois cortes = repeticao, mesmo que a sobreposicao seja pequena
    return inter > 0.35 * min(c.duration, o.duration) or bool(set(c.peaks) & set(o.peaks))


def _pick(done: list[Candidate], max_clips: int, burst: int = 0) -> list[Candidate]:
    """Remove repeticoes: trechos que se sobrepoem ficam com o de maior nota (preferindo o da IA em empate).

    O pedido de corte do streamer entra antes de tudo, salvo se um trecho sobreposto tiver nota claramente maior.
    Marca sem lance entra (quem marcou pediu), mas nao ocupa a vaga de um momento de verdade. `burst` vagas a mais
    ficam para picos fortes do chat que nao couberam na cota (gravacao de live: a cota da parte e pequena).
    """
    done.sort(key=lambda c: (c.score, c.source == "ia"), reverse=True)
    chosen: list[Candidate] = []

    def used() -> int:
        return sum(1 for o in chosen if not o.no_lance)

    for c in done:
        if c.source not in FORCED_SOURCES or (used() >= max_clips and not c.no_lance):
            continue
        if c.source == "comando" and any(o.source not in FORCED_SOURCES and _overlaps(c, o)
                                         and o.score >= c.score + COMMAND_MARGIN for o in done):
            continue  # algo claramente melhor no mesmo momento: disputa a vaga como os outros
        if not any(_overlaps(c, o) for o in chosen):
            chosen.append(c)
    # ate um terco das vagas (pelo menos uma) para os momentos mais clipados pelo publico na Twitch
    reserve = max(1, int(max_clips * VIEWER_RESERVE))
    viewer = sorted((c for c in done if c.source == VIEWER_SOURCE),
                    key=lambda c: (c.signals.get("visualizacoes", 0), c.signals.get("espectadores", 0), c.score),
                    reverse=True)
    for c in viewer:
        if reserve <= 0 or used() >= max_clips:
            break
        hit = next((o for o in chosen if _overlaps(c, o)), None)
        if hit is not None:
            # o mesmo momento ja entrou (pedido do streamer, marca): registra que o publico tambem clipou
            if "Twitch" not in hit.reason:
                hit.reason = f"{hit.reason} Também: {c.reason[0].lower()}{c.reason[1:]}".strip()
                hit.signals.update({k: c.signals[k] for k in ("espectadores", "visualizacoes") if k in c.signals})
            continue
        chosen.append(c)
        reserve -= 1
    forced = {id(c) for c in chosen}
    for c in done:
        if id(c) in forced:
            continue
        # a sobreposicao vem antes da cota: o trecho da IA que contem o momento de um corte ja escolhido passa a
        # janela e o texto para ele mesmo com a cota cheia (antes o laco parava na cota e o corte dos sinais com a
        # pergunta sem a resposta ficava com a vaga, CNN 14)
        clash = False
        for k, o in enumerate(chosen):
            if _overlaps(c, o):
                clash = True
                if c.source == "ia" and o.source != "ia":
                    chosen[k] = _absorb_ai(o, c)
                    if chosen[k] is not c and chosen[k].prop_id == c.prop_id:
                        c.fate = f"a janela e o texto passaram para o corte de origem {o.source}"
                    elif chosen[k] is not c:
                        c.fate = c.fate or f"perdeu a vaga para o corte {o.source} {o.start:.2f}–{o.end:.2f}"
                elif not c.fate:
                    c.fate = f"perdeu a vaga para o corte {o.source} {o.start:.2f}–{o.end:.2f} (mesmo momento)"
                break
        if not clash:
            if used() < max_clips:
                chosen.append(c)
            elif not c.fate:
                c.fate = "sem vaga (cota de cortes deste vídeo cheia)"
    # vagas extras: pico forte do chat que ficou de fora da cota (o maior pico da live nao pode perder a vaga), ou
    # proposta forte da IA num lance que nao se sobrepoe a nada (a cota da parte de 4 a 6 min e 1 corte: "Escola e
    # família precisam parar de se culpar", nota 70, saia "sem vaga" com a live inteira tendo vagas sobrando)
    extra = 0
    for c in done:
        if extra >= burst:
            break
        if any(c is o for o in chosen) or c.no_lance:
            continue
        chat_strong = max(c.signals.get("chat_max", 0), c.signals.get("chat_excesso", 0)) >= CHAT_STRONG and (
            # e reacao de verdade: risada/espanto ou o chat em pelo menos 3x o ritmo normal (nao so um repique)
            max(c.signals.get("chat_risadas", 0), c.signals.get("chat_hype", 0)) >= 0.15
            or c.signals.get("chat_ritmo", 0) >= 3.5)
        ai_strong = c.source in ("ia", "ia+sinais") and (c.ai_score or 0.0) >= AI_STRONG
        if not (chat_strong or ai_strong):
            continue
        if any(_overlaps(c, o) for o in chosen):
            continue
        chosen.append(c)
        if c.fate.startswith("sem vaga"):
            c.fate = ""
        extra += 1
    return chosen


def _covers(ai: Candidate, o: Candidate) -> bool:
    """O trecho da IA contem o momento que originou `o` (os picos dele e a maior parte da janela; numa marca,
    o lance antes da tecla)."""
    inter = max(0.0, min(ai.end, o.end) - max(ai.start, o.start))
    peaks_in = all(ai.start - 1.0 <= p <= ai.end + 1.0 for p in o.peaks)
    if not peaks_in:
        return False
    if o.source in ("marca", HINT_SOURCE) and o.anchor is not None:
        # o lance veio antes da tecla (ou o chat reagiu depois dele): o trecho nao pode comecar depois dela
        if ai.start > o.anchor + 4.0 or ai.end < o.anchor - MARK_SEARCH_BEFORE:
            return False
        return bool(o.peaks) or inter >= 0.3 * max(0.1, o.duration)
    return inter >= (0.3 if o.peaks else 0.6) * max(0.1, o.duration)


def _absorb_ai(o: Candidate, ai: Candidate) -> Candidate:
    """O trecho da IA perdeu a vaga para `o`, achado por outro caminho no mesmo momento. Devolve o corte que fica.

    Antes o vencedor ficava com a janela dele e herdava o motivo, o titulo e o gancho da IA: o motivo passava a
    citar falas que nao estavam no corte ("passa do limite de 59 s" num corte de 40 s) e a janela da marca
    terminava no meio de uma frase. Agora:
    - corte so dos sinais ou da fala: quando o trecho da IA contem o mesmo momento, fica o trecho da IA (bordas na
      fala, texto e motivo dela), com a maior das duas notas;
    - pedido, marca, sugestao do chat ou clipe do publico: a origem continua no motivo; se o trecho da IA contem o
      momento, a janela e o texto passam a ser os dela;
    - trecho da IA que nao contem o momento: nada passa para `o` (o texto dele e escrito a partir da propria fala).
    """
    if not _covers(ai, o):
        return o
    if o.source not in ("sinais", "fala", "ia+sinais"):
        # a janela ja ajustada da marca (ou do pedido, da sugestao do chat) nao troca por uma da IA com borda pior:
        # o corte 12 da claude-v3 trocou 16,00–71,48 por 0,00–56,60, que comecava com a fala em andamento
        for mine, theirs in ((start_kind_ok(o.edge_kinds[0]), start_kind_ok(ai.edge_kinds[0])),
                             (end_kind_ok(o.edge_kinds[1]), end_kind_ok(ai.edge_kinds[1]))):
            if mine and theirs is False:
                ai.fate = ai.fate or f"borda pior que a do corte de origem {o.source}"
                return o
    replaces = list(ai.replaces) + [r for r in o.replaces if r not in ai.replaces]
    if o.source in ("sinais", "fala", "ia+sinais"):
        ai.score = max(ai.score, o.score)
        if ai.base_score is not None and o.base_score is not None:
            ai.base_score = max(ai.base_score, o.base_score)
        ai.source = "ia+sinais"
        ai.replaces = replaces
        return ai
    origin = o.origin_reason or o.reason
    if o.no_lance or "Nenhum lance" in origin:
        # a IA achou o lance na janela: o aviso de "nenhum lance" deixou de valer
        origin = " ".join(s for s in re.split(r"(?<=[.!?])\s+", origin) if "Nenhum lance" not in s)
        o.no_lance = False
    o.origin_reason = origin.strip()
    o.start, o.end, o.peaks, o.chat_end = ai.start, ai.end, list(ai.peaks), ai.chat_end
    o.signals = {**ai.signals, **{k: o.signals[k] for k in ("espectadores", "visualizacoes") if k in o.signals}}
    o.title, o.hook_text, o.kind = ai.title or o.title, ai.hook_text or o.hook_text, ai.kind
    o.reason = f"{o.origin_reason} {ai.reason}".strip()
    o.proposed = ai.proposed
    o.prop_id, o.ctx_t, o.pay_t, o.core = ai.prop_id, ai.ctx_t, ai.pay_t, ai.core
    o.edge_pts, o.edge_kinds = ai.edge_pts, ai.edge_kinds
    o.trail = list(o.trail) + [f"janela da IA ({ai.start:.2f}–{ai.end:.2f})"] + list(ai.trail)
    if o.base_score is not None and ai.base_score is not None:
        o.base_score = max(o.base_score, ai.base_score)
    o.score = max(o.score, ai.score)
    o.replaces = replaces
    return o


JUDGE_MIN_WORDS = 8  # com menos fala a IA nao tem o que ler: o corte do pico visual fica como esta
JUDGE_MAX = 8  # quantos cortes dos sinais a IA le de uma vez (os que podem ganhar vaga)
JUDGE_CONTEXT_S = 30.0  # fala mostrada antes e depois do corte: a IA ve se falta o contexto ou a resposta
JUDGE_MISSING = ("", "contexto", "resposta", "desfecho")
JUDGE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["index", "keep", "self_contained", "missing", "context_line", "end_line", "score", "title",
                     "hook_text", "kind", "reason"],
        "properties": {"index": {"type": "integer"}, "keep": {"type": "boolean"},
                       "self_contained": {"type": "boolean"},
                       "missing": {"type": "string", "enum": list(JUDGE_MISSING)},
                       "context_line": {"type": "integer"}, "end_line": {"type": "integer"},
                       "score": {"type": "number"},
                       "title": {"type": "string"}, "hook_text": {"type": "string"},
                       "kind": {"type": "string", "enum": list(MOMENT_KINDS)}, "reason": {"type": "string"}}}}},
}
# o proprio motivo admite que o trecho nao se sustenta: "apesar de faltar o contexto do que foi feito" (felps, corte
# do Alan de 18 s, aprovado com keep=true). Comparado sem acento.
_NO_CONTEXT_RE = re.compile(
    r"(falt\w*|sem|perde\w*|carece\w*|precisa\w*|depende\w*)\s+(d[oa]s?\s+|de\s+|o\s+|a\s+)?(todo\s+o\s+)?"
    r"(contexto|antecedente|explicac\w*|o que (foi|veio|aconteceu) antes)|fora de contexto|nao se sustenta|"
    r"sem a resposta|pergunta sem resposta|nao (da para|da pra|se) entende\w*")


def _admits_gap(reason: str) -> str:
    """"contexto" ou "resposta" quando o motivo da propria IA diz que falta isso ao trecho, senao ""."""
    low = _fold(reason)
    if not _NO_CONTEXT_RE.search(low):
        return ""
    return "resposta" if "resposta" in low else "contexto"


def _judge_lines(c: Candidate, tr: Transcript) -> tuple[str, dict[int, tuple[float, float]]]:
    """Linhas numeradas da fala de 30 s antes a 30 s depois do corte, marcadas antes/no/depois do corte."""
    rows, spans = [], {}
    for i, s in enumerate(tr.segments):
        if s["end"] < c.start - JUDGE_CONTEXT_S or s["start"] > c.end + JUDGE_CONTEXT_S:
            continue
        if s["end"] <= c.start + 0.2:
            where = "antes do corte"
        elif s["start"] >= c.end - 0.2:
            where = "depois do corte"
        else:
            where = "no corte"
        rows.append(f"  L{i} [{fmt_ts(s['start'])}] ({where}) {str(s.get('text', '')).strip()}")
        spans[i] = (float(s["start"]), float(s["end"]))
    return "\n".join(rows), spans


def _judge_signal_cuts(done: list[Candidate], tr: Transcript, game: str,
                       prefs: SelectionPrefs, *, refit=None, existing: list[dict] | None = None,
                       stats: dict | None = None,
                       labels: list[tuple[float, str]] | None = None) -> tuple[list[Candidate], int, int]:
    """Cortes achados so pelos sinais, com fala, passam pela leitura da IA: ela veta o que nao se sustenta sozinho
    (encerramento de painel, fala solta, falta de contexto, pergunta sem resposta) e da nota, titulo, gancho e motivo
    ao que fica. Antes esses cortes entravam pela forca do pico (o fim de um painel saiu com a maior nota da live).

    A IA ve 30 s de fala antes e depois do corte e diz se ele se sustenta (self_contained), o que falta (missing) e
    as linhas que completam (context_line, end_line): com `refit`, a janela cresce ate elas (se couber com comeco e
    fim de frase na duracao maxima); sem como estender, o corte e vetado. Motivo que admite a falta de contexto
    ("apesar de faltar o contexto") tambem conta. Contexto que ja esta noutro corte da live (`existing`) veta.

    Revisa todos os que podem ganhar vaga (ate 8), inclusive os que se sobrepoem a um trecho da IA; com a revisao
    feita, um corte dos sinais com fala que ficou de fora dela nao entra. Cada decisao fica em stats["revisao"].
    Devolve (cortes, avaliados, vetados). Com a IA fora do ar, nada muda."""
    cands = [c for c in done if c.source == "sinais" and not c.judged
             and c.signals.get("palavras", 0) >= JUDGE_MIN_WORDS]
    cands = sorted(cands, key=lambda c: c.score, reverse=True)
    todo = cands[:max(1, min(JUDGE_MAX, prefs.max_clips + prefs.burst_clips + 2))]
    if not todo:
        return done, 0, 0
    sentences = sentence_bounds(tr)
    kinds = ", ".join(f"{k} ({v})" for k, v in MOMENT_KINDS.items())
    shown: list[dict[int, tuple[float, float]]] = []
    blocks = []
    for i, c in enumerate(todo):
        lines, spans = _judge_lines(c, tr)
        shown.append(spans)
        # rotulo de quem marcou o momento na live (Reação, Bug, Polícia...): pista do assunto, como na selecao
        label = c.label or next((lab for m, lab in (labels or []) if c.start - 2.0 <= m <= c.end + 2.0 and lab), "")
        label_txt = (f"rótulo de quem marcou na live: “{label}” (pista do assunto; só use se a fala confirmar)\n"
                     if label else "")
        blocks.append(f"[{i}] corte de {fmt_ts(c.start)} a {fmt_ts(c.end)} ({c.duration:.0f} s){_chat_hint(c)}\n"
                      f"{label_txt}"
                      f"fala do corte: {tr.text_between(c.start, c.end)[:900]}\n"
                      f"linhas de antes, do corte e de depois:\n{lines}")
    user = (
        f"{_live_line(game)}\n\n"
        "Os trechos abaixo foram apontados só pelos sinais da live (volume, movimento ou chat), sem ninguém ler a "
        "fala. Avalie cada um como corte que vai sozinho para Shorts, Reels e TikTok, para quem não viu a live. "
        "Junto vão as falas de até 30 s antes e depois do corte, só para você ver se falta alguma coisa. Devolva, "
        "para cada [índice]:\n"
        "- keep: false quando o trecho não se sustenta sozinho (encerramento, agradecimentos, aviso, fala solta no "
        "meio de um assunto, nada acontece, quem não viu a live não entende de quem ou do que se fala, pergunta sem "
        "a resposta);\n"
        "- self_contained: true só se quem não viu a live entende o trecho do começo ao fim;\n"
        "- missing: o que falta dentro do corte (“contexto”: o que diz de quem ou do que se fala está antes; "
        "“resposta”: a pergunta fica sem resposta; “desfecho”: termina antes da conclusão) ou vazio;\n"
        "- context_line: o número L da linha (antes do corte) que dá o contexto que falta, ou -1;\n"
        "- end_line: o número L da linha (depois do corte) onde termina a resposta ou o desfecho que falta, ou -1;\n"
        "- score de 0 a 100: quanto o trecho prende quem não viu a live (o formato da live não muda a nota);\n"
        "- title: título curto (até 60 caracteres) que descreve fielmente o que acontece;\n"
        f"- hook_text: {HOOK_RULES}; ou vazio;\n"
        f"- kind: um destes: {kinds};\n"
        "- reason: uma frase com o que acontece e por que o trecho se sustenta sozinho (ou por que não serve), "
        "citando só o que está nele"
        + (f";\n- {_veto_rule(game)} (com veto, keep: false)" if game_vetos(game) else "")
        + ".\n\n" + "\n\n".join(blocks)
    )
    try:
        data = llm.complete_json(
            f"{EDITOR_BRIEF}\nVocê confere trechos candidatos a corte. Responda em português do Brasil.",
            user, _with_veto(JUDGE_SCHEMA, game, ("properties", "items", "items")), purpose="avaliar_cortes",
            effort="low", max_tokens=6000)
    except llm.LLMError:
        return done, 0, 0
    log = stats.setdefault("revisao", []) if stats is not None else []
    vetoed: set[int] = set()
    for row in data.get("items", []) or []:
        if not isinstance(row, dict):
            continue
        try:
            k = int(row.get("index"))
            c = todo[k]
        except (TypeError, ValueError, IndexError):
            continue
        if c.judged:
            continue
        c.judged = True
        reason = str(row.get("reason") or "").strip()[:400]
        entry = {"janela": [round(c.start, 2), round(c.end, 2)], "keep": row.get("keep") is not False,
                 "self_contained": row.get("self_contained"), "missing": str(row.get("missing") or ""),
                 "motivo": reason[:200]}
        log.append(entry)

        def veto(why: str, c: Candidate = c, entry: dict = entry) -> None:
            vetoed.add(id(c))
            entry["decisao"] = f"vetado: {why}"
            c.fate = f"vetado na revisão da IA: {why}"

        code = _row_veto(row, game)
        if code:
            veto(f"regras do jogo: {game_vetos(game)[code]}")
            continue
        if row.get("keep") is False:
            veto("não se sustenta sozinho")
            continue
        missing = str(row.get("missing") or "").strip().lower()
        if missing not in JUDGE_MISSING:
            missing = ""
        admitted = _admits_gap(reason)
        if not missing and (row.get("self_contained") is False or admitted):
            missing = admitted or "contexto"
        if missing:
            spans = shown[k]
            cs = ce = None
            try:
                cl = int(row.get("context_line", -1))
            except (TypeError, ValueError):
                cl = -1
            try:
                el = int(row.get("end_line", -1))
            except (TypeError, ValueError):
                el = -1
            if missing == "contexto" and cl in spans and spans[cl][0] < c.start:
                cs = spans[cl][0]
            if missing in ("resposta", "desfecho") and el in spans and spans[el][1] > c.end:
                ce = spans[el][1]
            if cs is None and ce is None:
                veto(f"falta {missing} e a revisão não indicou onde ele está")
                continue
            if refit is None or not refit(c, cs, ce):
                veto(f"falta {missing}; com ele o corte não cabe com começo e fim de frase")
                continue
            clash = next((e for e in existing or []
                          if min(c.end, float(e["end"])) - max(c.start, float(e["start"])) > 0.3 * c.duration), None)
            if clash is not None:
                veto(f"o {missing} já está no corte {clash.get('id')} da live")
                continue
            entry["decisao"] = f"estendido para {c.start:.2f}–{c.end:.2f} (faltava {missing})"
        else:
            entry["decisao"] = "mantido"
        try:
            judge = max(0.0, min(100.0, float(row["score"])))
            c.score = round(0.65 * judge + 0.35 * c.score, 1)
            if c.base_score is not None:
                c.base_score = round(0.65 * judge + 0.35 * c.base_score, 1)
        except (KeyError, TypeError, ValueError):
            pass
        title = str(row.get("title") or "").strip()[:120]
        if title:
            c.title = title
        hook = _hook_cap(clean_hook(str(row.get("hook_text") or "")), hook_sub(game))
        speech = tr.text_between(c.start, c.end)
        if hook and not hook_problem(hook, _opening_speech(c.start, c.end, tr, sentences), hook_sub(game)) \
                and not quotes_speech(hook, speech):
            c.hook_text = hook
        if row.get("kind") in MOMENT_KINDS:
            c.kind = row["kind"]
        if reason and not admitted:
            c.reason = reason
        elif reason:
            c.retext = True  # o motivo falava do que faltava: o texto e reescrito para a janela nova
        c.source = "ia+sinais"
        c.proposed = (c.start, c.end)
    # revisao feita: corte dos sinais com fala que ficou de fora dela nao entra sem ninguem ler
    unread = {id(c) for c in cands[len(todo):] if not c.judged}
    for c in cands[len(todo):]:
        c.fate = c.fate or "não revisado pela IA"
    if stats is not None and unread:
        stats["nao_revisados_pela_ia"] = len(unread)
    out = [c for c in done if id(c) not in vetoed and id(c) not in unread]
    return out, sum(1 for c in todo if c.judged), len(vetoed)


def _chat_hint(c: Candidate) -> str:
    if c.signals.get("chat_risadas", 0) >= 0.3:
        return "; chat: muita risada"
    if c.signals.get("chat_hype", 0) >= 0.3:
        return "; chat: muito espanto/hype"
    return ""


# abertura e encerramento da live nao descrevem o momento ("valeu demais por assistir" no fim do corte da vitoria)
OFF_MOMENT = ("valeu demais", "valeu pelo", "valeu por", "ate a proxima", "ate amanha", "amanha tem mais",
              "se inscreve", "deixa o like", "seja bem vindo", "bem vindos", "bora pra mais", "boa noite chat",
              "bom dia chat", "boa tarde chat", "fala galera", "fala pessoal")
_OFF_MOMENT = [" ".join(_tokens(p)) for p in OFF_MOMENT]
PUNCHLINE_KINDS = ("engracado", "historia")
TITLE_JOIN_MAX = 60  # frases curtas vizinhas viram um titulo so ("Ganhamos. Subimos de patente")


def _moment_lines(tr: Transcript, start: float, end: float, sentences: list[tuple[float, float]],
                  kind: str, peaks: list[float]) -> list[tuple[float, float, float, str]]:
    """Frases do trecho com uma nota de quanto descrevem o momento: perto do desfecho (o ultimo pico), com as
    palavras do tipo de momento ("ganhamos" na vitoria, "susto" no susto) e longe de saudacao e despedida.
    Devolve (nota, inicio, fim, texto), da melhor para a pior."""
    payoff = max(peaks) if peaks else (start + end) / 2
    hints = [" ".join(_tokens(h)) for h in KIND_HINTS.get(kind, ())]
    out = []
    for a, b in sentences:
        if b <= start + 0.1 or a >= end - 0.1:
            continue
        text = tr.text_between(max(a, start), min(b, end)).strip()
        folded = f" {' '.join(_tokens(text))} "
        if len(folded.strip()) < 2:
            continue
        dist = 0.0 if a <= payoff <= b else min(abs(a - payoff), abs(b - payoff))
        score = 3.0 * sum(1 for h in hints if h and f" {h} " in folded) - 0.15 * dist
        score += 1.0 if text.endswith("!") else 0.0
        if any(f" {o} " in folded for o in _OFF_MOMENT):
            score -= 6.0
        if len(text) < 10:
            score -= 0.5
        if len(text) > 80:
            score -= 1.0
        out.append((round(score, 3), a, b, text))
    out.sort(key=lambda x: (-x[0], x[1]))
    return out


def _joined(line: tuple[float, float, float, str], lines: list[tuple[float, float, float, str]]) -> str:
    """A frase escolhida junto com a vizinha colada a ela (a de melhor nota, antes ou depois), quando as duas sao
    curtas ("Ganhamos." + "Subimos de patente."); sem ponto final."""
    _, a, b, text = line
    text = text.rstrip(" .")  # a virgula fica para a emenda ("iFood, que bagulho"); sozinha, sai
    if len(text) >= 24:
        return text.rstrip(" ,;:")
    prev = max((x for x in lines if x[2] <= a + 0.05 and a - x[2] <= 1.5 and x[0] > -3.0), key=lambda x: x[2],
               default=None)
    nxt = min((x for x in lines if x[1] >= b - 0.05 and x[1] - b <= 1.5 and x[0] > -3.0), key=lambda x: x[1],
              default=None)
    def glue(first: str, second: str) -> str:
        # "né?" + "É a versão" vira "né? É a versão", nunca "né?. É a versão" (titulo real de live pelo link)
        # e "IFOOD," + "QUE BAGULHO" vira "IFOOD, QUE BAGULHO", nunca "IFOOD,. QUE BAGULHO"
        first = first.rstrip(" .")
        if first.endswith((",", ";", ":")):
            return f"{first} {second}"
        return f"{first} {second}" if first.endswith(("?", "!", "…")) else f"{first}. {second}"

    options = []
    if prev is not None:
        options.append((prev[0], glue(prev[3], text)))
    if nxt is not None:
        options.append((nxt[0], glue(text, nxt[3].rstrip(' .,;:'))))
    options = [o for o in options if len(o[1]) <= TITLE_JOIN_MAX]
    return max(options, key=lambda o: o[0])[1].rstrip(" ,;:") if options else text.rstrip(" ,;:")


def _heuristic_title(tr: Transcript, start: float, end: float, kind: str, peaks: list[float],
                     sentences: list[tuple[float, float]] | None = None) -> str:
    """Titulo sem IA: a frase que melhor descreve o momento (nao a de tamanho mais redondo, que podia ser a despedida
    que fecha o corte)."""
    if sentences is None:
        sentences = sentence_bounds(tr)
    lines = _moment_lines(tr, start, end, sentences, kind, peaks)
    if lines:
        return _joined(lines[0], lines)[:80]
    return MOMENT_KINDS.get(kind, "Momento do jogo")


def _heuristic_hook(c: Candidate, tr: Transcript, sentences: list[tuple[float, float]]) -> str:
    """Gancho sem IA: a fala do desfecho (ou da reacao), dentro das regras do gancho. Vazio se nenhuma serve."""
    lines = _moment_lines(tr, c.start, c.end, sentences, c.kind, c.peaks)
    if c.kind in PUNCHLINE_KINDS and c.peaks:
        # piada e historia: o gancho nao entrega o final (a frase depois do pico e a graca do corte)
        lines = [x for x in lines if x[1] <= max(c.peaks)]
    first = _opening_speech(c.start, c.end, tr, sentences)
    # a fala dos primeiros segundos ja aparece na legenda junto com o gancho: o gancho vem de outra frase (V7)
    lines = [x for x in lines if x[1] >= c.start + HOOK_SHOW_S - 0.5]
    for line in lines[:4]:
        if line[0] <= -3.0:
            break
        for option in (_joined(line, lines), line[3].rstrip(" .")):
            hook = clean_hook(option)
            # gancho com uma palavra so de conteudo ("É os nabos") nao conta nada a quem nao viu a live
            if hook and not hook_problem(hook, first) and len(_hook_words(hook)) >= 2:
                return hook
    # nenhuma frase inteira coube nas regras (fala longa, comum em historia): usa o comeco de uma delas, cortado
    # antes da oracao seguinte, com reticencias ("A moca do caixa perguntou…")
    said = set(_tokens(first))
    for line in lines[:4]:
        if line[0] <= -3.0:
            break
        hook = _teaser(line[3])
        # o comeco de uma fala pode ficar so com interjeicoes ("Nao, nao, nao…"), que nao contam nada e que a
        # regra de repeticao nao enxerga: o gancho cortado precisa de 2 palavras com conteudo e nao pode so
        # repetir palavras da primeira fala
        if (hook and not hook_problem(hook, first) and len(_hook_words(hook)) >= 2
                and not set(_tokens(hook)) <= said):
            return hook
    return ""


_TEASER_LEAD = {"e", "mas", "aí", "ai", "então", "entao", "daí", "dai", "tipo", "né", "ne", "porque", "pois"}
_TEASER_BREAK = {"se", "que", "porque", "quando", "mas", "e", "pra", "para", "ou", "aí", "ai", "então", "entao"}


def _teaser(text: str) -> str:
    """Comeco de uma fala longa como gancho: tira a conjuncao do inicio e corta antes da proxima oracao (ou no
    limite de palavras), com reticencias. Vazio quando sobra pouco (menos de 3 palavras)."""
    words = clean_hook(text).rstrip(" .!?…").split()
    while words and words[0].lower().strip(",") in _TEASER_LEAD:
        words = words[1:]
    out: list[str] = []
    for w in words:
        bare = w.lower().strip(",;:")
        if len(out) >= 3 and (bare in _TEASER_BREAK or out[-1].endswith((",", ";", ":"))):
            break
        if len(out) >= HOOK_MAX_WORDS or len(" ".join(out + [w])) > HOOK_MAX_CHARS - 1:
            break
        out.append(w)
    if len(out) < 3:
        return ""
    hook = " ".join(out).rstrip(",;:")
    return hook[:1].upper() + hook[1:] + "…"


def _heuristic_reason(c: Candidate, text: str, live_offset: float | None = None) -> str:
    """Motivo para o painel (nunca vai para texto publico): o que apontou o momento e quando (minuto da live)."""
    parts = []
    if c.signals.get("chat_excesso", 0) >= CHAT_SIGNIFICANT and c.signals.get("chat_msgs_10s"):
        laugh = c.signals.get("chat_risadas", 0)
        extra = f", {round(laugh * 100)}% com risada" if laugh >= 0.2 else ""
        when = _live_ts(c.peaks[0], live_offset) if c.peaks else ""
        parts.append(f"o chat explodiu ({c.signals['chat_msgs_10s']} mensagens em 10 s{extra}) {when}".strip())
    elif c.peaks:
        parts.append(f"pico de áudio/movimento {_live_ts(c.peaks[0], live_offset)}")
    if c.signals.get("palavras", 0) >= 8:
        parts.append("fala contínua que contextualiza o momento")
    elif c.signals.get("palavras", 0) == 0:
        parts.append("momento visual, sem fala")
    kind = MOMENT_KINDS.get(c.kind, c.kind).lower()
    return (f"Selecionado como {kind}: " + ", ".join(parts) + ". Bordas ajustadas para não cortar frases."
            if parts else f"Selecionado como {kind} pela densidade de fala no trecho.")


TEXT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["index", "title", "hook_text", "kind", "reason"],
        "properties": {"index": {"type": "integer"}, "title": {"type": "string"},
                       "hook_text": {"type": "string"}, "kind": {"type": "string", "enum": list(MOMENT_KINDS)},
                       "reason": {"type": "string"}}}}},
}

STOPWORDS = {"isso", "esse", "essa", "este", "esta", "aqui", "agora", "quando", "porque", "para", "pra", "pelo",
             "pela", "como", "mais", "muito", "muita", "todo", "toda", "tudo", "nada", "ainda", "depois", "antes",
             "sobre", "entre", "mesmo", "voce", "você", "vocês", "voces", "eles", "elas", "dele", "dela", "minha",
             "meu", "seus", "suas", "sua", "nosso", "nossa", "momento", "corte", "live", "vídeo", "video", "olha",
             "with", "that", "this", "what", "from", "have", "they", "your"}


def _content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zà-ÿ0-9]{4,}", text.lower()) if w not in STOPWORDS}


PANEL_NOTES = ("Pega o lance inteiro", "Mesmo lance de outro corte da live", "Também:")


def _panel_notes(reason: str) -> list[str]:
    """Frases do motivo escritas pelo Clipador (substituicao de corte antigo, clipes do publico), que continuam
    valendo quando o texto da IA sai."""
    return [s for s in re.split(r"(?<=[.!?)])\s+", str(reason or "")) if s.startswith(PANEL_NOTES)]


def _check_text_fits(c: Candidate, tr: Transcript) -> None:
    """A IA (sobretudo modelo local pequeno) as vezes erra o tempo: escreve o titulo de um momento para o trecho
    de outro, ou o trecho muda muito nos ajustes de borda. Titulo/gancho sem nenhuma palavra do que e falado no
    trecho final sao reescritos a partir da fala, e o corte perde prioridade (a justificativa nao era deste trecho).
    """
    if c.source not in ("ia", "ia+sinais") and not (c.source in ("comando", VIEWER_SOURCE) and c.proposed):
        return
    moved = False
    if c.proposed:
        a, b = c.proposed
        inter = max(0.0, min(b, c.end) - max(a, c.start))
        moved = inter < 0.6 * max(0.1, b - a)
    text = tr.text_between(c.start - 2, c.end + 2)
    said = {w[:5] for w in _content_words(text)}
    claimed = _content_words(f"{c.title} {c.hook_text}")
    mismatch = len(claimed) >= 2 and not any(w[:5] in said for w in claimed) and len(said) >= 3
    if moved or mismatch:
        c.retext = True
        c.title, c.hook_text = "", ""
        # o motivo da IA tambem falava do outro trecho: fica so a origem (marca, pedido), e o motivo novo vem junto
        # com o titulo reescrito (_fill_missing_text)
        if mismatch:
            c.score = round(max(0.0, c.score - 15), 1)
            note = "(Título reescrito: o texto sugerido pela IA não batia com o que é falado no trecho.)"
        else:
            note = "(Título reescrito: o trecho final não é o que a IA propôs.)"
        c.reason = " ".join(p for p in (c.origin_reason, *_panel_notes(c.reason), note) if p)


# ----------------------------------------------------------------------------- gancho
HOOK_STOPWORDS = {_fold(w) for w in STOPWORDS} | {
    "que", "nao", "uma", "uns", "umas", "com", "pro", "pros", "dos", "das", "nos", "nas", "ele", "ela", "tem",
    "foi", "vai", "ser", "ter", "por", "sem", "mas", "deu", "the", "and", "you", "deus", "cara", "mano", "gente",
    "galera", "chat", "entao", "tipo", "assim", "bem", "acho", "esta", "estou", "fazer", "vamos", "ainda"}
_SCENE_LABELS = [" ".join(p) for p in _phrases(SCENE_LABELS)]


def _hook_words(text: str) -> set[str]:
    """Palavras com conteudo (sem acento, radical de 5 letras para casar plural e flexao)."""
    return {w[:5] for w in _tokens(text)
            if w not in HOOK_STOPWORDS and (len(w) >= 4 or any(ch.isdigit() for ch in w))}


def clean_hook(text: str) -> str:
    """Tira emoji, simbolos e aspas em volta; junta espacos."""
    text = "".join(ch for ch in str(text) if unicodedata.category(ch) not in ("So", "Sk", "Cs", "Co", "Cn")
                   and ch not in "‍️")
    return re.sub(r"\s+", " ", text).strip().strip("\"'“”‘’«»").strip()


def hook_problem(hook: str, first_line: str = "", sub: bool = False) -> str:
    """Por que o gancho nao serve ("" = serve).

    Regras de quem edita cortes: ate 40 caracteres e 7 palavras; sem rotulo de cena ("momento engracado",
    "olha isso"), que nao diz nada a quem nao viu a live; sem palavrao; e sem repetir a primeira fala do trecho
    (metade ou mais das palavras com conteudo dela): o gancho e outro canal, conta o que o audio nao conta.
    """
    text = hook.strip()
    if not text:
        return "vazio"
    main = text
    if sub:  # "FRASE (complemento)": a frase segue as regras de tamanho; o complemento tem o proprio limite
        m = re.match(r"^(.*\S)\s*(\([^()]+\))$", text)
        if m:
            main = m.group(1)
            if len(m.group(2)) > HOOK_PAREN_MAX_CHARS:
                return "longo"
    if len(main) > HOOK_MAX_CHARS:
        return "longo"
    if len(main.split()) > HOOK_MAX_WORDS:
        return "palavras"
    folded = f" {' '.join(_tokens(text))} "
    if any(f" {label} " in folded for label in _SCENE_LABELS):
        return "rotulo"
    if any(is_profane(w) for w in text.split()):
        return "palavrao"
    said, own = _hook_words(first_line), _hook_words(text)
    shared = said & own
    # fala de abertura curta ("Tem tres ali."): uma palavra em comum nao e repeticao se o gancho conta mais coisa
    if said and len(shared) / len(said) >= 0.5 and len(shared) >= min(2, len(own)):
        return "repete"
    if own and said and own <= said:
        return "repete"  # tudo o que o gancho diz ja esta na legenda da abertura
    return ""


def quotes_speech(hook: str, speech: str) -> bool:
    """O gancho e uma citacao literal de uma fala do trecho (3 palavras ou mais, na mesma ordem). A legenda ja
    mostra a fala: o gancho da IA que so a repete ("Muito obrigado, Paulo") nao conta nada novo. O gancho sem IA
    (_heuristic_hook) e de proposito uma fala do desfecho e nao passa por aqui."""
    h = _tokens(hook)
    if len(h) < 3:
        return False
    return f" {' '.join(h)} " in f" {' '.join(_tokens(speech))} "


def _first_line(start: float, end: float, tr: Transcript, sentences: list[tuple[float, float]]) -> str:
    """A primeira frase falada dentro do corte."""
    for a, b in sentences:
        if b > start + 0.1 and a < end:
            return tr.text_between(max(a, start), min(b, end))
    return ""


def _opening_speech(start: float, end: float, tr: Transcript, sentences: list[tuple[float, float]]) -> str:
    """A fala que aparece na legenda enquanto o gancho esta na tela (primeira frase e as que comecam nos primeiros
    ~4 s): "É..." seguido de "É os nabos" sao as duas a abertura."""
    parts = []
    for a, b in sentences:
        if b > start + 0.1 and a < min(end, start + HOOK_SHOW_S):
            parts.append(tr.text_between(max(a, start), min(b, end)))
    return " ".join(p for p in parts if p) or _first_line(start, end, tr, sentences)


def _lint_hook(c: Candidate, tr: Transcript, sentences: list[tuple[float, float]], sub: bool = False) -> int:
    """Gancho fora das regras e apagado para ser reescrito a partir da fala (devolve 1 quando apagou)."""
    if not c.hook_text:
        return 0
    hook = clean_hook(c.hook_text)
    # o gancho que chega aqui foi escrito pela IA (o da fala, sem IA, so entra depois): citacao literal sai
    if hook_problem(hook, _opening_speech(c.start, c.end, tr, sentences), sub) or \
            quotes_speech(hook, tr.text_between(c.start, c.end)):
        c.hook_text = ""
        return 1
    c.hook_text = hook
    return 0


def _fill_missing_text(chosen: list[Candidate], tr: Transcript, game: str,
                       sentences: list[tuple[float, float]] | None = None) -> bool:
    """Cortes achados so pelos sinais, ou com texto que nao batia com o trecho, ganham titulo, gancho e tipo
    escritos a partir da propria transcricao (e do chat, quando ele mostra que o momento foi engracado). Os que
    tinham texto da IA para outro trecho (`retext`) ganham tambem o motivo novo. Os que a IA ja leu na avaliacao
    dos sinais (`judged`) nao sao pedidos de novo."""
    todo = [(i, c) for i, c in enumerate(chosen)
            if (c.retext or (not c.hook_text and not c.judged)) and c.signals.get("palavras", 0) >= 4]
    if not todo:
        return True
    if sentences is None:
        sentences = sentence_bounds(tr)
    first = {i: _first_line(c.start, c.end, tr, sentences) for i, c in todo}

    def chat_note(c: Candidate) -> str:
        note = ""
        if c.label:
            note = f"\nrótulo de quem marcou na live: “{c.label}” (pista do assunto; só use se a fala confirmar)"
        return note + _chat_hint(c).replace("; chat:", "\nchat:")

    blocks = "\n\n".join(
        f"[{i}] tipo provável: {MOMENT_KINDS.get(c.kind, c.kind)}{chat_note(c)}\n"
        f"primeira fala: {first[i][:200]}\n"
        f"fala: {tr.text_between(c.start, c.end)[:700]}"
        for i, c in todo)
    kinds = ", ".join(f"{k} ({v})" for k, v in MOMENT_KINDS.items())
    user = (
        f"{_live_line(game)}\n\nPara cada trecho abaixo escreva:\n"
        "- title: título curto (até 60 caracteres) que descreve fielmente o que acontece NESTE trecho;\n"
        "- hook_text: texto para aparecer na tela no começo, fiel ao que é dito ou acontece: "
        f"{HOOK_RULES}. Se não houver nada fiel a dizer, devolva hook_text vazio;\n"
        f"- kind: o tipo do momento, um destes: {kinds};\n"
        "- reason: uma frase com o que acontece no trecho e por que ele se sustenta sozinho, citando só o que "
        "está na fala dele.\n"
        "Não invente fatos, nomes ou resultados que não estejam na fala.\n\n" + blocks
    )
    try:
        data = llm.complete_json(
            f"{EDITOR_BRIEF}\nVocê escreve títulos e ganchos fiéis ao conteúdo, em português do Brasil.",
            user, TEXT_SCHEMA, purpose="titulos_cortes", effort="low", max_tokens=3000)
    except llm.LLMError:
        return False  # quem chamou escreve titulo e gancho a partir da fala
    by_index = {i: c for i, c in todo}
    for row in data.get("items", []) or []:
        if not isinstance(row, dict):
            continue
        i = row.get("index")
        c = by_index.get(i)
        if c is None:
            continue
        hook = _hook_cap(clean_hook(str(row.get("hook_text", ""))), hook_sub(game))
        title = str(row.get("title", "")).strip()[:120]
        if hook and not hook_problem(hook, first[i], hook_sub(game)) and not quotes_speech(hook, tr.text_between(c.start, c.end)):
            c.hook_text = hook
        if title:
            c.title = title
        if c.retext and row.get("kind") in MOMENT_KINDS:
            c.kind = row["kind"]
        reason = str(row.get("reason") or "").strip()[:400]
        if c.retext and reason:
            # a origem (marca, pedido) e as notas do Clipador ficam; o resto do motivo e o da fala deste trecho
            notes = _panel_notes(c.reason) + re.findall(r"\(Título reescrito[^)]*\)", c.reason)
            c.reason = " ".join(p for p in (c.origin_reason, reason, *notes) if p)
    return True
