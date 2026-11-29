"""Ajuste unico das bordas de um corte, para qualquer origem da janela (IA, marca, sinais, chat, espectadores).

Antes cada etapa tinha a sua regra de borda: snap() aparava os 59 s so pelo comeco e so por frases inteiras (uma
"frase" sem pontuacao de 18 s saia inteira e levava o contexto junto: o corte do efeito Streisand comecava em "Só
que nessa ficou público" sem dizer quem era "ela"); o fim colado na borda do recorte da marca valia como fim de
frase porque o reconhecimento de fala pos ponto em "ainda." quando o audio acabou; pergunta sem a resposta passava.

Aqui a janela final e escolhida entre pontos de corte menores que a frase (frase, segmento com maiuscula, pausa,
conjuncao depois de virgula), com:
- um nucleo obrigatorio [contexto, fecho] que tem de ficar dentro (o lance, a linha de contexto da IA);
- comeco no inicio de uma frase (de preferencia a que apresenta o assunto; pronome sem antecedente perde pontos);
- fim no fim de uma frase (pontuacao ou pausa), nunca na fala colada na borda do video-fonte;
- folgas que encolhem antes de cortar fala; para caber em 59 s sai primeiro o que vem depois do fecho;
- pergunta sem resposta: a resposta entra (se couber); se o nucleo nao cabe, o corte e vetado (None);
- duracao ideal do jogo (`ideal_max`, GTA VI: 35 s): a janela que passa dela tenta perder o que vem antes do
  contexto e depois do fecho, sem cortar frase e sem perder o lance; se nao der, fica como estava (nunca veta).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

PAD_IN, PAD_OUT = 0.35, 0.45  # folga antes da primeira e depois da ultima palavra
# encaixe no vale de energia do audio (curva rms_db dos sinais, 4 amostras/s): o Whisper junta duas palavras com
# intervalo 0 e o fim caia no t0 da palavra seguinte, cortando a ultima ("mar" do corte 13 do felps ia ate ~208,85,
# o corte terminava em 208,66 com o audio ainda a -14 dB; silencio de verdade em 208,9-209,2)
QUIET_DB = -30.0  # borda com o audio acima disso esta em cima de fala (ou de som alto)
SNAP_RANGE = 0.5  # quanto a borda pode andar ate o vale mais proximo
VALLEY_DROP = 6.0  # sem nada abaixo de QUIET_DB (jogo alto o tempo todo): vale = pelo menos isso abaixo da borda
SNAP_LATE_COST = 1.5  # andar contra a fala (fim para tras, comeco para frente) conta 1,5x a distancia
START_SNAP_INTO_WORD = 0.15  # o comeco pode entrar ate isso na primeira palavra (t0 do Whisper adiantado)
# janela que passa da duracao maxima por pouco (ate 1,5 s, ja sem folgas) encolhe em vez de ser vetada inteira
OVER_TOL = 1.5
TRIM_COST = 2.0  # pontos por segundo encolhido alem das folgas (perde para uma janela que cabe sem encolher)
MIN_PAD_IN, MIN_PAD_OUT = 0.1, 0.2  # ate onde as folgas encolhem antes de cortar fala
EDGE_GAP = 0.06  # a folga nunca encosta na palavra vizinha
SOURCE_EDGE = 0.5  # fala terminando a menos disso do fim do video-fonte: cortada pela borda do recorte
SOURCE_START = 0.3  # fala comecando antes disso no video-fonte: ja estava em andamento
CLAUSE_PAUSE = 0.45
LONG_PAUSE = 0.9
SEARCH_BEFORE, SEARCH_AFTER = 15.0, 10.0  # quanto a janela pode crescer alem da desejada
# pontos por segundo fora da janela desejada: crescer para tras (contexto) custa menos que para frente (o corte
# passaria do fecho, "Bom, agora vamos ler o chat")
OUTSIDE_BEFORE, OUTSIDE_AFTER = 0.5, 0.8
SHORT_COST = 2.0  # pontos por segundo abaixo da duracao minima
PEAK_MISS = 6.0  # pontos por pico (lance) da janela desejada que fica de fora
EDGE_WEIGHT = 0.5  # peso das bordas na qualidade usada para comparar dois cortes do mesmo lance

# pontos de cada tipo de borda (0 = ideal)
START_POINTS = {"frase": 0.0, "inicio_do_video": 0.0, "silencio": 0.0, "oracao": -6.0, "pausa": -12.0,
                "trecho": -16.0, "palavra": -30.0, "fala_em_andamento": -14.0}
# terminar numa virgula (enumeracao continuando) ou no meio de uma fala corrida vale menos que perder ~25-30 s
# da janela desejada: o corte termina numa frase inteira sempre que houver uma
END_POINTS = {"frase": 0.0, "fim_do_video": 0.0, "silencio": 0.0, "frase_colada": -1.0, "pausa": -8.0,
              "pausa_curta": -12.0, "virgula": -25.0, "palavra": -30.0}
# "frase" so pelo ponto do reconhecimento de fala com a palavra seguinte logo depois (corte 13 da claude-v3:
# "exemplo." em 367,97 s e "Todo" em 368,21 s; na transcricao do outro video a mesma fala vem com virgula): vale
# como fim, mas perde para um fim com pausa de verdade, e a folga fica no meio do respiro (nao encosta na palavra)
GLUED_GAP = 0.3
# bordas que contam como "comeca numa frase" / "termina numa frase" (objetivo de todo corte, de qualquer origem):
# a janela so usa outra borda quando nenhuma dessas cabe com o nucleo (Edges.fit, em camadas)
GOOD_STARTS = ("frase", "inicio_do_video", "silencio")
GOOD_ENDS = ("frase", "frase_colada", "fim_do_video", "silencio")


def start_kind_ok(kind: str | None) -> bool | None:
    """A borda de inicio gravada ("frase+nome", "oracao", "fala_em_andamento"...) comeca numa frase com contexto?
    None quando nao se sabe (corte antigo sem o registro)."""
    if not kind:
        return None
    base, _, note = str(kind).partition("+")
    if "pronome" in note:
        return False  # "Só que nessa ficou público": comeca na frase, mas sem dizer de quem se fala
    if base in GOOD_STARTS:
        return True
    # "e a Barbara Streisand, ela tinha uma casa": oracao que apresenta alguem pelo nome (a transcricao nao pos o
    # ponto antes) e comeco de frase na pratica; "porque muitas vezes a gente..." nao e
    return base == "oracao" and "nome" in note


def end_kind_ok(kind: str | None) -> bool | None:
    if not kind:
        return None
    return str(kind).partition("+")[0] in GOOD_ENDS
PRONOUN_COST = 15.0  # comeco com pronome sem antecedente ("ela tinha", "nessa ficou", "então ela")
LATE_PRONOUN_COST = 6.0  # "ela"/"dele" nos primeiros segundos antes de qualquer nome ("...era dela")
NAME_BONUS = 5.0  # comeco que apresenta alguem/algo pelo nome ("E a Barbara Streisand")

CLAUSE_STARTERS = {"e", "mas", "so", "entao", "ai", "quando", "porque", "agora", "tipo", "olha", "sabe", "cara",
                   "mano", "bom", "enfim", "depois", "dai", "inclusive", "alias", "ou", "pois", "porem", "se",
                   "eu", "a", "o", "os", "as", "no", "na", "isso", "esse", "essa"}
LEAD_SKIP = {"e", "mas", "so", "que", "entao", "ai", "dai", "tipo", "ne", "cara", "mano", "meu", "velho", "bom",
             "olha", "pois", "porem", "alias", "sim", "nao"}
ANAPHORIC = {"ele", "ela", "eles", "elas", "dele", "dela", "deles", "delas", "isso", "disso", "nisso", "nessa",
             "nesse", "nessas", "nesses", "dessa", "desse", "aquilo", "aquele", "aquela", "naquilo", "lhe"}
THIRD_PERSON = {"ele", "ela", "eles", "elas", "dele", "dela", "deles", "delas"}
NAME_WINDOW = 6.0  # segundos do comeco em que se procura quem e citado primeiro (nome ou pronome)
DANGLING_END = {"o", "a", "os", "as", "de", "do", "da", "dos", "das", "e", "que", "um", "uma", "no", "na", "em",
                "pra", "para", "com", "por", "mas", "se", "ou", "meu", "minha", "seu", "sua", "nos", "nas", "pelo",
                "pela", "ao", "the", "and", "of", "to"}
NOT_NAMES = {"eu", "ai", "a", "o", "e", "e", "mas", "entao", "so", "isso", "agora", "sim", "nao", "tipo", "olha",
             "mano", "cara", "gente", "chat", "pessoal", "galera", "voce", "ele", "ela", "eles", "elas", "nos", "que",
             "deus", "nossa", "senhor", "senhora", "caramba", "mds", "pqp", "vai", "vamo", "vamos", "bora",
             "meu", "minha", "nao", "sim", "ok", "kkk", "kkkk", "haha", "the", "what", "god", "oh"}
TAG_ENDS = {"entendeu", "ne", "ta", "certo", "sabe", "viu", "beleza", "ok", "sacou", "concorda", "percebe",
            "entende"}
ASK_LEADS = (("eu", "pergunto"), ("eu", "te", "pergunto"), ("minha", "pergunta"), ("a", "pergunta", "e"),
             ("pergunto", "para"), ("pergunto", "pra"), ("queria", "te", "perguntar"), ("eu", "queria", "perguntar"),
             ("deixa", "eu", "te", "perguntar"), ("te", "pergunto"))
QUESTION_MIN_WORDS = 6
ANSWER_MIN_S = 6.0  # a resposta tem pelo menos uma frase que termina 6 s depois da pergunta
ANSWER_NEXT_S = 8.0  # e a frase seguinte, se terminar ate 8 s depois


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _tok(text: str) -> str:
    found = re.findall(r"[a-z0-9]+", _fold(text))
    return found[0] if found else ""


def _ends_sentence(text: str) -> bool:
    return str(text).rstrip().rstrip("\"'”’)").endswith((".", "!", "?", "…"))


def _lead(text: str) -> str:
    return str(text).lstrip(" \"'“‘(¿¡-")[:1]


def _energy_curve(energy) -> tuple[list[float] | None, float]:
    """(volume em dB por amostra, amostras por segundo) dos sinais, ou (None, 0) se nao houver curva usavel."""
    if energy is None:
        return None, 0.0
    try:
        if isinstance(energy, tuple):
            rms, rate = energy
        else:
            rms, rate = getattr(energy, "rms_db"), getattr(energy, "rate")
        rate = float(rate)
        rms = [float(x) for x in rms]
    except Exception:  # noqa: BLE001
        return None, 0.0
    if rate <= 0 or not rms:
        return None, 0.0
    return rms, rate


@dataclass
class Edge:
    t: float  # inicio (t0) ou fim (t1) da palavra; numa borda em silencio, o proprio instante
    kind: str
    points: float
    pad: float  # folga cheia possivel (limitada pela palavra vizinha)
    idx: int = -1  # indice da palavra (-1: borda em silencio)
    note: str = ""
    ok: bool = True  # comeca/termina numa frase (GOOD_STARTS/GOOD_ENDS, sem pronome solto)


@dataclass
class Fit:
    start: float
    end: float
    start_kind: str
    end_kind: str
    points: float  # pontos das bordas (0 = comeco e fim de frase ideais)
    notes: list[str] = field(default_factory=list)
    question: bool = False  # a janela foi estendida ate a resposta de uma pergunta
    # bordas escolhidas (para o encaixe no vale de energia); fora da comparacao e do repr
    s_edge: Edge | None = field(default=None, repr=False, compare=False)
    e_edge: Edge | None = field(default=None, repr=False, compare=False)

    @property
    def duration(self) -> float:
        return self.end - self.start


class Edges:
    """Pontos de corte de uma transcricao (uma vez por selecao) e o ajuste de bordas de cada janela."""

    def __init__(self, tr, total: float, min_duration: float, max_duration: float, energy=None,
                 ideal_max: float | None = None):
        """`energy`: os sinais do video (objeto com rms_db e rate, ou a tupla (rms_db, rate)), no mesmo tempo da
        transcricao. Sem ele, usa o `sig` de quem chamou (select_clips) se houver; senao as bordas ficam so pelos
        tempos das palavras, como antes."""
        self.total = float(total)
        self.min_duration = float(min_duration)
        self.max_duration = float(max_duration)
        # duracao ideal do jogo (GTA VI: 35 s); None = sem faixa ideal (os outros jogos e conteudos)
        self.ideal_max = float(ideal_max) if ideal_max and 0 < float(ideal_max) < self.max_duration else None
        self.rms, self.rate = _energy_curve(energy)
        words: list[dict] = []
        for seg in tr.segments:
            for i, w in enumerate(seg.get("words", []) or []):
                if float(w["t0"]) >= self.total:
                    continue
                words.append({"t0": float(w["t0"]), "t1": min(self.total, float(w["t1"])), "text": str(w["text"]),
                              "seg_first": i == 0})
        words.sort(key=lambda w: w["t0"])
        self.words = words
        self.toks = [_tok(w["text"]) for w in words]
        self.starts: list[Edge] = []
        self.ends: list[Edge] = []
        n = len(words)
        for i, w in enumerate(words):
            e = self._start_edge(i)
            # fala que ja estava em andamento no comeco do video-fonte nunca abre um corte: o comeco da frase ficou
            # fora do recorte ("Mas o desafio é como trazer essas famílias, né?" continua a frase de 10 s antes,
            # corte 12 da claude-v3); era so penalidade e a janela da IA passava com ela
            if e is not None and e.kind != "fala_em_andamento":
                self.starts.append(e)
            e = self._end_edge(i)
            if e is not None:
                self.ends.append(e)
        # frases (indices de palavra), para achar perguntas e respostas
        self.sentences: list[tuple[int, int]] = []
        a = 0
        for i in range(n):
            last = i == n - 1
            brk = _ends_sentence(words[i]["text"])
            if not last and not brk:
                nxt = words[i + 1]
                brk = nxt["t0"] - words[i]["t1"] > LONG_PAUSE or (
                    nxt["seg_first"] and (_lead(nxt["text"]).isupper() or _lead(nxt["text"]).isdigit()))
            if brk or last:
                self.sentences.append((a, i))
                a = i + 1
        # fim da frase que ja estava em andamento quando o video-fonte comecou (0 se nao havia fala em andamento)
        self.in_progress_end = 0.0
        if words and words[0]["t0"] <= SOURCE_START and self.sentences:
            self.in_progress_end = words[self.sentences[0][1]]["t1"]
            # nem no meio dela ("..., né?" depois de uma virgula): o comeco dessa frase nao esta no video
            self.starts = [e for e in self.starts if e.t >= self.in_progress_end - 1e-6]

    # ------------------------------------------------------------------ pontos de corte
    def _gap_before(self, i: int) -> float:
        return self.words[i]["t0"] - self.words[i - 1]["t1"] if i > 0 else self.words[i]["t0"]

    def _gap_after(self, i: int) -> float:
        if i + 1 < len(self.words):
            return self.words[i + 1]["t0"] - self.words[i]["t1"]
        return self.total - self.words[i]["t1"]

    def _start_edge(self, i: int) -> Edge | None:
        w = self.words[i]
        gap = self._gap_before(i)
        pad = max(0.0, min(PAD_IN, gap - EDGE_GAP)) if i > 0 else min(PAD_IN, w["t0"])
        lead = _lead(w["text"])
        if i == 0:
            kind = "inicio_do_video" if w["t0"] > SOURCE_START else "fala_em_andamento"
        else:
            prev = self.words[i - 1]["text"].rstrip()
            if _ends_sentence(prev):
                kind = "frase"
            elif w["seg_first"] and (lead.isupper() or lead.isdigit()):
                kind = "frase"
            elif self.toks[i] in CLAUSE_STARTERS and (gap >= CLAUSE_PAUSE or w["seg_first"]
                                                      or prev.endswith((",", ";", ":"))):
                kind = "oracao"
            elif gap >= LONG_PAUSE:
                kind = "pausa"
            elif gap >= CLAUSE_PAUSE or w["seg_first"] or prev.endswith((",", ";", ":")):
                kind = "trecho"
            elif gap >= 0.25:
                kind = "palavra"
            else:
                return None
        points = START_POINTS[kind]
        notes = []
        # pronome sem antecedente logo no comeco ("ela tinha uma casa", "só que nessa ficou público")
        j = i
        while j < min(len(self.words), i + 4) and self.toks[j] in LEAD_SKIP:
            j += 1
        pron = j < len(self.words) and self.toks[j] in ANAPHORIC and self.words[j]["t0"] - w["t0"] < 3.0
        # nos primeiros segundos: quem aparece primeiro, o nome de alguem/algo ("E a Barbara Streisand, ela tinha")
        # ou um "ela"/"dele" sem ninguem citado antes ("agora sim sabendo que uma das mansões era dela")
        named = False
        for k in range(i, len(self.words)):
            if self.words[k]["t0"] - w["t0"] > NAME_WINDOW or (k > i and _ends_sentence(self.words[k - 1]["text"])):
                break  # so a primeira frase: "Tem um cara ali. Vou esperar ele sair" ja disse quem e "ele"
            if k > i and _lead(self.words[k]["text"]).isupper() and self.toks[k] not in NOT_NAMES \
                    and len(self.toks[k]) > 2 and not _ends_sentence(self.words[k - 1]["text"]):
                named = True
                break
            if self.toks[k] in THIRD_PERSON:
                pron = True
                break
        first_pron = j < len(self.words) and self.toks[j] in ANAPHORIC and self.words[j]["t0"] - w["t0"] < 3.0
        if pron:
            points -= PRONOUN_COST if first_pron else LATE_PRONOUN_COST
            notes.append("pronome")
        elif named:
            points += NAME_BONUS
            notes.append("nome")
        note = "+".join(notes)
        return Edge(t=w["t0"], kind=kind, points=points, pad=pad, idx=i, note=note,
                    ok=bool(start_kind_ok(kind + (f"+{note}" if note else ""))))

    def _end_edge(self, i: int) -> Edge | None:
        w = self.words[i]
        last = i == len(self.words) - 1
        gap = self._gap_after(i)
        text = w["text"].rstrip()
        if last and w["t1"] > self.total - SOURCE_EDGE:
            return None  # a fala vai ate a borda do video-fonte: o fim da frase ficou de fora do recorte
        pad = max(0.0, min(PAD_OUT, gap - EDGE_GAP)) if not last else max(0.0, min(PAD_OUT, gap))
        nxt = self.words[i + 1] if not last else None
        seg_break = nxt is not None and nxt["seg_first"] and (_lead(nxt["text"]).isupper()
                                                               or _lead(nxt["text"]).isdigit())
        if _ends_sentence(text) or (not last and seg_break):
            kind = "frase"
            if not last and gap < GLUED_GAP:
                kind = "frase_colada"
                pad = max(0.0, min(PAD_OUT, gap / 2))  # no meio do respiro: nao leva o comeco da palavra seguinte
        elif last:
            kind = "fim_do_video" if self.toks[i] not in DANGLING_END else "palavra"
        elif self.toks[i] in DANGLING_END:
            return None  # "...e" / "...de": termina pendurado
        elif text.endswith((",", ";", ":")):
            if gap < 0.25:
                return None
            kind = "virgula"  # "...dando esse exemplo," com a enumeracao continuando: respiro, nao fim de frase
        elif gap >= LONG_PAUSE:
            kind = "pausa"
        elif gap >= CLAUSE_PAUSE:
            kind = "pausa_curta"
        elif gap >= 0.25:
            kind = "palavra"
        else:
            return None
        return Edge(t=w["t1"], kind=kind, points=END_POINTS[kind], pad=pad, idx=i, ok=kind in GOOD_ENDS)

    def _speech_at(self, t: float, margin: float = 0.15) -> bool:
        return any(w["t0"] - margin < t < w["t1"] + margin for w in self.words if w["t0"] < t + 2 and w["t1"] > t - 2)

    def _silent_start(self, t: float) -> Edge | None:
        if self._speech_at(t) or t < self.in_progress_end:
            return None  # dentro da frase que ja estava em andamento no comeco do video
        nxt = next((e for e in self.starts if e.t >= t), None)
        near = nxt is not None and nxt.t - t < 2.0
        pts = nxt.points if near else 0.0
        ok = nxt.ok if near else True
        # silencio logo antes de um comeco ruim ("porque...", pronome solto) herda o defeito dele
        return Edge(t=t, kind="silencio" if ok else f"silencio>{nxt.kind}", points=pts, pad=0.0, ok=ok,
                    note=nxt.note if near else "")

    def _silent_end(self, t: float) -> Edge | None:
        if self._speech_at(t):
            return None
        before = [w for w in self.words if w["t1"] <= t]
        if before and before[-1]["t1"] > self.total - SOURCE_EDGE and t >= self.total - 0.05 and \
                before[-1] is self.words[-1]:
            return None
        prev = next((e for e in reversed(self.ends) if e.t <= t), None)
        near = prev is not None and t - prev.t < 2.0
        pts = prev.points if near else 0.0
        ok = prev.ok if near else True
        if before and t - before[-1]["t1"] < 2.0 and (prev is None or prev.idx != self.words.index(before[-1])):
            pts = END_POINTS["palavra"]  # fala que termina pendurada logo antes do silencio
            ok = False
        kind = "silencio" if ok else f"silencio>{prev.kind if near and not prev.ok else 'palavra'}"
        return Edge(t=t, kind=kind, points=pts, pad=0.0, ok=ok)

    # ------------------------------------------------------------------ escolha
    def fit(self, desired: tuple[float, float], core: tuple[float | None, float | None] = (None, None), *,
            lo: float | None = None, hi: float | None = None, blocked: list[tuple[float, float]] | None = None,
            peaks: list[float] | None = None, max_duration: float | None = None) -> Fit | None:
        """Melhor janela perto de `desired` que contem o nucleo `core`, sem cruzar `blocked`. None se nao houver."""
        maxd = float(max_duration or self.max_duration)
        ds, de = float(desired[0]), float(desired[1])
        cs, ce = core
        if cs is not None and ce is not None and cs > ce:
            cs, ce = ce, cs
        if cs is not None and cs < self.in_progress_end:
            # o contexto pedido cai na frase que ja estava em andamento no comeco do video (a IA citou a linha 0 do
            # recorte da marca): o corte comeca no primeiro comeco de frase depois dela
            nxt = next((e for e in self.starts if e.t >= self.in_progress_end - 0.05), None)
            if nxt is None or (ce is not None and nxt.t >= ce):
                return None
            cs = nxt.t
        # a busca vai alem da janela desejada ate onde a duracao maxima deixa a partir do nucleo: o fim de frase
        # mais proximo pode estar depois da janela da marca (o "mais." de "complicar ela ainda mais.")
        lo_s = max(0.0, min(ds - SEARCH_BEFORE, (ce if ce is not None else de) - maxd),
                   lo if lo is not None else 0.0)
        hi_e = min(self.total, max(de + SEARCH_AFTER, (cs if cs is not None else ds) + maxd),
                   hi if hi is not None else self.total)
        if cs is not None:
            lo_s = min(lo_s, max(0.0, cs - 1.0, lo if lo is not None else 0.0))
        if ce is not None:
            hi_e = max(hi_e, min(self.total, ce + 1.0, hi if hi is not None else self.total))
        s_hi = cs + 0.05 if cs is not None else de - 1.0
        e_lo = ce - 0.05 if ce is not None else ds + 1.0
        starts = [e for e in self.starts if lo_s - 1e-6 <= e.t <= s_hi]
        ends = [e for e in self.ends if e_lo <= e.t <= hi_e + 1e-6]
        # bordas em silencio (lance sem fala): a propria borda desejada, ou a que faz a janela caber na duracao
        t_s = {ds, de - maxd} | ({ce - maxd} if ce is not None else set()) | ({cs} if cs is not None else set())
        t_e = {de, ds + maxd} | ({cs + maxd} if cs is not None else set()) | ({ce} if ce is not None else set())
        for t in sorted(t_s):
            if lo_s - 1e-6 <= t <= s_hi + 1e-6:
                e = self._silent_start(max(0.0, t))
                if e is not None:
                    starts.append(e)
        for t in sorted(t_e):
            if e_lo - 1e-6 <= t <= hi_e + 1e-6:
                e = self._silent_end(min(self.total, t))
                if e is not None:
                    ends.append(e)
        if not starts or not ends:
            return None
        ends.sort(key=lambda e: e.t)
        blocked = [(float(a), float(b)) for a, b in (blocked or []) if b > a]
        peaks_in = [p for p in (peaks or []) if ds <= p <= de]
        # em camadas: comeco e fim de frase; senao so o fim de frase; senao so o comeco; senao o melhor que houver.
        # Antes "oracao" (-6) era so penalidade e um corte que comecava em "porque muitas vezes a gente não se
        # comove" ganhava de um que comecava na frase (claude-v3, ordem inversa)
        # a tolerancia de OVER_TOL (encolher a janela) so entra quando nada cabe sem ela: antes vetava o corte
        for tol in (0.0, OVER_TOL):
            for need_s, need_e in ((True, True), (False, True), (True, False), (False, False)):
                res = self._best(ds, de, maxd, blocked, peaks_in, lo, hi,
                                 [s for s in starts if s.ok or not need_s], [e for e in ends if e.ok or not need_e],
                                 tol=tol)
                if res is not None:
                    return self._snap(res, maxd, blocked, lo, hi)
        return None

    # ------------------------------------------------------------------ vale de energia do audio
    def _db(self, t: float) -> float | None:
        if self.rms is None:
            return None
        i = int(t * self.rate)
        if i < 0 or i >= len(self.rms):
            return None
        return self.rms[i]

    def _valley(self, t: float, lo: float, hi: float, late_side: int) -> float:
        """O instante mais proximo de `t` em [lo, hi] (no maximo SNAP_RANGE) com o audio em vale. `late_side`: +1
        quando andar para depois de `t` e o lado natural (fim do corte), -1 quando e andar para antes (comeco).
        Devolve `t` se ele ja esta em silencio, se nao ha curva ou se nao ha vale perto."""
        level = self._db(t)
        if level is None or level <= QUIET_DB:
            return t
        lo, hi = max(lo, t - SNAP_RANGE, 0.0), min(hi, t + SNAP_RANGE, self.total)
        if hi < lo:
            return t
        cands: list[tuple[float, float]] = []  # (instante no meio da amostra, dB)
        for i in range(max(0, int(lo * self.rate) - 1), min(len(self.rms), int(hi * self.rate) + 2)):
            c = (i + 0.5) / self.rate
            if lo - 1e-6 <= c <= hi + 1e-6:
                cands.append((c, self.rms[i]))
        if not cands:
            return t

        def cost(c: float) -> float:
            d = abs(c - t)
            return d if (c - t) * late_side >= 0 else d * SNAP_LATE_COST

        # o silencio mais fundo perto ganha do raso colado na fala: 0,25 s a mais custa 5 dB (no corte 13 do felps a
        # amostra 208,75-209,0 tem -36 dB, ainda com o fim do "mar"; a 209,0-209,25, -48 dB, e o respiro)
        quiet = [(c, db) for c, db in cands if db <= QUIET_DB]
        if quiet:
            return min(quiet, key=lambda x: x[1] + 20.0 * cost(x[0]))[0]
        c, db = min(cands, key=lambda x: (x[1], cost(x[0])))
        return c if db <= level - VALLEY_DROP else t

    def _snap(self, res: Fit, maxd: float, blocked: list[tuple[float, float]], lo: float | None,
              hi: float | None) -> Fit:
        """Encaixa o fim (e depois o comeco) no vale de energia mais proximo, sem passar da duracao maxima, dos
        trechos bloqueados, de lo/hi e da fala vizinha (o fim nunca vai para antes do fim da ultima palavra)."""
        if self.rms is None:
            return res
        a, b = res.start, res.end
        e, s = res.e_edge, res.s_edge
        # fim: para depois ate o vale (palavra colada na seguinte pelo Whisper); para antes so ate o fim da palavra
        lo_b = min(b, max(e.t, b - SNAP_RANGE)) if e is not None and e.idx >= 0 else b - SNAP_RANGE
        hi_b = min(self.total, a + maxd)
        if hi is not None:
            hi_b = min(hi_b, max(hi, b))
        nxt_block = [x for x, y in blocked if x >= b - 0.01]
        if nxt_block:
            hi_b = min(hi_b, min(nxt_block))
        lo_b = max(lo_b, a + 1.0)
        b2 = self._valley(b, lo_b, max(hi_b, b), +1)
        # comeco: para antes ate o vale; para depois so um pouco dentro da primeira palavra
        hi_a = max(a, min(s.t + START_SNAP_INTO_WORD, a + SNAP_RANGE)) if s is not None and s.idx >= 0 \
            else a + SNAP_RANGE
        lo_a = max(0.0, b2 - maxd, self.in_progress_end if a >= self.in_progress_end else 0.0)
        if lo is not None:
            lo_a = max(lo_a, min(lo, a))
        prv_block = [y for x, y in blocked if y <= a + 0.01]
        if prv_block:
            lo_a = max(lo_a, max(prv_block))
        if s is not None and s.idx > 0:
            lo_a = max(lo_a, self.words[s.idx - 1]["t1"])  # nao leva o fim da palavra anterior
        hi_a = min(hi_a, b2 - 1.0)
        a2 = self._valley(a, min(lo_a, a), hi_a, -1)
        if abs(a2 - a) < 0.005 and abs(b2 - b) < 0.005:
            return res
        res.start, res.end = round(a2, 2), round(b2, 2)
        if res.end - res.start > maxd + 1e-6:
            res.end = round(res.start + maxd, 2)
        res.notes.append("bordas encaixadas no silêncio do áudio")
        return res

    def _trim_split(self, a: float, b: float, excess: float) -> tuple[float, float]:
        """Quanto tirar do comeco e do fim para encolher `excess` s: onde o audio estiver mais baixo nos dois pontos;
        sem curva, metade de cada lado."""
        half = (excess / 2, excess / 2)
        if self.rms is None:
            return half
        best, best_v = half, None
        steps = max(1, int(excess / 0.05))
        for k in range(steps + 1):
            x = excess * k / steps
            da, db_ = self._db(a + x), self._db(b - (excess - x))
            if da is None or db_ is None:
                continue
            # menos pontos de corte em cima de som alto; depois o mais baixo; depois tirar menos do lado mais alto
            v = ((da > QUIET_DB) + (db_ > QUIET_DB), da + db_, x if da >= db_ else excess - x)
            if best_v is None or v < best_v:
                best, best_v = (x, excess - x), v
        return best

    def _best(self, ds, de, maxd, blocked, peaks_in, lo, hi, starts, ends, tol: float = 0.0) -> Fit | None:
        best: tuple[float, Fit] | None = None
        for s in starts:
            pin_full = s.pad
            pin_min = min(MIN_PAD_IN, pin_full)
            for e in ends:
                if e.t <= s.t + 1.0:
                    continue
                pout_full = e.pad
                pout_min = min(MIN_PAD_OUT, pout_full)
                a_min, b_min = max(0.0, s.t - pin_min), min(self.total, e.t + pout_min)
                trimmed = 0.0
                if b_min - a_min > maxd + 1e-6:
                    a, b = max(0.0, s.t), min(self.total, e.t)
                    if tol <= 0 or b - a > maxd + tol + 1e-6:
                        break  # os fins seguintes so aumentam
                    # passa por pouco: sem folgas e, se ainda passar, encolhe ate OVER_TOL (no audio mais baixo)
                    # em vez de vetar a janela inteira; comeco e fim continuam na mesma frase
                    excess = (b - a) - maxd
                    if excess > 0:
                        ta, tb = self._trim_split(a, b, excess)
                        a, b = a + ta, b - tb
                        trimmed = excess
                    else:
                        b = min(b - excess, e.t + pout_full)
                        a = max(a - (maxd - (b - a)), s.t - pin_full, 0.0)
                else:
                    a, b = max(0.0, s.t - pin_full), min(self.total, e.t + pout_full)
                    excess = (b - a) - maxd
                    if excess > 0:
                        cut = min(excess, b - b_min)
                        b -= cut
                        excess -= cut
                        if excess > 0:
                            a += min(excess, a_min - a)
                if lo is not None and a < lo - 0.02:
                    a = max(a, min(lo, s.t))
                if hi is not None and b > hi + 0.02:
                    b = min(b, max(hi, e.t))
                if any(min(b, y) - max(a, x) > 0.01 for x, y in blocked):
                    continue
                dur = b - a
                inter = max(0.0, min(b, de) - max(a, ds))
                score = inter - OUTSIDE_BEFORE * max(0.0, ds - a) - OUTSIDE_AFTER * max(0.0, b - de)
                score += s.points + e.points
                score -= PEAK_MISS * sum(1 for p in peaks_in if not a <= p <= b)
                score -= SHORT_COST * max(0.0, self.min_duration - dur)
                score -= TRIM_COST * trimmed
                if best is None or score > best[0] + 1e-9:
                    ra, rb = round(a, 2), round(b, 2)
                    if rb - ra > maxd + 1e-6:
                        rb = round(ra + maxd, 2)  # o arredondamento nao passa da duracao maxima
                    fit = Fit(start=ra, end=rb,
                              start_kind=s.kind + (f"+{s.note}" if s.note else ""), end_kind=e.kind,
                              points=round(s.points + e.points, 1), s_edge=s, e_edge=e)
                    if trimmed > 0.005:
                        fit.notes.append(f"encolhido {trimmed:.1f} s para caber na duração máxima")
                    best = (score, fit)
        return best[1] if best else None


    # ------------------------------------------------------------------ pergunta e resposta
    def _is_question(self, a: int, b: int, *, lead_only: bool = False) -> bool:
        toks = [t for t in self.toks[a:b + 1] if t]
        if any(tuple(toks[:len(lead)]) == lead for lead in ASK_LEADS) or any(
                tuple(toks[k:k + len(lead)]) == lead for lead in ASK_LEADS[:2] for k in range(min(4, len(toks)))):
            return True
        if lead_only:
            return False
        text = self.words[b]["text"].rstrip()
        if not text.endswith("?") or len(toks) < QUESTION_MIN_WORDS:
            return False
        if toks and toks[-1] in TAG_ENDS:
            return False  # "..., entendeu?" / "..., né?": pergunta de muleta, nao espera resposta
        if len(toks) >= 2 and toks[-2:] in (["nao", "e"], ["nao", "foi"], ["nao", "eh"]):
            return False
        return True

    def unanswered(self, start: float, end: float) -> tuple[float, float] | None:
        """(inicio da pergunta, fim da resposta) quando a janela tem uma pergunta sem a resposta: pergunta na parte
        final com pouca fala depois dela, ou uma pergunta feita logo depois do fim ("Eu pergunto para você...").
        None se nao houver, ou se a resposta nao for achada."""
        dur = max(0.1, end - start)
        for k, (a, b) in enumerate(self.sentences):
            ta, tb = self.words[a]["t0"], self.words[b]["t1"]
            inside = ta >= start - 0.2 and tb <= end + 0.2
            right_after = end - 0.2 < ta <= end + 4.0
            if not inside and not right_after:
                continue
            if inside:
                if tb < start + 0.4 * dur or not self._is_question(a, b):
                    continue
                after = [w for w in self.words[b + 1:] if w["t0"] < end]
                talk = (after[-1]["t1"] - after[0]["t0"]) if after else 0.0
                if talk >= ANSWER_MIN_S:
                    continue
            elif not (self._is_question(a, b, lead_only=True) or (self._is_question(a, b) and b - a + 1 >= 8)):
                continue
            # a pergunta pode continuar na frase seguinte ("... educação. Indo além de ...")
            ans = None
            for a2, b2 in self.sentences[k + 1:]:
                t_end = self.words[b2]["t1"]
                if t_end >= tb + ANSWER_MIN_S:
                    ans = t_end
                    nxt = next(((x, y) for x, y in self.sentences if x > b2), None)
                    if nxt is not None and self.words[nxt[1]]["t1"] <= t_end + ANSWER_NEXT_S \
                            and self.words[nxt[0]]["t0"] - t_end < 1.5:
                        ans = self.words[nxt[1]]["t1"]
                    break
            if ans is None or ans > self.total - SOURCE_EDGE:
                return (ta, self.total)  # a resposta nao esta no video
            return (ta, ans)
        return None

    def orphan_answer(self, start: float, end: float) -> float | None:
        """Inicio da pergunta quando a janela comeca logo depois dela (a resposta sem a pergunta: "A participação das
        famílias é fundamental" sem "Eu pergunto para você qual é a importância..."). None se nao for o caso."""
        for k, (a, b) in enumerate(self.sentences):
            tb = self.words[b]["t1"]
            if tb > start + 0.6:
                break
            if tb < start - 4.0:
                continue
            # a pergunta pode ter uma frase de complemento depois dela ("Indo além de inteligência artificial...")
            for a0, b0 in (self.sentences[max(0, k - 1):k + 1])[::-1]:
                if self.words[b0]["t1"] >= start - 12.0 and (self._is_question(a0, b0, lead_only=True)
                                                             or self._is_question(a0, b0)):
                    return self.words[a0]["t0"]
        return None

    def fit_window(self, desired: tuple[float, float], core: tuple[float | None, float | None] = (None, None),
                   **kw) -> tuple[Fit | None, str]:
        """fit() com as regras de pergunta e resposta. Devolve (janela, motivo do veto quando None)."""
        res, why = self._fit_window(desired, core, **kw)
        if res is None:
            return None, why
        return self._tighten(res, core, kw), ""

    def _tighten(self, res: Fit, core: tuple[float | None, float | None], kw: dict) -> Fit:
        """Janela acima da duracao ideal do jogo: tenta a menor que ainda tem o nucleo [contexto, fecho], comeca e
        termina em frase, leva os mesmos lances e nao deixa pergunta sem resposta. Sem uma assim, fica a original."""
        ideal = self.ideal_max
        if ideal is None or res.duration <= ideal + 0.5:
            return res
        cs, ce = core
        if res.question:
            # estendido ate a resposta: a pergunta e a resposta fazem parte do nucleo
            q = [w["t0"] for w in self.words if res.start - 0.1 <= w["t0"] <= res.end]
            cs = min(cs, q[0]) if cs is not None and q else cs
        tries = [ideal]
        if cs is not None and ce is not None and ideal < (ce - cs) + 2.0 < res.duration - 1.0:
            tries.append((ce - cs) + 2.0)  # o nucleo sozinho ja passa da ideal: tira so as sobras
        peaks_in = [p for p in (kw.get("peaks") or []) if res.start <= p <= res.end]
        for maxd in tries:
            if cs is not None and ce is not None:
                spare = max(0.0, maxd - (ce - cs))
                a, b = max(res.start, cs - 0.6 * spare), min(res.end, ce + 0.4 * spare)
                lack = maxd - (b - a)
                if lack > 0:
                    a2 = max(res.start, a - lack)
                    b = min(res.end, b + (lack - (a - a2)))
                    a = a2
                want = (a, b)
            else:
                want = (res.start, res.end)
            kw2 = dict(kw)
            kw2["max_duration"] = min(maxd, float(kw.get("max_duration") or self.max_duration))
            new = self.fit(want, (cs, ce), **kw2)
            if new is None or new.duration >= res.duration - 1.0 or new.duration < self.min_duration - 0.05:
                continue
            if any(n.startswith("encolhido") for n in new.notes):
                continue  # encolher corta fala: so vale quando nao ha outro jeito de caber no maximo
            if (new.s_edge is not None and not new.s_edge.ok and (res.s_edge is None or res.s_edge.ok)) or \
                    (new.e_edge is not None and not new.e_edge.ok and (res.e_edge is None or res.e_edge.ok)):
                continue  # borda pior que a original (frase cortada no meio)
            if any(not new.start <= p <= new.end for p in peaks_in):
                continue  # perderia o lance
            if self.orphan_answer(new.start, new.end) is not None or self.unanswered(new.start, new.end) is not None:
                continue
            new.question = res.question
            new.notes = [*res.notes, *new.notes,
                         f"aparado de {res.duration:.0f} s para a duração ideal do jogo (até {ideal:.0f} s)"]
            return new
        return res

    def _fit_window(self, desired: tuple[float, float], core: tuple[float | None, float | None] = (None, None),
                    **kw) -> tuple[Fit | None, str]:
        res = self.fit(desired, core, **kw)
        if res is None:
            return None, "o núcleo do corte não cabe com começo e fim de frase"
        q0 = self.orphan_answer(res.start, res.end)
        if q0 is not None and q0 < res.start - 0.5 and (kw.get("lo") is None or q0 >= kw["lo"]):
            cs, ce = core
            new = self.fit((min(desired[0], q0), desired[1]), (min(q0, cs) if cs is not None else q0, ce), **kw)
            if new is None:
                return None, "resposta sem a pergunta (com a pergunta passa do limite de duração)"
            new.notes.append("começa na pergunta que a fala responde")
            core, desired, res = (min(q0, cs) if cs is not None else q0, ce), (min(desired[0], q0), desired[1]), new
        q = self.unanswered(res.start, res.end)
        if q is None:
            return res, ""
        q_start, ans_end = q
        if ans_end >= self.total - 0.01:
            return None, "pergunta sem a resposta (a resposta não está no vídeo)"
        cs, ce = core
        new_core = (min(q_start, cs) if cs is not None else min(q_start, res.start + 0.4),
                    max(ans_end, ce) if ce is not None else ans_end)
        kw2 = dict(kw)
        if kw2.get("hi") is not None:
            kw2["hi"] = max(kw2["hi"], ans_end + PAD_OUT)
        res2 = self.fit((min(desired[0], res.start), max(desired[1], ans_end)), new_core, **kw2)
        if res2 is None:
            return None, "pergunta sem a resposta (com a resposta passa do limite de duração)"
        res2.question = True
        res2.notes.append("estendido até a resposta da pergunta")
        return res2, ""
