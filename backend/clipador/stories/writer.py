"""Roteiro das historias: plano em capitulos, capitulos com memoria narrativa e escolha dos cortes de suspense.

Trazido do Clipador Pro Mark 3 (dark_stories/generator.py, memory.py e cliffhanger.py), agora usando a IA do
Clipador (Claude ou Ollama, a mesma de Configuracoes -> Inteligencia artificial) com saida JSON validada.

As historias sao ficcao original no formato de relatos; a descricao do video sempre avisa que e ficcao.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field

from ..ai import llm

log = logging.getLogger("clipador.stories.writer")

NICHES: dict[str, str] = {
    "drama": "Dramas familiares profundos, traições e reviravoltas (ficção no formato de relatos)",
    "thriller": "Thrillers psicológicos, perseguidores e mistérios urbanos",
    "misterio": "Mistérios históricos, desaparecimentos e casos obscuros",
    "vinganca": "Vinganças corporativas, segredos de empresa e justiça",
    "terror": "Terror sobrenatural, casas antigas e acontecimentos sem explicação",
}
MAX_EXTRA_CHAPTERS = 4
MAX_TOTAL_CHAPTERS = 22

SYSTEM = (
    "Você é um roteirista brasileiro especialista em ficção narrada de alta retenção para YouTube. Escreve em "
    "português do Brasil natural, com nomes brasileiros, lugares concretos, diálogos críveis e pistas que se "
    "pagam no final. As histórias são obras de ficção originais no formato de relatos; nunca as apresente como "
    "fato jornalístico. Evite clichês, saudações ao público e títulos de capítulo dentro do texto."
)


@dataclass
class StoryMemory:
    """O que o roteirista precisa lembrar entre capitulos (nomes, fatos, pistas abertas)."""

    title: str
    genre: str
    synopsis: str
    characters: dict[str, str] = field(default_factory=dict)
    timeline: list[str] = field(default_factory=list)
    open_threads: list[str] = field(default_factory=list)
    state: str = "Início da narrativa."
    recent: str = ""

    def context(self) -> str:
        chars = "\n".join(f"- {k}: {v}" for k, v in self.characters.items()) or "- Protagonista (narrador em 1ª pessoa)"
        timeline = "\n".join(f"- {e}" for e in self.timeline[-10:]) or "- Nenhum acontecimento ainda."
        threads = "\n".join(f"- {p}" for p in self.open_threads[-8:]) or "- Conflito inicial em formação."
        return (f"TÍTULO: {self.title}\nSINOPSE: {self.synopsis}\n"
                f"PERSONAGENS (mantenha nomes e papéis):\n{chars}\n"
                f"O QUE JÁ ACONTECEU:\n{timeline}\nPISTAS E TENSÕES EM ABERTO:\n{threads}\n"
                f"ONDE A CENA PAROU: {self.state}\nÚLTIMOS PARÁGRAFOS ESCRITOS:\n{self.recent}")


def plan_targets(minutes: float, wpm: float) -> tuple[int, int, int]:
    """(palavras no total, capitulos, palavras por capitulo) para chegar perto de `minutes` de narracao."""
    total = max(300, int(round(minutes * wpm)))
    # Historias curtas ficam com 3 capitulos menores; nunca mais palavras do que a duracao pedida comporta.
    chapters = max(3, min(18, math.ceil(total / 480)))
    per = max(120, min(580, int(round(total / chapters))))
    return total, chapters, per


def _seconds(value) -> float:
    """Aceita 56.4, "56.4", "56,4s" ou "[56.4s]" (modelos pequenos variam o formato)."""
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"\d+(?:[.,]\d+)?", str(value or ""))
    if not m:
        raise ValueError(value)
    return float(m.group(0).replace(",", "."))


def _short_hook(text: str, limit: int = 40) -> str:
    """Caixa alta, cortada em palavra inteira."""
    text = re.sub(r"\s+", " ", str(text or "")).strip().upper()
    if len(text) <= limit:
        return text
    cut = text[:limit + 1].rsplit(" ", 1)[0].rstrip(",;:-")
    return cut or text[:limit]


def _clean_text(raw: str) -> str:
    text = re.sub(r"[#*`_]", "", raw or "").strip()
    return re.sub(r"^(Cap[ií]tulo|Ato|Parte)\s+\d+[:.\-\s]*", "", text, flags=re.IGNORECASE).strip()


OUTLINE_SCHEMA = {
    "type": "object",
    "properties": {
        "titulo": {"type": "string"},
        "descricao": {"type": "string"},
        "hashtags": {"type": "string"},
        "sinopse": {"type": "string"},
        "personagens": {"type": "array", "items": {
            "type": "object",
            "properties": {"nome": {"type": "string"}, "papel": {"type": "string"}},
            "required": ["nome", "papel"], "additionalProperties": False}},
        "capitulos": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["titulo", "descricao", "hashtags", "sinopse", "personagens", "capitulos"],
    "additionalProperties": False,
}


def outline(genre: str, premise: str, chapters: int) -> tuple[dict, StoryMemory]:
    """Biblia da historia: titulo, descricao, sinopse, personagens e o foco de cada capitulo."""
    topic = premise.strip() or genre
    user = (
        f"Crie a bíblia narrativa de uma história LONGA, original e envolvente.\nGênero: {genre}\n"
        f"Premissa: {topic}\n\n"
        f"- Exatamente {chapters} capítulos em ordem: do 1 ao {chapters - 1} o conflito cresce e cada um termina "
        f"num gancho; o capítulo {chapters} traz o clímax e a resolução completa.\n"
        "- 'capitulos': uma frase por capítulo dizendo o que acontece nele.\n"
        "- 'titulo': em CAIXA ALTA, até 7 palavras, que desperte curiosidade sem mentir.\n"
        "- 'descricao': descrição para o YouTube (3 a 5 frases) terminando com um aviso discreto de que é uma "
        "obra de ficção inspirada no formato de relatos.\n"
        "- 'hashtags': 4 a 6 hashtags separadas por espaço.\n"
        "- 'personagens': 2 a 6 personagens com nome brasileiro e papel na trama."
    )
    data = llm.complete_json(SYSTEM, user, OUTLINE_SCHEMA, purpose="historia_plano", effort="medium")
    title = str(data.get("titulo") or "O SEGREDO QUE MUDOU TUDO").strip().upper()[:120]
    caps = [str(c).strip() for c in (data.get("capitulos") or []) if str(c).strip()]
    while len(caps) < chapters:
        n = len(caps) + 1
        caps.append("Clímax final e resolução completa." if n == chapters else f"Nova descoberta aumenta a tensão (parte {n}).")
    caps = caps[:chapters]
    chars = {str(p.get("nome", "")).strip(): str(p.get("papel", "")).strip()
             for p in (data.get("personagens") or []) if isinstance(p, dict) and str(p.get("nome", "")).strip()}
    plan = {
        "title": title,
        "description": str(data.get("descricao") or "").strip(),
        "hashtags": str(data.get("hashtags") or "#historias #ficcao #suspense").strip(),
        "synopsis": str(data.get("sinopse") or topic).strip(),
        "chapters": caps,
    }
    memory = StoryMemory(title=title, genre=genre, synopsis=plan["synopsis"], characters=chars,
                         state="Pronto para começar o capítulo 1.")
    return plan, memory


TEXT_SCHEMA = {
    "type": "object",
    "properties": {"texto": {"type": "string"}},
    "required": ["texto"],
    "additionalProperties": False,
}


def chapter(memory: StoryMemory, number: int, total: int, focus: str, words: int, *, final: bool) -> str:
    """Texto narrado de um capitulo (primeira pessoa), com uma expansao quando o modelo entrega curto demais."""
    lo, hi = max(100, int(words * 0.85)), max(140, int(words * 1.18))
    ending = ("Entregue o CLÍMAX FINAL, responda às pistas abertas e dê uma conclusão satisfatória e memorável."
              if final else
              "Termine com um GANCHO FORTE que deixe o ouvinte curioso pelo próximo capítulo.")
    user = (
        f"Escreva o CAPÍTULO {number} de {total} de uma história de ficção narrada em primeira pessoa.\n\n"
        f"MEMÓRIA DA HISTÓRIA (respeite todos os nomes e fatos):\n{memory.context()}\n\n"
        f"OBJETIVO DESTE CAPÍTULO: {focus}\n\n"
        f"- Entre {lo} e {hi} palavras.\n- Diálogos convincentes, ações concretas e evolução clara da trama.\n"
        f"- Sem saudações, sem 'Capítulo {number}' no texto, sem markdown.\n- {ending}\n\n"
        "Devolva o texto narrado no campo 'texto'."
    )
    data = llm.complete_json(SYSTEM, user, TEXT_SCHEMA, purpose="historia_capitulo", effort="medium")
    text = _clean_text(str(data.get("texto") or ""))
    count = len(text.split())
    if count < int(lo * 0.65):
        log.info("capítulo %d curto (%d palavras); pedindo continuação", number, count)
        more = llm.complete_json(SYSTEM, (
            f"Continue exatamente de onde o texto abaixo parou, completando o capítulo {number} com cerca de "
            f"{lo - count} palavras de diálogo, tensão e detalhes concretos, no mesmo estilo.\n\n{text[-900:]}\n\n"
            "Devolva só a continuação no campo 'texto'."), TEXT_SCHEMA, purpose="historia_capitulo",
            effort="low")
        extra = _clean_text(str(more.get("texto") or ""))
        if extra:
            text = f"{text}\n\n{extra}"
    if not text.strip():
        raise llm.LLMError(f"A IA devolveu o capítulo {number} vazio.")
    return text


MEMORY_SCHEMA = {
    "type": "object",
    "properties": {
        "evento": {"type": "string"},
        "personagens": {"type": "array", "items": {
            "type": "object",
            "properties": {"nome": {"type": "string"}, "papel": {"type": "string"}},
            "required": ["nome", "papel"], "additionalProperties": False}},
        "pistas": {"type": "array", "items": {"type": "string"}},
        "estado": {"type": "string"},
    },
    "required": ["evento", "personagens", "pistas", "estado"],
    "additionalProperties": False,
}


def remember(memory: StoryMemory, number: int, text: str) -> None:
    """Atualiza a memoria depois de um capitulo; sem IA (ou com erro), guarda um resumo local."""
    memory.recent = text[-650:].strip()
    try:
        data = llm.complete_json(
            "Você resume capítulos de ficção para manter a continuidade. Responda só com o JSON pedido.",
            f"Capítulo {number}:\n{text[:3500]}\n\nExtraia: 'evento' (1 frase do que aconteceu), 'personagens' "
            "(novos ou com papel atualizado), 'pistas' (mistérios e conflitos ainda em aberto) e 'estado' "
            "(como a cena terminou).", MEMORY_SCHEMA, purpose="historia_memoria", effort="low")
    except llm.LLMError as exc:
        log.warning("memória do capítulo %d sem IA: %s", number, exc)
        memory.timeline.append(f"Cap. {number}: {text.split('.')[0][:160].strip()}...")
        memory.state = text[-220:].strip()
        return
    event = str(data.get("evento") or "").strip()
    if event:
        memory.timeline.append(f"Cap. {number}: {event}")
    for p in data.get("personagens") or []:
        name, role = str(p.get("nome", "")).strip(), str(p.get("papel", "")).strip()
        if name and role:
            memory.characters[name] = role
    threads = [str(p).strip() for p in (data.get("pistas") or []) if str(p).strip()]
    if threads:
        memory.open_threads = threads[:8]
    state = str(data.get("estado") or "").strip()
    if state:
        memory.state = state


FOCUS_SCHEMA = {
    "type": "object",
    "properties": {"foco": {"type": "string"}},
    "required": ["foco"],
    "additionalProperties": False,
}


def extension_focus(memory: StoryMemory, number: int) -> str:
    """Foco de um capitulo extra antes do final, quando a narracao ficaria curta demais."""
    try:
        data = llm.complete_json(SYSTEM, (
            "A história abaixo precisa de mais um capítulo ANTES do desfecho, que aprofunde o suspense sem "
            f"resolver o mistério.\n{memory.context()}\n\nEm 'foco', descreva em 1 frase o novo obstáculo, "
            f"reviravolta ou diálogo tenso do capítulo {number}."), FOCUS_SCHEMA, purpose="historia_plano",
            effort="low")
        focus = str(data.get("foco") or "").strip()
        if focus:
            return focus
    except llm.LLMError:
        pass
    return f"Uma pista contraditória aumenta a tensão entre os personagens (parte {number})."


# ----------------------------------------------------------------------------- cortes de suspense (9:16)
CUTS_SCHEMA = {
    "type": "object",
    "properties": {"cortes": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "inicio": {"type": "number"}, "fim": {"type": "number"},
            "gancho": {"type": "string"}, "categoria": {"type": "string"},
            "nota": {"type": "number"}, "motivo": {"type": "string"},
        },
        "required": ["inicio", "fim", "gancho", "categoria", "nota", "motivo"],
        "additionalProperties": False}}},
    "required": ["cortes"],
    "additionalProperties": False,
}


def _ends_sentence(word: str) -> bool:
    return word.rstrip("\"'”»)").endswith((".", "!", "?", "…"))


def snap_to_sentences(words: list[dict], start: float, end: float) -> tuple[float, float]:
    """Leva o inicio para o comeco da frase e o fim para o fim da frase (o corte nunca para no meio)."""
    if not words:
        return start, end
    i = next((k for k, w in enumerate(words) if w["end"] > start), len(words) - 1)
    while i > 0 and not _ends_sentence(words[i - 1]["word"]):
        i -= 1
    j = next((k for k in range(len(words) - 1, -1, -1) if words[k]["start"] < end), i)
    j = max(j, i)
    while j < len(words) - 1 and not _ends_sentence(words[j]["word"]):
        j += 1
    return max(0.0, words[i]["start"] - 0.05), words[j]["end"] + 0.25


def _overlaps(a0: float, a1: float, chosen: list[dict]) -> bool:
    return any(not (a1 <= c["start"] + 8.0 or a0 >= c["end"] - 8.0) for c in chosen)


def _first_sentence(words: list[dict], start: float) -> str:
    """Primeira frase falada a partir de `start` (gancho da reserva sem IA)."""
    out: list[str] = []
    for w in words:
        if float(w["start"]) + 0.01 < start:
            continue
        out.append(str(w["word"]))
        if _ends_sentence(str(w["word"])) or len(out) >= 9:
            break
    return " ".join(out).rstrip(".!?…,;:")


def pick_cliffhangers(words: list[dict], total: float, count: int, title: str) -> list[dict]:
    """Ate `count` trechos de 25-55 s com suspense, revelacao ou reviravolta, que facam sentido sozinhos.

    Sem IA (ou se ela devolver poucos), completa com trechos espalhados pela historia, ajustados a frases."""
    if count <= 0 or not words or total < 45.0:
        return []
    lines: list[str] = []
    buf: list[str] = []
    t0 = float(words[0]["start"])
    for w in words:
        buf.append(str(w["word"]))
        if float(w["end"]) - t0 >= 6.0 or _ends_sentence(str(w["word"])):
            lines.append(f"[{t0:.1f}s] {' '.join(buf)}")
            buf, t0 = [], float(w["end"])
    if buf:
        lines.append(f"[{t0:.1f}s] {' '.join(buf)}")

    candidates: list[dict] = []
    if llm.available():
        for k in range(0, len(lines), 120):
            chunk = "\n".join(lines[k:k + 120])
            try:
                data = llm.complete_json(
                    "Você é editor de cortes verticais de alta retenção para histórias de suspense.",
                    f"História: {title}\n\nTRANSCRIÇÃO COM TEMPOS:\n{chunk}\n\nEscolha os momentos MAIS FORTES "
                    "(suspense, revelação, conflito, reação emocional, reviravolta) que façam sentido sozinhos e "
                    "deixem vontade de ver a história completa. Cada corte entre 25 e 55 segundos, usando os tempos "
                    "dos colchetes. 'gancho': frase curta de impacto em CAIXA ALTA. 'nota': 1 a 10.",
                    CUTS_SCHEMA, purpose="historia_cortes", effort="low")
            except llm.LLMError as exc:
                log.warning("escolha de cortes falhou no bloco %d: %s", k, exc)
                continue
            for c in data.get("cortes") or []:
                try:
                    a, b = _seconds(c["inicio"]), _seconds(c["fim"])
                except (KeyError, TypeError, ValueError):
                    continue
                if b < a:
                    a, b = b, a
                if not 0 <= a < total - 15.0:
                    continue
                # Modelos pequenos erram a duracao: estica trechos curtos e apara os longos (depois ajusta a frases).
                if b - a < 25.0:
                    b = a + 35.0
                elif b - a > 62.0:
                    b = a + 55.0
                c["inicio"], c["fim"] = a, min(b, total)
                candidates.append(c)
    candidates.sort(key=lambda c: float(c.get("nota") or 7), reverse=True)

    chosen: list[dict] = []
    for c in candidates:
        a, b = snap_to_sentences(words, float(c["inicio"]), float(c["fim"]))
        b = min(b, total)
        if b - a < 15.0 or b - a > 75.0 or _overlaps(a, b, chosen):
            continue
        chosen.append({"start": round(a, 2), "end": round(b, 2),
                       "hook": _short_hook(c.get("gancho") or "", 48) or f"PARTE {len(chosen) + 1}",
                       "category": str(c.get("categoria") or "Suspense").strip()[:40],
                       "reason": str(c.get("motivo") or "").strip()[:300]})
        if len(chosen) >= count:
            break

    if len(chosen) < count and total > 90.0:
        n_points = count * 2
        for k in range(n_points):
            if len(chosen) >= count:
                break
            p = total * 0.12 + (total * 0.73) * k / max(1, n_points - 1)
            a, b = snap_to_sentences(words, p, min(total - 1.0, p + 46.0))
            b = min(b, total)
            if b - a < 16.0 or b - a > 75.0 or _overlaps(a, b, chosen):
                continue
            chosen.append({"start": round(a, 2), "end": round(b, 2),
                           "hook": _short_hook(_first_sentence(words, a), 44) or f"PARTE {len(chosen) + 1}",
                           "category": "Tensão",
                           "reason": "Trecho escolhido pela posição na história, ajustado para frases completas."})
    chosen.sort(key=lambda c: c["start"])
    return chosen[:count]
