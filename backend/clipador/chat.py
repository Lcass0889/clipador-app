"""Chat da live como sinal de selecao.

Os momentos que viram corte se concentram onde o chat explode (risadas, "KEKW", "KKKKK", spam de emote):
a propria Twitch passou a destacar os picos de chat na linha do tempo do VOD para isso. O Clipador nao baixa
nada das plataformas; o usuario anexa o arquivo do chat que ele mesmo exportou da live.

Formatos aceitos:
- TwitchDownloader (JSON): {"comments": [{"content_offset_seconds": 12.3, "message": {"body": "..."}}]}
- chat-downloader (JSON): [{"time_in_seconds": 12.3, "message": "..."}]
- yt-dlp live_chat.json (uma linha JSON por mensagem, com videoOffsetTimeMsec)
- texto com o tempo desde o inicio da live no comeco da linha: "[1:02:03] usuario: mensagem"
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

MAX_BYTES = 300 * 1024 * 1024
MAX_TEXT = 200
# o chat reage depois do acontecimento: atraso da transmissao + tempo de ler e digitar. Em VODs da Twitch o pico
# do chat vem ~20-25 s depois do inicio do lance (estudo com Dota 2); com player de baixa latencia, menos.
CHAT_LAG_S = 18.0
WINDOW_S = 10.0
BASELINE_S = 300.0

# risada e espanto em pt-BR e nos emotes mais comuns da Twitch/Kick
LAUGH_RE = re.compile(
    r"(k{4,}|(?:ha){3,}|(?:he){3,}|(?:rs){2,}|kekw|omegalul|lul\b|lmao|lmfao|icant|😂|🤣|💀)", re.IGNORECASE)
HYPE_RE = re.compile(r"(pog|poggers|pogchamp|w{3,}|insano|absurd|monka|😱|🔥|!{3,}|\?{3,}|caralh|sinistr|"
                     r"\bmds\b|meu deus|\bpqp\b|n[aã]o acredito|o{4,}|woah)", re.IGNORECASE)
# spam de emote ("cellA cellA cellA", "KEKW KEKW"): a mesma palavra repetida e a reacao do chat da Twitch
EMOTE_SPAM_RE = re.compile(r"^\s*(\S{2,})(?:\s+\1){1,}\s*$")
TEXT_TS_RE = re.compile(r"^\s*\[?(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?\]?\s+(.*)$")


class ChatError(ValueError):
    pass


@dataclass
class ChatSignal:
    rate: int
    activity: np.ndarray  # excesso de mensagens sobre o normal da propria live (0 = normal)
    per10s: np.ndarray  # mensagens nos 10 s em volta (ja descontado o atraso)
    laugh: np.ndarray  # fracao das mensagens com risada (0..1)
    hype: np.ndarray  # fracao com espanto/hype (0..1)
    lag: float = CHAT_LAG_S  # atraso (s) ja descontado dos horarios das mensagens

    def at(self, t: float) -> dict:
        i = int(max(0.0, t) * self.rate)
        if not len(self.activity):
            return {}
        i = min(i, len(self.activity) - 1)
        lo, hi = max(0, i - self.rate * 3), min(len(self.activity), i + self.rate * 3 + 1)
        j = lo + int(np.argmax(self.per10s[lo:hi]))  # a atividade satura no teto; a contagem nao
        return {"chat_msgs_10s": int(round(float(self.per10s[j]))), "chat_risadas": round(float(self.laugh[j]), 2),
                "chat_hype": round(float(self.hype[j]), 2), "chat_excesso": round(float(self.activity[j]), 2)}


# ----------------------------------------------------------------------------- leitura dos arquivos
def _text_of_runs(runs: list) -> str:
    out = []
    for r in runs or []:
        if "text" in r:
            out.append(str(r["text"]))
        elif "emoji" in r:
            em = r["emoji"]
            label = (em.get("shortcuts") or [""])[0] or em.get("emojiId", "")
            out.append(str(label))
    return "".join(out)


def _from_ytdlp_line(obj: dict) -> tuple[float, str] | None:
    action = obj.get("replayChatItemAction") or {}
    offset = action.get("videoOffsetTimeMsec")
    if offset is None:
        return None
    for act in action.get("actions") or []:
        item = (act.get("addChatItemAction") or {}).get("item") or {}
        msg = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if msg:
            return float(offset) / 1000.0, _text_of_runs((msg.get("message") or {}).get("runs"))
    return None


def parse_chat(raw: bytes) -> tuple[list[tuple[float, str]], str]:
    """Le o arquivo exportado e devolve ([(segundos desde o inicio da live, texto)], formato)."""
    if len(raw) > MAX_BYTES:
        raise ChatError("O arquivo do chat passa de 300 MB.")
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        raise ChatError("O arquivo do chat está vazio.")
    out: list[tuple[float, str]] = []
    fmt = ""
    if text[0] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and isinstance(data.get("comments"), list):
            fmt = "TwitchDownloader"
            for c in data["comments"]:
                try:
                    t = float(c.get("content_offset_seconds"))
                except (TypeError, ValueError):
                    continue
                msg = c.get("message") or {}
                body = msg.get("body") if isinstance(msg, dict) else str(msg)
                out.append((t, str(body or "")))
        elif isinstance(data, list) and data and isinstance(data[0], dict) and (
                "time_in_seconds" in data[0] or "time_text" in data[0]):
            fmt = "chat-downloader"
            for c in data:
                try:
                    t = float(c.get("time_in_seconds"))
                except (TypeError, ValueError):
                    continue
                out.append((t, str(c.get("message") or "")))
        elif data is None and text[0] == "{":
            fmt = "yt-dlp live_chat"
            for line in text.splitlines():
                try:
                    got = _from_ytdlp_line(json.loads(line))
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if got:
                    out.append(got)
        elif isinstance(data, dict) and "replayChatItemAction" in data:
            fmt = "yt-dlp live_chat"
            got = _from_ytdlp_line(data)
            if got:
                out.append(got)
    if not fmt:
        fmt = "texto"
        for line in text.splitlines():
            m = TEXT_TS_RE.match(line)
            if not m:
                continue
            h, mi, s, frac, rest = m.groups()
            t = int(h or 0) * 3600 + int(mi) * 60 + int(s) + (float(f"0.{frac}") if frac else 0.0)
            out.append((float(t), rest))
    out = [(round(t, 2), body.strip()[:MAX_TEXT]) for t, body in out if t >= 0]
    if not out:
        raise ChatError("Não encontrei mensagens com horário nesse arquivo. Use o JSON exportado pelo "
                        "TwitchDownloader ou pelo chat-downloader, o live_chat.json do yt-dlp ou um texto com "
                        "[h:mm:ss] no início de cada linha.")
    out.sort(key=lambda m: m[0])
    return out, fmt


def align_to_video(messages: list[tuple[float, str]], duration: float) -> list[tuple[float, str]]:
    """Logs em hora do relogio (ex.: [21:05:13]) passam da duracao do video: o primeiro horario vira o zero."""
    if not messages or duration <= 0:
        return messages
    first, last = messages[0][0], messages[-1][0]
    if last > duration + 600 and last - first <= duration + 600:
        return [(round(t - first, 2), body) for t, body in messages]
    return messages


def save_chat(path: Path, messages: list[tuple[float, str]], fmt: str,
              history: list[tuple[float, str]] | None = None) -> None:
    """`history`: mensagens de antes do inicio do video (tempo negativo), so para medir o ritmo normal do chat. Um
    recorte curto da live (momento marcado, 80 s) inteiro dentro de um pico nao tem "normal" proprio: sem o que veio
    antes, o pico nao aparecia como pico."""
    data: dict = {"format": fmt, "messages": messages}
    if history:
        data["history"] = history
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def load_chat(path: Path) -> list[tuple[float, str]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return [(float(t), str(body)) for t, body in data.get("messages", [])]


def load_chat_history(path: Path) -> list[tuple[float, str]]:
    """Mensagens de antes do inicio do video gravadas junto (ver save_chat); vazio se nao houver."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [(float(t), str(body)) for t, body in data.get("history", []) or []]


