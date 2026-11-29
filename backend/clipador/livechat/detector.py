"""Detector de picos do chat ao vivo, mensagem a mensagem (incremental).

A mesma ideia do chat exportado (clipador/chat.py): o momento bom é onde o chat explode em relação ao normal da
própria live. Aqui o "normal" é robusto (mediana + MAD dos últimos 5 min), para um pico antigo não esconder o
próximo, e o disparo exige que o pico dure alguns segundos e venha de várias pessoas (um spammer sozinho não
conta). Pedidos de "clip" de pessoas diferentes também disparam.

Cada disparo vira uma SUGESTÃO de corte (nunca um corte direto), com período refratário e o instante puxado
alguns segundos para trás: o chat ao vivo reage depois do lance.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from ..chat import BASELINE_S, HYPE_RE, LAUGH_RE, MAX_TEXT, WINDOW_S

LIVE_LAG_S = 6.0  # o chat ao vivo reage ~6 s depois do lance (o exportado, com o atraso do VOD, ~18 s)
REFRACTORY_S = 45.0  # entre duas sugestões
# pico claramente maior dentro da carência (no mesmo surto ou num novo): a sugestão anterior é trocada/estendida até
# ele, ou vira outra sugestão; antes ele era ignorado e o corte terminava 20 s antes do lance maior (SEL-04)
UPGRADE_FACTOR = 1.3
UPGRADE_DELTA = 1.5
# outro surto do mesmo tamanho logo depois (dentro da carência, sustentado o dobro do normal): estende a sugestão
# anterior até ele, se ela ainda não foi aceita (não vira sugestão nova: a carência continua valendo)
EXTEND_FACTOR = 0.7
Z_MIN = 4.0  # quantos "desvios" acima do normal (com 3, chat calmo sintético dava ~1 falso pico a cada 2 h)
SUSTAIN_S = 3  # por quantos segundos seguidos
MIN_USERS = 5  # pessoas distintas na janela
MIN_MSGS = 8  # mensagens na janela (live quase sem chat não dispara com 3 mensagens)
WARMUP_S = 60  # sem 1 min de histórico, não há "normal" para comparar
CLIP_USERS = 3  # pessoas distintas pedindo clip...
CLIP_WINDOW_S = 15.0  # ...dentro deste tempo
USER_CAP = 3.0  # quanto uma pessoa pesa, no máximo, numa janela de 10 s (spam de um só não é pico)

# espanto e hype do chat BR, além do que o chat exportado já reconhece
HYPE_BR_RE = re.compile(r"(\?{3,}|clipa|meu deus|mds|nao acredito|não acredito|pqp|absurdo|ratio|sheesh|"
                        r"pogu|monkas|o{4,}|a{5,}|nossa)", re.IGNORECASE)
CLIP_RE = re.compile(r"(?<![\w@])!?(clip|clipa|clipar|clipem|clipou|clipe|clipei|clippa|clipped)(?!\w)",
                     re.IGNORECASE)
# robôs comuns dos canais: anúncio e sorteio não são reação do público
BOTS = frozenset({"nightbot", "streamelements", "streamlabs", "moobot", "fossabot", "wizebot", "soundalerts",
                  "sery_bot", "botisimo", "pokemoncommunitygame", "commanderroot"})


def is_reaction(text: str) -> bool:
    return bool(LAUGH_RE.search(text) or HYPE_RE.search(text) or HYPE_BR_RE.search(text))


def is_clip_request(text: str) -> bool:
    return bool(CLIP_RE.search(text))


@dataclass
class Suggestion:
    t: float  # segundos da live (já com o deslocamento do atraso do chat)
    score: float
    reason: str  # "risada", "hype", "pico" ou "clip"
    msgs: int  # mensagens na janela de 10 s
    users: int  # pessoas distintas na janela
    detected_at: float  # segundo da live em que o detector disparou
    upgrade_of: float | None = None  # pico maior dentro da carência: instante da sugestão anterior que ele supera
    extend_only: bool = False  # surto parecido logo depois: só estende a anterior (nunca vira sugestão nova)


@dataclass
class _Second:
    count: int = 0
    laugh: int = 0
    hype: int = 0
    users: dict[str, float] = field(default_factory=dict)  # peso de cada pessoa neste segundo


class ChatDetector:
    """Recebe (t, texto, usuário) em ordem de chegada e devolve as sugestões quando o pico se confirma.

    `t` é o relógio da live em segundos. Segundos sem mensagem são fechados por `flush(agora)`."""

    def __init__(self, *, window: float = WINDOW_S, baseline: float = BASELINE_S, z_min: float = Z_MIN,
                 sustain: int = SUSTAIN_S, min_users: int = MIN_USERS, min_msgs: int = MIN_MSGS,
                 warmup: int = WARMUP_S, refractory: float = REFRACTORY_S, lag: float = LIVE_LAG_S):
        self.window = int(window)
        self.z_min, self.sustain = float(z_min), int(sustain)
        self.min_users, self.min_msgs, self.warmup = int(min_users), int(min_msgs), int(warmup)
        self.refractory, self.lag = float(refractory), float(lag)
        self._hist: deque[float] = deque(maxlen=int(baseline))  # mensagens (ponderadas) por janela, 1 por segundo
        self._win: deque[_Second] = deque(maxlen=self.window)
        self._cur: _Second | None = None
        self._cur_sec: int | None = None
        self._since: int | None = None  # primeiro segundo depois do início ou de um buraco
        self._run = 0
        self._run_start = 0
        self._run_fired = False
        self._run_peak = (0.0, "pico", 0, 0)
        self._clips: deque[tuple[float, str]] = deque()
        self.last_fire: float | None = None  # instante (relógio da live) da última sugestão
        self.last_score: float | None = None  # nota dela (z do pico; infinito para pedido de clip)
        self._run_blocked = False  # o surto atual caiu na carência da sugestão anterior
        self._run_extended = False  # e já estendeu a sugestão anterior
        self._up_run = 0  # segundos seguidos acima da nota que supera a última sugestão
        self._up_start = 0
        self.messages = 0

    # ------------------------------------------------------------------------- entrada
    def add(self, t: float, text: str, user: str) -> list[Suggestion]:
        """Uma mensagem do chat. Robôs e comandos ("!sorteio") não contam no pico; "!clip" conta como pedido."""
        sec = int(max(0.0, t))
        out = self._advance(sec)
        text = (text or "")[:MAX_TEXT]
        if user in BOTS:
            return out
        self.messages += 1
        if is_clip_request(text):
            out += self._clip(max(0.0, t), user)
        if text.startswith("!"):
            return out
        cur = self._cur
        cur.count += 1
        weight = 1.0
        if LAUGH_RE.search(text):
            cur.laugh += 1
            weight = 2.0  # reação vale o dobro: o pico de risada é o que mais vira corte
        elif HYPE_RE.search(text) or HYPE_BR_RE.search(text):
            cur.hype += 1
            weight = 2.0
        cur.users[user] = cur.users.get(user, 0.0) + weight
        return out

    def flush(self, now: float) -> list[Suggestion]:
        """Fecha os segundos que já passaram sem mensagem (chamado ~1 vez por segundo)."""
        if self._cur_sec is None:
            return []
        return self._advance(int(max(0.0, now)))

    def gap(self) -> None:
        """A conexão caiu: o tempo sem chat não entra no "normal" (senão a volta pareceria um pico)."""
        self._win.clear()
        self._cur, self._cur_sec, self._since = None, None, None
        self._run, self._run_fired = 0, False
        self._up_run = 0
        self._clips.clear()

    # ------------------------------------------------------------------------- por dentro
    def _advance(self, sec: int) -> list[Suggestion]:
        out: list[Suggestion] = []
        if self._cur_sec is None:
            self._cur_sec, self._since, self._cur = sec, sec, _Second()
            return out
        if sec <= self._cur_sec:
            return out  # chegou atrasada: entra no segundo aberto
        got = self._close(self._cur, self._cur_sec)
        if got is not None:
            out.append(got)
        # segundos sem nenhuma mensagem; num buraco longo (live parada) basta uma base inteira deles
        limit = (self._hist.maxlen or 300) + self.window
        for empty in range(max(self._cur_sec + 1, sec - limit), sec):
            got = self._close(_Second(), empty)
            if got is not None:
                out.append(got)
        self._cur_sec, self._cur = sec, _Second()
        return out

    def _close(self, second: _Second, sec: int) -> Suggestion | None:
        self._win.append(second)
        if self._since is None or sec - self._since < self.window - 1:
            return None  # janela ainda incompleta depois do início ou de um buraco
        per_user: dict[str, float] = {}
        for s in self._win:
            for u, w in s.users.items():
                per_user[u] = per_user.get(u, 0.0) + w
        per10 = sum(min(w, USER_CAP) for w in per_user.values())
        msgs = sum(s.count for s in self._win)
        users = len(per_user)
        fired = None
        if len(self._hist) >= self.warmup:
            hist = np.fromiter(self._hist, dtype=np.float64)
            med = float(np.median(hist))
            mad = float(np.median(np.abs(hist - med)))
            # escala robusta, com piso de Poisson: numa live calma, +3 mensagens não é "explosão"
            scale = max(1.4826 * mad, float(np.sqrt(med)) + 1.0)
            z = (per10 - med) / scale
            hot = z >= self.z_min and msgs >= self.min_msgs and users >= self.min_users
            if hot:
                if self._run == 0:
                    self._run_start, self._run_fired, self._run_peak = sec, False, (z, "pico", msgs, users)
                    self._run_blocked, self._up_run, self._run_extended = False, 0, False
                self._run += 1
                if z >= self._run_peak[0]:
                    laugh = sum(s.laugh for s in self._win)
                    hype = sum(s.hype for s in self._win)
                    reason = "risada" if laugh >= max(hype, msgs * 0.25) else ("hype" if hype >= msgs * 0.25
                                                                                else "pico")
                    self._run_peak = (z, reason, msgs, users)
                if self._run >= self.sustain and not self._run_fired:
                    self._run_fired = True
                    # a janela termina em `sec`: o pico começou no início da sequência (menos o atraso do chat)
                    t = max(0.0, self._run_start - self.lag)
                    z_peak, reason, m, u = self._run_peak
                    fired = self._fire(t, round(z_peak, 2), reason, m, u, sec)
                    self._run_blocked = fired is None
                elif self._run >= self.sustain and self._run_blocked and self.last_score is not None                         and self.last_fire is not None:
                    # outro surto dentro da carencia (o mesmo surto crescendo e o mesmo lance: nao conta)
                    fired = self._maybe_upgrade(z, sec)
                    if fired is None and self._run_blocked and not self._run_extended \
                            and self._run >= 2 * self.sustain \
                            and self._run_peak[0] >= max(self.z_min, EXTEND_FACTOR * self.last_score):
                        self._run_extended = True
                        _, reason, m, u = self._run_peak
                        fired = Suggestion(t=round(max(0.0, self._run_start - self.lag), 2),
                                           score=round(self._run_peak[0], 2), reason=reason, msgs=m, users=u,
                                           detected_at=float(sec), upgrade_of=self.last_fire, extend_only=True)
            else:
                self._run = 0
                self._up_run = 0
        self._hist.append(per10)
        return fired

    def _clip(self, t: float, user: str) -> list[Suggestion]:
        self._clips.append((t, user))
        while self._clips and self._clips[0][0] < t - CLIP_WINDOW_S:
            self._clips.popleft()
        people = {u for _, u in self._clips}
        if len(people) < CLIP_USERS:
            return []
        first = self._clips[0][0]
        msgs = sum(s.count for s in self._win) + (self._cur.count if self._cur else 0)
        got = self._fire(max(0.0, first - self.lag), float(len(people)), "clip", msgs, len(people), t)
        if got is not None:
            self._clips.clear()
            self._run_fired = True  # o pico em andamento é o mesmo lance
            self.last_score = float("inf")  # o pedido de clip já marca o lance: o surto dele não "supera" nada
        return [got] if got is not None else []

    def _fire(self, t: float, score: float, reason: str, msgs: int, users: int, now: float) -> Suggestion | None:
        if self.last_fire is not None and t < self.last_fire + self.refractory:
            return None
        self.last_fire, self.last_score = t, float(score)
        return Suggestion(t=round(t, 2), score=score, reason=reason, msgs=msgs, users=users, detected_at=float(now))

    def _maybe_upgrade(self, z: float, sec: int) -> Suggestion | None:
        """Pico claramente maior que a última sugestão, ainda na carência: sai uma sugestão que a supera
        (`upgrade_of`); quem recebe troca/estende a anterior ou cria outra."""
        need = max(self.last_score * UPGRADE_FACTOR, self.last_score + UPGRADE_DELTA)
        if z < need:
            self._up_run = 0
            return None
        if self._up_run == 0:
            self._up_start = sec
        self._up_run += 1
        if self._up_run < self.sustain:
            return None
        self._up_run = 0
        # surto novo barrado pela carência: o lance começou com ele; no mesmo surto, quando o chat subiu de novo
        start = self._run_start if self._run_blocked else self._up_start
        t = round(max(0.0, start - self.lag), 2)
        prev = self.last_fire
        laugh = sum(s.laugh for s in self._win)
        hype = sum(s.hype for s in self._win)
        msgs = sum(s.count for s in self._win)
        reason = "risada" if laugh >= max(hype, msgs * 0.25) else ("hype" if hype >= msgs * 0.25 else "pico")
        users = len({u for s in self._win for u in s.users})
        self.last_fire, self.last_score = max(prev or 0.0, t), round(z, 2)
        self._run_blocked = False
        return Suggestion(t=t, score=round(z, 2), reason=reason, msgs=msgs, users=users, detected_at=float(sec),
                          upgrade_of=prev)
