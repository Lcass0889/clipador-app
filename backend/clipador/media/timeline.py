"""Mapa de tempo do corte: converte tempos do video original para a linha do tempo final,
depois que pausas longas foram removidas."""

from __future__ import annotations

from dataclasses import dataclass

# O avaliador de expressoes do FFmpeg recusa uma soma com mais de ~96 parcelas seguidas ("a+b+c+..."): o filtro
# falha com "Invalid argument" e o corte inteiro nao renderiza (aconteceu com o enquadramento de cortes de ~50 s,
# um ponto a cada 0,5 s). Somas maiores que isto viram grupos entre parenteses, em niveis.
MAX_SUM_TERMS = 32


def sum_expr(terms: list[str]) -> str:
    """Soma de termos de uma expressao do FFmpeg, agrupada para nunca passar do limite de parcelas seguidas.
    Termos podem comecar com sinal ("-0.50*clip(...)"). Sem termos, "0"."""
    parts = [t for t in terms if t]
    if not parts:
        return "0"
    while len(parts) > MAX_SUM_TERMS:
        parts = ["(" + "+".join(parts[k:k + MAX_SUM_TERMS]) + ")" for k in range(0, len(parts), MAX_SUM_TERMS)]
    return "+".join(parts)


@dataclass
class TimeMap:
    """`keep` sao trechos mantidos, em segundos relativos ao inicio do corte, ordenados e sem sobreposicao."""

    keep: list[tuple[float, float]]

    @classmethod
    def full(cls, duration: float) -> TimeMap:
        return cls(keep=[(0.0, duration)])

    @property
    def duration(self) -> float:
        return sum(b - a for a, b in self.keep)

    @property
    def has_cuts(self) -> bool:
        return len(self.keep) > 1

    def to_output(self, t: float) -> float:
        """Tempo relativo ao corte -> tempo no arquivo final. Tempos em trechos removidos colam no proximo trecho."""
        acc = 0.0
        for a, b in self.keep:
            if t < a:
                return acc
            if t <= b:
                return acc + (t - a)
            acc += b - a
        return acc

    def is_kept(self, t: float) -> bool:
        return any(a <= t <= b for a, b in self.keep)

    def select_expr(self) -> str:
        return sum_expr([f"between(t,{a:.3f},{b:.3f})" for a, b in self.keep])


@dataclass
class OutTimeline:
    """Linha do tempo do arquivo final: [abertura] + corte sem as pausas.

    A abertura ("cold open") e um trecho curto do proprio corte, normalmente o pico ou a reacao, mostrado antes
    do comeco; depois dela o corte segue do inicio. Tempos de entrada sao relativos ao inicio do corte.
    """

    tmap: TimeMap
    teaser: tuple[float, float] | None = None

    @property
    def offset(self) -> float:
        return round(self.teaser[1] - self.teaser[0], 3) if self.teaser else 0.0

    @property
    def duration(self) -> float:
        return self.offset + self.tmap.duration

    def main(self, t: float) -> float:
        """Tempo relativo ao corte -> tempo no arquivo final, na parte principal (depois da abertura)."""
        return self.offset + self.tmap.to_output(t)

    def in_teaser(self, t: float) -> bool:
        return self.teaser is not None and self.teaser[0] <= t < self.teaser[1]

    def teaser_out(self, t: float) -> float:
        return t - self.teaser[0] if self.teaser else t


def build_keep_segments(
    duration: float,
    silences: list[tuple[float, float]],
    *,
    max_pause: float,
    protect: list[tuple[float, float]] | None = None,
    pad: float = 0.12,
    min_segment: float = 0.35,
) -> list[tuple[float, float]]:
    """Encurta pausas maiores que `max_pause`, deixando `max_pause` de respiro.

    `silences`: pausas relativas ao corte. `protect`: janelas onde a pausa faz parte do efeito
    (suspense antes de um susto, tempo de comedia) e nao deve ser encurtada.
    """
    protect = protect or []
    cuts: list[tuple[float, float]] = []
    for a, b in sorted(silences):
        a, b = max(0.0, a), min(duration, b)
        length = b - a
        if length <= max_pause + 2 * pad:
            continue
        if any(a < pb and b > pa for pa, pb in protect):
            continue
        if a <= 0.05 or b >= duration - 0.05:
            # silencio no comeco/fim: apara, mas deixa um pequeno respiro
            cut_a, cut_b = (a, b - pad) if a <= 0.05 else (a + max_pause, b)
        else:
            half = max_pause / 2
            cut_a, cut_b = a + half + pad, b - half - pad
        if cut_b - cut_a > 0.15:
            cuts.append((cut_a, cut_b))
    keep: list[tuple[float, float]] = []
    cursor = 0.0
    for a, b in cuts:
        if a - cursor >= min_segment:
            keep.append((round(cursor, 3), round(a, 3)))
            cursor = b
        elif not keep:
            cursor = b
    if duration - cursor >= min_segment or not keep:
        keep.append((round(cursor, 3), round(duration, 3)))
    else:
        keep[-1] = (keep[-1][0], round(duration, 3))
    return keep
