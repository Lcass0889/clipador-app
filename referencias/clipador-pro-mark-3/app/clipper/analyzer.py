from typing import Any, Dict, List, Set, Tuple

from app.ai_engine.ollama_client import generate_json
from app.core.logger import get_logger

logger = get_logger("clipper_analyzer")


def snap_to_complete_sentences(
    words: List[Dict[str, Any]],
    raw_start: float,
    raw_end: float,
    max_video_dur: float,
) -> Tuple[float, float]:
    """Ajusta inicio e fim do corte para fronteiras naturais de frase (pontuacao ou pausa >= 0.35s)."""
    if not words:
        return round(max(0.0, raw_start), 2), round(min(max_video_dur, raw_end), 2)

    start_idx = next((i for i, w in enumerate(words) if float(w["end"]) >= raw_start), 0)
    while start_idx > 0:
        prev_w = words[start_idx - 1]
        cur_w = words[start_idx]
        gap = float(cur_w["start"]) - float(prev_w["end"])
        prev_ends_sentence = str(prev_w["word"]).rstrip().endswith((".", "!", "?", "…"))
        if prev_ends_sentence or gap >= 0.35:
            break
        if (raw_end - float(prev_w["start"])) > 58.5:
            break
        start_idx -= 1
    final_start = max(0.0, float(words[start_idx]["start"]) - 0.28)

    end_idx = next((i for i in range(len(words) - 1, -1, -1) if float(words[i]["start"]) <= raw_end), len(words) - 1)
    while end_idx < len(words) - 1:
        cur_w = words[end_idx]
        nxt_w = words[end_idx + 1]
        gap = float(nxt_w["start"]) - float(cur_w["end"])
        cur_ends_sentence = str(cur_w["word"]).rstrip().endswith((".", "!", "?", "…"))
        if cur_ends_sentence or gap >= 0.38:
            break
        if (float(nxt_w["end"]) - final_start) > 59.5:
            break
        end_idx += 1
    final_end = min(max_video_dur, float(words[end_idx]["end"]) + 0.45)

    if (final_end - final_start) > 60.0:
        final_end = final_start + 59.8
    return round(final_start, 2), round(final_end, 2)


def analyze_context_with_llm(
    words: List[Dict[str, Any]],
    audio_peaks: Set[int],
    chat_spikes: Set[int],
    text_model: str,
    content_style: str,
    custom_keywords: str,
) -> List[Dict[str, Any]]:
    if not words:
        return []

    total_dur = float(words[-1]["end"])
    window_size = 180.0
    step = 145.0
    candidates: List[Dict[str, Any]] = []
    optional_kw = [k.strip().lower() for k in (custom_keywords or "").split(",") if k.strip()]
    is_edited_mode = "Editado" in content_style

    curr = 0.0
    errors_count = 0
    while curr < total_dur:
        w_end = curr + window_size
        win_words = [w for w in words if curr <= float(w["start"]) <= w_end]
        if len(win_words) >= 15:
            lines = []
            buf = []
            line_start = float(win_words[0]["start"])
            for w in win_words:
                buf.append(str(w["word"]))
                if float(w["end"]) - line_start >= 4.5 or str(w["word"]).rstrip().endswith((".", "!", "?")):
                    sec_int = int(line_start)
                    tags = []
                    if not is_edited_mode:
                        if any(s in audio_peaks for s in range(sec_int - 1, sec_int + 6)):
                            tags.append("PICO_AUDIO")
                        if any(s in chat_spikes for s in range(sec_int - 1, sec_int + 6)):
                            tags.append("CHAT_ATIVO")
                    txt_line = " ".join(buf)
                    if optional_kw and any(t in txt_line.lower() for t in optional_kw):
                        tags.append("PALAVRA_CHAVE")
                    tag_str = f' [{", ".join(tags)}]' if tags else ""
                    lines.append(f"[{line_start:.1f}s]{tag_str} {txt_line}")
                    buf = []
                    line_start = float(w["end"])
            if buf:
                lines.append(f"[{line_start:.1f}s] " + " ".join(buf))

            transcript_block = "\n".join(lines)
            criterio = (
                "Priorize: frases impactantes, mudanças bruscas de assunto, histórias curtas completas, piadas e opiniões fortes."
                if is_edited_mode
                else "Priorize: reações genuínas, momentos engraçados, conversas interessantes, tensão/sustos, jogadas absurdas e picos de chat/áudio."
            )

            prompt = f"""Você é um editor sênior especialista em cortes virais para YouTube Shorts, TikTok e Reels.
{criterio}

TRANSCRIÇÃO COM MARCAÇÕES DE TEMPO:
{transcript_block}

REGRAS OBRIGATÓRIAS:
1. Cada corte DEVE ter entre 16 e 58 segundos usando os tempos exatos dos colchetes [123.4s].
2. O corte precisa começar no início de uma ideia/frase e terminar em conclusão natural (nunca no meio de uma frase).
3. Classifique a categoria: "Humor", "Tensão", "Frase Impactante", "Mudança de Assunto", "Reação" ou "Clímax".
4. Dê uma nota de potencial viral de 1 a 10 ("nota").
5. Gere titulo_curto (3-5 palavras), headline_shorts (MÁXIMO 5 PALAVRAS EM CAIXA ALTA), descricao_post (2 linhas) e hashtags (5 tags).

Responda APENAS JSON válido:
{{"cortes": [{{"inicio": 120.0, "fim": 155.0, "categoria": "Humor", "nota": 9, "titulo_curto": "...", "headline_shorts": "...", "descricao_post": "...", "hashtags": "#shorts #viral", "motivo": "..."}}]}}"""

            try:
                parsed = generate_json(text_model, prompt, temperature=0.32, num_ctx=8192)
                for c in parsed.get("cortes", []):
                    ini = float(c.get("inicio", 0))
                    fim = float(c.get("fim", 0))
                    if 14.0 <= (fim - ini) <= 65.0:
                        c["nota"] = float(c.get("nota", 7))
                        c["categoria"] = str(c.get("categoria", "Destaque"))
                        candidates.append(c)
            except Exception as exc:
                errors_count += 1
                logger.error("Falha na análise IA na janela %.1fs-%.1fs: %s", curr, w_end, exc)
        curr += step

    if not candidates and errors_count > 0:
        raise RuntimeError(
            f"A análise de IA falhou em {errors_count} janela(s). Verifique se o Ollama e o modelo '{text_model}' estão ativos."
        )

    # Ordena por nota decrescente para deduplicar mantendo os melhores cortes, depois reordena cronologicamente
    candidates.sort(key=lambda x: float(x.get("nota", 0)), reverse=True)
    dedup: List[Dict[str, Any]] = []
    for c in candidates:
        c_ini, c_fim = float(c["inicio"]), float(c["fim"])
        overlaps = any(not (c_fim <= float(d["inicio"]) + 4.0 or c_ini >= float(d["fim"]) - 4.0) for d in dedup)
        if not overlaps:
            dedup.append(c)

    dedup.sort(key=lambda x: float(x["inicio"]))
    return dedup