def chat_summary(messages: list[tuple[float, str]], duration: float) -> dict:
    if not messages:
        return {}
    covered = messages[-1][0] - messages[0][0]
    # duracao ainda desconhecida (chat anexado antes da validacao do video): a cobertura e calculada depois
    return {"mensagens": len(messages), "inicio": messages[0][0], "fim": messages[-1][0],
            "cobertura": round(min(1.0, covered / duration), 3) if duration > 0 else None}


# ----------------------------------------------------------------------------- sinal
def chat_signal(messages: list[tuple[float, str]], duration: float, rate: int, *,
                lag: float = CHAT_LAG_S, history: list[tuple[float, str]] | None = None) -> ChatSignal | None:
    """Curvas do chat alinhadas ao video. `history` (tempo negativo): o chat de antes do video, que entra so na
    medida do ritmo normal (as curvas devolvidas continuam comecando no inicio do video)."""
    n = int(duration * rate) + 1
    if not messages or n < 2:
        return None
    pre = 0
    if history:
        first = min(float(t) for t, _ in history) - lag
        if first < 0:
            pre = int(min(BASELINE_S, -first) * rate)
    total = n + pre
    counts = np.zeros(total, dtype=np.float32)
    laughs = np.zeros(total, dtype=np.float32)
    hypes = np.zeros(total, dtype=np.float32)
    for t, body in [*(history or []), *messages]:
        i = int((t - lag) * rate) + pre
        if 0 <= i < total:
            counts[i] += 1
            if LAUGH_RE.search(body):
                laughs[i] += 1
            elif HYPE_RE.search(body) or EMOTE_SPAM_RE.match(body):
                hypes[i] += 1
    win = int(WINDOW_S * rate)
    per10 = _box(counts, win)
    span = total / rate
    base_win = int(min(BASELINE_S, max(30.0, span / 3)) * rate)
    # o "normal" nao conta o proprio pico por inteiro (acima do dobro da mediana + 4, a contagem e cortada): num
    # recorte curto, o pico inflava a media e deixava de parecer pico
    cap = 2.0 * float(np.median(per10)) + 4.0
    baseline = _box(np.minimum(per10, cap), base_win, mean=True)
    if pre:
        counts, laughs, hypes = counts[pre:], laughs[pre:], hypes[pre:]
        per10, baseline = per10[pre:], baseline[pre:]
    # excesso no estilo de uma contagem de Poisson: o mesmo +20 mensagens pesa mais numa live calma
    z = (per10 - baseline) / np.sqrt(baseline + 4.0)
    activity = np.clip(z / 3.0, -0.5, 2.5).astype(np.float32)
    safe = np.maximum(per10, 1.0)
    laugh_frac = _box(laughs, win) / safe
    hype_frac = _box(hypes, win) / safe
    return ChatSignal(rate=rate, activity=activity, per10s=per10.astype(np.float32),
                      laugh=np.clip(laugh_frac, 0, 1).astype(np.float32),
                      hype=np.clip(hype_frac, 0, 1).astype(np.float32), lag=float(lag))


