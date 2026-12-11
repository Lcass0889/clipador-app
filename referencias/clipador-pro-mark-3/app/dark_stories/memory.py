from dataclasses import dataclass, field
from typing import Dict, List

from app.ai_engine.ollama_client import generate_json
from app.core.logger import get_logger

logger = get_logger("story_memory")


@dataclass
class StoryMemory:
    titulo: str
    genero: str
    sinopse_mestra: str
    personagens: Dict[str, str] = field(default_factory=dict)
    linha_do_tempo: List[str] = field(default_factory=list)
    pistas_abertas: List[str] = field(default_factory=list)
    estado_atual: str = "Início da narrativa."
    resumo_recente: str = ""

    def to_prompt_context(self) -> str:
        chars_str = "\n".join(f"- {k}: {v}" for k, v in self.personagens.items()) or "- Protagonista (narrador em 1ª pessoa)"
        timeline_str = "\n".join(f"- {ev}" for ev in self.linha_do_tempo[-10:]) or "- Nenhum evento anterior registrado."
        clues_str = "\n".join(f"- {p}" for p in self.pistas_abertas[-8:]) or "- Conflito inicial ainda em formação."
        return (
            f"TÍTULO: {self.titulo}\n"
            f"SINOPSE MESTRA: {self.sinopse_mestra}\n"
            f"PERSONAGENS FIXOS (MANTENHA NOMES E PAPÉIS EXATOS):\n{chars_str}\n"
            f"LINHA DO TEMPO JÁ OCORRIDA:\n{timeline_str}\n"
            f"PISTAS / TENSÕES EM ABERTO:\n{clues_str}\n"
            f"ESTADO ATUAL DA CENA: {self.estado_atual}\n"
            f"ÚLTIMOS PARÁGRAFOS DO CAPÍTULO ANTERIOR:\n{self.resumo_recente}"
        )


def update_memory_after_chapter(
    text_model: str,
    memory: StoryMemory,
    chapter_num: int,
    chapter_text: str,
) -> None:
    memory.resumo_recente = chapter_text[-650:].strip()
    prompt = f"""Analise o CAPÍTULO {chapter_num} recém-escrito e extraia a atualização de memória narrativa em JSON.
TEXTO DO CAPÍTULO:
{chapter_text[:3500]}

Responda APENAS JSON válido:
{{
  "evento_principal": "1 frase resumindo o que aconteceu neste capítulo",
  "novos_ou_atualizados_personagens": {{"Nome": "papel/relação/estado atual"}},
  "pistas_abertas": ["mistério ou conflito ainda não resolvido"],
  "estado_atual": "como terminou a cena e qual o gancho imediato"
}}"""
    try:
        data = generate_json(text_model, prompt, temperature=0.2, num_ctx=4096, timeout=120, retries=1)
        ev = str(data.get("evento_principal", "")).strip()
        if ev:
            memory.linha_do_tempo.append(f"Cap.{chapter_num}: {ev}")
        chars = data.get("novos_ou_atualizados_personagens") or {}
        if isinstance(chars, dict):
            for k, v in chars.items():
                if str(k).strip() and str(v).strip():
                    memory.personagens[str(k).strip()] = str(v).strip()
        pistas = data.get("pistas_abertas") or []
        if isinstance(pistas, list) and pistas:
            memory.pistas_abertas = [str(p).strip() for p in pistas if str(p).strip()][:8]
        estado = str(data.get("estado_atual", "")).strip()
        if estado:
            memory.estado_atual = estado
    except Exception as exc:
        logger.warning("Atualização automática de memória do Cap.%d falhou (%s); usando resumo local.", chapter_num, exc)
        first_sentence = chapter_text.split(".")[0][:160].strip()
        memory.linha_do_tempo.append(f"Cap.{chapter_num}: {first_sentence}...")
        memory.estado_atual = chapter_text[-220:].strip()
