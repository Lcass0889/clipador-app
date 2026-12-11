import math
import re
from typing import Any, Dict, List, Tuple

from app.ai_engine.ollama_client import generate_json, generate_text
from app.core.logger import get_logger
from app.dark_stories.memory import StoryMemory

logger = get_logger("story_generator")

MAX_EXTRA_CHAPTERS = 4
MAX_TOTAL_CHAPTERS = 22


def plan_story_targets(target_minutes: int, estimated_wpm: float) -> Tuple[int, int, int]:
    """Retorna (meta_palavras_total, num_capitulos_iniciais, palavras_por_capitulo)."""
    target_total_words = max(550, int(round(target_minutes * estimated_wpm)))
    words_per_chapter = 480
    num_chapters = max(4, min(18, int(math.ceil(target_total_words / float(words_per_chapter)))))
    words_per_chapter = max(380, min(580, int(round(target_total_words / float(num_chapters)))))
    return target_total_words, num_chapters, words_per_chapter


def generate_story_outline(
    text_model: str,
    niche_choice: str,
    custom_topic: str,
    num_chapters: int,
) -> Tuple[Dict[str, Any], StoryMemory]:
    topic_str = custom_topic.strip() if custom_topic and custom_topic.strip() else niche_choice

    outline_prompt = f"""Você é um roteirista mestre em ficção narrativa de alta retenção em Português do Brasil (histórias originais e fictícias inspiradas no formato de relatos do Reddit — nunca apresente como fato jornalístico real).
Crie a Bíblia Narrativa de uma história LONGA, envolvente, com começo, desenvolvimento, reviravoltas coerentes, diálogos naturais e conclusão satisfatória.
Tema/Nicho: {topic_str}

REGRAS OBRIGATÓRIAS:
1. PROIBIDO clichês ou frases genéricas. Crie nomes brasileiros naturais, lugares concretos, motivações humanas e pistas reais.
2. Divida a trama em exatamente {num_chapters} capítulos sequenciais onde os capítulos 1 a {num_chapters - 1} evoluem o conflito e terminam com ganchos, e o capítulo {num_chapters} entrega o clímax e a resolução completa.
3. Crie titulo_epico (CAIXA ALTA, até 7 palavras), descricao_youtube (inclua nota discreta de que é uma obra de ficção inspirada em relatos) e hashtags.

Responda EXCLUSIVAMENTE em JSON válido:
{{
  "titulo_epico": "...",
  "descricao_youtube": "...",
  "hashtags": "#historias #ficcao #suspense #narracao",
  "sinopse_mestra": "Resumo completo do arco do início ao desfecho final",
  "personagens": {{"Nome 1": "protagonista e contexto", "Nome 2": "papel na trama"}},
  "capitulos": [
    {{"numero": 1, "foco": "Gancho inicial e apresentação do conflito"}},
    {{"numero": 2, "foco": "..."}}
  ]
}}"""

    plan = generate_json(text_model, outline_prompt, temperature=0.72, num_ctx=8192, timeout=300)
    title = str(plan.get("titulo_epico") or "O SEGREDO QUE MUDOU TUDO").strip().upper()
    sinopse = str(plan.get("sinopse_mestra") or topic_str).strip()
    caps = plan.get("capitulos") or []
    if not isinstance(caps, list):
        caps = []
    while len(caps) < num_chapters:
        n = len(caps) + 1
        foco = "Clímax final e resolução completa dos acontecimentos." if n == num_chapters else f"Desdobramento e nova descoberta - Parte {n}"
        caps.append({"numero": n, "foco": foco})
    caps = caps[:num_chapters]
    plan["capitulos"] = caps
    plan["titulo_epico"] = title

    raw_chars = plan.get("personagens") or {}
    chars = {str(k): str(v) for k, v in raw_chars.items()} if isinstance(raw_chars, dict) else {}

    memory = StoryMemory(
        titulo=title,
        genero=niche_choice,
        sinopse_mestra=sinopse,
        personagens=chars,
        estado_atual="Pronto para iniciar o Capítulo 1.",
    )
    return plan, memory


def generate_chapter_text(
    text_model: str,
    memory: StoryMemory,
    chapter_num: int,
    total_chapters: int,
    chapter_focus: str,
    target_words: int,
    is_final: bool = False,
) -> str:
    min_w = max(280, int(target_words * 0.85))
    max_w = int(target_words * 1.18)

    ending_rule = (
        "Entregue o CLÍMAX FINAL impactante, responda às pistas abertas e dê uma conclusão satisfatória e memorável."
        if is_final
        else "Termine este capítulo com um GANCHO FORTE (cliffhanger) que desperte curiosidade imediata para o próximo capítulo."
    )

    ch_prompt = f"""Você está escrevendo o CAPÍTULO {chapter_num} de {total_chapters} de uma história fictícia narrada em primeira pessoa (Português do Brasil natural e fluente).

MEMÓRIA DA HISTÓRIA (RESPEITE TODOS OS NOMES E FATOS):
{memory.to_prompt_context()}

OBJETIVO DESTE CAPÍTULO {chapter_num}: {chapter_focus}

REGRAS DE QUALIDADE:
1. Escreva entre {min_w} e {max_w} palavras NESTE capítulo.
2. Português brasileiro natural, envolvente, com diálogos convincentes, ações concretas e evolução clara da trama.
3. NÃO repita frases prontas, NÃO faça saudações ("olá pessoal"), NÃO coloque títulos como "Capítulo X" no texto.
4. {ending_rule}

Responda APENAS com o texto narrado do capítulo (sem JSON, sem markdown)."""

    raw = generate_text(text_model, ch_prompt, temperature=0.76, num_ctx=8192, timeout=300)
    clean = re.sub(r"[#*`_]", "", raw).strip()
    clean = re.sub(r"^(Capítulo|Ato)\s+\d+[:.\-\s]*", "", clean, flags=re.IGNORECASE).strip()

    # Se o modelo entregou um capitulo muito curto, solicita continuacao direta uma unica vez
    word_count = len(clean.split())
    if word_count < int(min_w * 0.65):
        logger.info("Capítulo %d ficou curto (%d palavras). Expandindo cena...", chapter_num, word_count)
        ext_prompt = f"""Continue exatamente de onde o texto abaixo parou para completar o Capítulo {chapter_num} (adicione cerca de {min_w - word_count} palavras com diálogo, tensão e detalhes concretos, mantendo o mesmo estilo):

{clean[-900:]}

Responda APENAS com a continuação direta."""
        cont = generate_text(text_model, ext_prompt, temperature=0.75, num_ctx=8192, timeout=240)
        cont_clean = re.sub(r"[#*`_]", "", cont).strip()
        if cont_clean:
            clean = f"{clean}\n\n{cont_clean}"

    return clean


def generate_extension_focus(text_model: str, memory: StoryMemory, next_num: int) -> str:
    prompt = f"""A história abaixo precisa de mais um capítulo intermediário ANTES do desfecho final para aprofundar o suspense sem resolver o mistério ainda.
{memory.to_prompt_context()}

Responda APENAS JSON: {{"foco": "descrição em 1 frase do novo obstáculo, reviravolta ou diálogo tenso para o capítulo {next_num}"}}"""
    try:
        data = generate_json(text_model, prompt, temperature=0.65, num_ctx=4096, timeout=120, retries=1)
        return str(data.get("foco") or f"Complicação inesperada e nova revelação antes do desfecho (Parte {next_num})").strip()
    except Exception:
        return f"Nova pista contraditória aumenta a tensão entre os personagens (Parte {next_num})."
