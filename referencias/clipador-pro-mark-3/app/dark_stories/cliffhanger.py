from typing import Any, Dict, List

import numpy as np

from app.ai_engine.ollama_client import generate_json
from app.clipper.analyzer import snap_to_complete_sentences
from app.core.logger import get_logger

logger = get_logger("cliffhanger")


def select_intelligent_cliffhanger_cuts(
    all_words: List[Dict[str, Any]],
    total_story_dur: float,
    n_cuts: int,
    text_model: str,
    title: str,
) -> List[Dict[str, Any]]:
    """
    Seleciona cortes verticais 9:16 com base em suspense, revelacoes, conflitos,
    reacoes emocionais e reviravoltas na transcricao real da narracao.
    """
    if n_cuts <= 0 or not all_words or total_story_dur < 45.0:
        return []

    # Agrupa palavras em blocos de ~6s com timestamp para o LLM analisar
    lines: List[str] = []
    buf: List[str] = []
    block_start = float(all_words[0]["start"])
    for w in all_words:
        buf.append(str(w["word"]))
        if float(w["end"]) - block_start >= 6.0 or str(w["word"]).rstrip().endswith((".", "!", "?")):
            lines.append(f"[{block_start:.1f}s] {' '.join(buf)}")
            buf = []
            block_start = float(w["end"])
    if buf:
        lines.append(f"[{block_start:.1f}s] {' '.join(buf)}")

    # Divide em blocos grandes se a historia for muito longa para caber no contexto
    max_lines_per_call = 120
    raw_candidates: List[Dict[str, Any]] = []
    for i in range(0, len(lines), max_lines_per_call):
        chunk_txt = "\n".join(lines[i : i + max_lines_per_call])
        prompt = f"""Você é um editor viral especialista em cortes de retenção (Shorts/TikTok/Reels) para histórias de suspense e drama.
História: {title}

TRANSCRIÇÃO COM TEMPOS:
{chunk_txt}

Selecione os momentos MAIS FORTES que tenham:
- Suspense intenso, revelações chocantes, conflitos, reações emocionais, reviravoltas ou cliffhangers.
- Contexto suficiente para fazer sentido sozinho e deixar o espectador curioso para assistir à história completa.
- Duração entre 25 e 55 segundos usando os tempos exatos dos colchetes [123.4s].

Responda APENAS JSON válido:
{{"cortes": [{{"inicio": 45.0, "fim": 92.0, "gancho": "FRASE CURTA DE IMPACTO EM CAIXA ALTA", "categoria": "Reviravolta", "nota": 9, "motivo": "..."}}]}}"""
        try:
            data = generate_json(text_model, prompt, temperature=0.3, num_ctx=8192, timeout=180, retries=1)
            for c in data.get("cortes", []):
                ini = float(c.get("inicio", 0))
                fim = float(c.get("fim", 0))
                if 18.0 <= (fim - ini) <= 62.0 and fim <= total_story_dur:
                    raw_candidates.append(c)
        except Exception as exc:
            logger.warning("Análise de cliffhanger falhou no bloco %d: %s", i, exc)

    # Ordena por nota e remove sobreposicoes
    raw_candidates.sort(key=lambda x: float(x.get("nota", 7)), reverse=True)
    selected: List[Dict[str, Any]] = []
    for c in raw_candidates:
        s_snap, e_snap = snap_to_complete_sentences(all_words, float(c["inicio"]), float(c["fim"]), total_story_dur)
        if (e_snap - s_snap) < 15.0:
            continue
        overlaps = any(not (e_snap <= d["inicio"] + 8.0 or s_snap >= d["fim"] - 8.0) for d in selected)
        if not overlaps:
            selected.append({
                "inicio": s_snap,
                "fim": e_snap,
                "gancho": str(c.get("gancho") or f"PARTE {len(selected)+1} - {title[:22]}").upper()[:42],
                "categoria": str(c.get("categoria", "Suspense")),
                "motivo": str(c.get("motivo", "")),
            })
        if len(selected) >= n_cuts:
            break

    # Fallback inteligente caso o LLM retorne menos cortes que o solicitado
    if len(selected) < n_cuts and total_story_dur > 90.0:
        pts = np.linspace(total_story_dur * 0.12, total_story_dur * 0.85, n_cuts * 2)
        for pt in pts:
            if len(selected) >= n_cuts:
                break
            s_snap, e_snap = snap_to_complete_sentences(all_words, float(pt), min(total_story_dur - 1.0, float(pt) + 46.0), total_story_dur)
            if (e_snap - s_snap) < 16.0:
                continue
            overlaps = any(not (e_snap <= d["inicio"] + 8.0 or s_snap >= d["fim"] - 8.0) for d in selected)
            if not overlaps:
                selected.append({
                    "inicio": s_snap,
                    "fim": e_snap,
                    "gancho": f"PARTE {len(selected)+1} - {title[:24]}",
                    "categoria": "Tensão",
                    "motivo": "Trecho dramático selecionado com ajuste de frase completa.",
                })

    selected.sort(key=lambda x: x["inicio"])
    return selected[:n_cuts]