def _box(x: np.ndarray, win: int, *, mean: bool = False) -> np.ndarray:
    """Soma (ou media) numa janela centrada, do mesmo tamanho da entrada mesmo quando a janela e maior que ela."""
    n = len(x)
    if n == 0:
        return x.astype(np.float32)
    win = max(1, min(int(win), n))
    acc = np.concatenate([[0.0], np.cumsum(x, dtype=np.float64)])
    idx = np.arange(n)
    lo = np.clip(idx - win // 2, 0, n)
    hi = np.clip(idx - win // 2 + win, 0, n)
    out = acc[hi] - acc[lo]
    if mean:
        out = out / np.maximum(hi - lo, 1)
    return out.astype(np.float32)


def blend_curve(curve: np.ndarray, chat: ChatSignal | None, weight: float = 0.4) -> np.ndarray:
    """Mistura o chat na curva de audio/movimento. Sem chat (ou trecho sem mensagens) a curva fica igual."""
    if chat is None or not len(curve):
        return curve
    act = np.zeros(len(curve), dtype=np.float32)
    m = min(len(curve), len(chat.activity))
    act[:m] = chat.activity[:m]
    return ((1 - weight) * curve + weight * act).astype(np.float32)


# ----------------------------------------------------------------------------- assunto do chat
# Num corte sem fala (ou com a fala de outra pessoa), o chat diz do que o momento trata: "DANO DE ASSOMBRACAO???",
# "VAZOU", "A BOTA". O assunto vai para o titulo, o gancho e a IA dos textos, em vez de um rotulo generico.
# emote do canal (cellA, cellWOAH, grifoA) ou de extensao (GuitarTime, PogChamp): letra minuscula colada numa maiuscula
EMOTE_TOKEN_RE = re.compile(r"^(?:[a-z]{2,}[A-Z0-9][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)$")
TOPIC_STOPWORDS = {
    "que", "isso", "esse", "essa", "este", "esta", "aqui", "agora", "pra", "para", "com", "por", "nao", "não", "sim",
    "uma", "uns", "umas", "mas", "ele", "ela", "eles", "elas", "dele", "dela", "foi", "vai", "tem", "ser", "ter",
    "tao", "tão", "muito", "mais", "como", "quando", "onde", "porque", "pq", "tipo", "cara", "mano", "gente", "chat",
    "live", "nada", "tudo", "voce", "você", "vc", "vcs", "the", "and", "you", "that", "this", "what", "kkk", "kkkk",
    "jogo", "olha", "aquele", "aquela", "meu", "minha", "seu", "sua", "nosso", "nossa", "dos", "das", "nos", "nas",
    "num", "numa", "ainda", "sempre", "nunca", "agr", "hoje", "ontem", "amanha", "amanhã", "obg", "obrigado",
    "deve", "será", "sera", "então", "entao", "acho", "sabe", "fazer", "fala", "falou", "vamos", "bora", "eita",
    "simm", "isso", "assim", "agora", "depois", "antes", "sobre", "pelo", "pela", "também", "tambem", "aqui",
}
LINK_RE = re.compile(r"https?://|www\.|@\w+")


def _norm_msg(text: str) -> str:
    """Mensagem para comparar: minuscula, sem letra repetida 3+ vezes ("SINISTROOOO" = "sinistroo") nem pontuacao
    repetida, espacos juntos."""
    t = str(text or "").strip().lower()
    t = re.sub(r"(.)\1{2,}", r"\1\1", t)
    t = re.sub(r"[^\w\s?!]", " ", t)
    return re.sub(r"\s+", " ", t).strip(" ?!")


def _is_noise(text: str) -> bool:
    tokens = str(text or "").split()
    if not tokens or LINK_RE.search(text):
        return True
    if all(EMOTE_TOKEN_RE.match(tok) or LAUGH_RE.fullmatch(tok) or tok.isdigit() for tok in tokens):
        return True
    return bool(EMOTE_SPAM_RE.match(text)) or bool(LAUGH_RE.fullmatch(text.strip()))


def _profane(word: str) -> bool:
    from .media.profanity import is_profane  # tardio: o modulo de midia nao precisa do chat

    return bool(is_profane(word))


def chat_topic(messages: list[tuple[float, str]], start: float, end: float, lag: float = CHAT_LAG_S, *,
               after: float = 5.0, words: int = 6, phrases: int = 3) -> dict:
    """Assunto do chat no trecho [start, end] do video (horarios do chat descontado o atraso, ate `after` s depois).

    Devolve {mensagens, risadas (fracao), palavras (as mais repetidas, sem emote, risada e palavra vazia),
    frases (mensagens curtas repetidas por varias pessoas, do jeito que a primeira foi escrita)}."""
    picked = [body for t, body in messages if start <= float(t) - lag <= end + after]
    out = {"mensagens": len(picked), "risadas": 0.0, "palavras": [], "frases": []}
    if not picked:
        return out
    out["risadas"] = round(sum(1 for b in picked if LAUGH_RE.search(b)) / len(picked), 2)
    counts: dict[str, int] = {}
    shown: dict[str, str] = {}
    for body in picked:
        seen = set()
        for tok in re.findall(r"[^\W\d_]{4,}", body):
            if EMOTE_TOKEN_RE.match(tok) or LAUGH_RE.fullmatch(tok):
                continue
            key = _norm_msg(tok)
            if len(key) < 4 or key in TOPIC_STOPWORDS or key in seen or _profane(tok):
                continue
            seen.add(key)
            counts[key] = counts.get(key, 0) + 1
            shown.setdefault(key, tok.lower())
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    out["palavras"] = [shown[k] for k, n in ranked if n >= 2][:words]
    same: dict[str, int] = {}
    first: dict[str, str] = {}
    for body in picked:
        if _is_noise(body):
            continue
        key = _norm_msg(body)
        n_words = len(key.split())
        if not 1 <= n_words <= 7 or len(key) < 4 or any(_profane(w) for w in body.split()):
            continue
        same[key] = same.get(key, 0) + 1
        first.setdefault(key, re.sub(r"\s+", " ", body.strip().strip("\"'“”‘’«»").strip())[:60])
    # frase de uma palavra so vale repetida por muita gente; de 2 a 7 palavras, a partir de 2 vezes. A ordem favorece
    # quem repetiu mais, a frase com mais palavras (conta mais do assunto) e o grito em caixa alta
    good = [(k, n) for k, n in same.items() if n >= (3 if len(k.split()) == 1 else 2)]

    def rank(kv: tuple[str, int]) -> tuple[float, int]:
        key, n = kv
        shout = 1.0 if first[key].isupper() else 0.0
        return -(n + 0.5 * (min(len(key.split()), 5) - 1) + shout), -len(key.split())

    good.sort(key=rank)
    out["frases"] = [first[k] for k, _ in good[:phrases]]
    return out
