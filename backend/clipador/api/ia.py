"""IA pelo painel: testar a chave da Anthropic, gasto do mes e "Refazer com IA" (video e corte).

So chama o que ja existe em `ai/` e `pipeline.py`; nada aqui muda como a selecao ou os textos sao feitos.

Regras:
- a chave nunca sai daqui: nem na resposta, nem em mensagem de erro, nem em log;
- todo custo e registrado pelo proprio `llm` (usage_events), como nas outras chamadas;
- "Refazer com IA" nunca mexe em corte aprovado ou com publicacao (agendada, em andamento ou feita).
"""

from __future__ import annotations

import copy
import os
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from .. import storage
from ..ai import llm
from ..config import get_settings
from ..db import utcnow
from ..jobs.queue import cancel_for, enqueue
from ..models import Clip, Job, Project, Publication, UsageEvent, Video
from ..security import DbSession, get_current_user
from .serializers import iso, video_out

# incluido no roteador de sistema (prefixo /api): main.py nao precisa saber deste modulo
router = APIRouter(tags=["ia"], dependencies=[Depends(get_current_user)])

# Publicacao nestes estados prende o corte: a IA nao troca o que ja foi (ou vai ser) postado.
LOCKING_PUBLICATIONS = ("pending_approval", "scheduled", "queued", "publishing", "published", "needs_action",
                        "sent_to_inbox", "ready_manual")

# Ordem de grandeza de cada chamada quando ainda nao ha historico nesta instalacao (tokens). O historico real
# (usage_events) substitui estes numeros assim que existir.
# Medido com claude-opus-5-5 em lives reais (nov/2026): titulo e gancho de 1 corte ~1,5 mil/160; textos por
# plataforma ~2,8 mil/400; selecao de uma parte de 6,5 min com chat ~7,2 mil/780; revisao dos escolhidos ~1,8 mil/310.
DEFAULT_TOKENS = {
    "selecao_cortes": {"in_base": 3500, "out": 1200},
    "avaliar_cortes": {"in": 1900, "out": 400},
    "titulos_cortes": {"in_base": 1300, "in": 2500, "out": 500},
    "metadados": {"in_base": 2300, "in": 2800, "out": 700},
    "teste_chave": {"in": 230, "out": 20},
}
CHARS_PER_TOKEN = 3.2  # portugues no tokenizador do Claude (estimativa conservadora)
SELECTION_WINDOW, SELECTION_OVERLAP = 600.0, 45.0  # mesmas janelas de ai/selection.py::_llm_candidates

_KEY_PATTERN = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")


def _redact(text: str) -> str:
    """Tira da mensagem qualquer coisa com cara de chave (e a propria chave, se aparecer)."""
    out = _KEY_PATTERN.sub("sk-ant-…", str(text or ""))
    key = get_settings().anthropic_api_key
    if key and len(key) >= 8:
        out = out.replace(key, "…")
    return out[:400]


# ============================================================================ gasto do mes
def _month_start():
    return utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def spend_status() -> dict:
    s = get_settings()
    info = llm.resolve()
    spent = llm.month_spend_usd()
    budget = float(s.monthly_budget_usd or 0)
    return {
        "provider": info.provider,
        "model": info.model,
        "paid": info.provider == "anthropic",
        "detail": info.detail,
        "key_configured": bool(s.anthropic_api_key),
        "anthropic_model": s.anthropic_model,
        "spent_usd": round(spent, 4),
        "budget_usd": budget,
        "remaining_usd": round(max(0.0, budget - spent), 4) if budget > 0 else None,
        "budget_reached": budget > 0 and spent >= budget,
        "month_start": iso(_month_start()),
        # variavel de ambiente real vence o arquivo: editar o limite pelo painel nao teria efeito
        "budget_overridden": "CLIPADOR_MONTHLY_BUDGET_USD" in {k.upper() for k in os.environ},
    }


@router.get("/ai/status")
def ai_status() -> dict:
    """Provedor em uso e gasto com IA neste mes (para Configuracoes e Painel)."""
    return spend_status()


# ============================================================================ testar a chave
KEY_TEST_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["ok"],
                   "properties": {"ok": {"type": "boolean"}}}


def _classify(exc: Exception, model: str) -> tuple[str, str]:
    """(status, mensagem em portugues) a partir do erro do SDK (guardado em __cause__ pelo llm)."""
    import anthropic

    if isinstance(exc, llm.BudgetExceeded):
        return "budget", (f"{exc} Aumente o limite mensal abaixo (ou use 0 para não limitar) e teste de novo.")
    cause = exc.__cause__
    text = str(getattr(cause, "message", "") or cause or exc).lower()
    if isinstance(cause, anthropic.AuthenticationError):
        return "invalid_key", ("Chave inválida: a Anthropic recusou esta chave. Confira se ela foi copiada inteira "
                               "(começa com sk-ant-) e se não foi apagada no console da Anthropic.")
    if isinstance(cause, anthropic.PermissionDeniedError):
        return "no_permission", (f"Sem permissão: a chave foi aceita, mas não pode usar o modelo {model}. Confira "
                                 "as permissões da chave e do workspace no console da Anthropic.")
    if "credit balance" in text or "billing" in text or getattr(cause, "status_code", 0) == 402:
        return "no_credit", ("Sem crédito: a chave é válida, mas a conta da Anthropic está sem saldo. Adicione "
                             "crédito em console.anthropic.com, em Billing, e teste de novo.")
    if isinstance(cause, anthropic.NotFoundError):
        return "model_not_found", (f"A chave funciona, mas o modelo “{model}” não foi encontrado. Confira o nome "
                                   "do modelo do Claude no grupo de Inteligência artificial.")
    if isinstance(cause, anthropic.RateLimitError):
        return "rate_limited", ("A Anthropic limitou as requisições desta chave agora (limite por minuto). Espere um "
                                "pouco e teste de novo.")
    if isinstance(cause, anthropic.APIConnectionError):
        return "offline", "Sem conexão com a Anthropic. Confira a internet deste computador e teste de novo."
    if getattr(cause, "status_code", 0) in (500, 502, 503, 529):
        return "unavailable", "A Anthropic está instável ou sobrecarregada agora. Tente de novo em alguns minutos."
    return "error", _redact(f"A chamada de teste falhou: {exc}")


@router.post("/ai/test-key")
def test_key() -> dict:
    """Chamada minima ao Claude com a chave salva: modelo configurado, esforco baixo e resposta curta.

    Testa a chave mesmo que o provedor escolhido seja outro (Ollama ou nenhum). O custo entra no gasto do mes.
    """
    s = get_settings()
    model = s.anthropic_model
    base = {"model": model, "cost_usd": 0.0}
    if not s.anthropic_api_key:
        return {**base, "ok": False, "status": "no_key",
                "message": "Nenhuma chave da Anthropic salva. Cole a chave no campo “Chave da API da Anthropic”, "
                           "salve e teste de novo."}
    before = llm.month_spend_usd()
    status, message = "ok", ""
    try:
        llm._anthropic_json(llm.LLMInfo("anthropic", model, True),
                            "Você responde só com o JSON pedido.", "Responda com ok = true.", KEY_TEST_SCHEMA,
                            [], "teste_chave", "low", 256)
    except llm.LLMError as exc:
        if "cortada por limite" in str(exc):
            pass  # a resposta veio (so passou do tamanho): a chave funcionou
        else:
            status, message = _classify(exc, model)
    except Exception as exc:  # noqa: BLE001  (qualquer outra falha vira mensagem, nunca a chave)
        status, message = "error", _redact(f"A chamada de teste falhou ({type(exc).__name__}).")
    cost = max(0.0, llm.month_spend_usd() - before)
    if status == "ok":
        message = f"Funcionou: a chave respondeu com o modelo {model}."
    return {**base, "ok": status == "ok", "status": status, "message": message, "cost_usd": round(cost, 6),
            "spend": spend_status()}


# ============================================================================ estimativas
def _history() -> dict[str, dict]:
    """Media de tokens de entrada/saida por finalidade, das ultimas chamadas pagas desta instalacao."""
    with_rows: dict[str, list[tuple[float, float]]] = {}
    from ..db import session_scope

    with session_scope() as db:
        rows = db.scalars(select(UsageEvent).where(UsageEvent.kind == "llm_tokens", UsageEvent.provider == "anthropic")
                          .order_by(UsageEvent.id.desc()).limit(400)).all()
        for ev in rows:
            d = ev.detail or {}
            purpose = str(d.get("purpose") or "")
            bucket = with_rows.setdefault(purpose, [])
            if len(bucket) < 40:
                bucket.append((float(d.get("input") or 0), float(d.get("output") or 0)))
    return {p: {"in": sum(a for a, _ in v) / len(v), "out": sum(b for _, b in v) / len(v), "n": len(v)}
            for p, v in with_rows.items() if v}


def _prices() -> tuple[float, float]:
    return llm.ANTHROPIC_PRICES.get(get_settings().anthropic_model, (4.0, 20.0))


def _out_tokens(hist: dict, purpose: str) -> float:
    h = hist.get(purpose)
    return h["out"] if h else DEFAULT_TOKENS[purpose]["out"]


def _in_tokens(hist: dict, purpose: str) -> float:
    h = hist.get(purpose)
    return h["in"] if h else DEFAULT_TOKENS[purpose]["in"]


def _item(key: str, label: str, calls: int, tokens_in: float, tokens_out: float, max_calls: int | None = None) -> dict:
    """Uma linha da estimativa: `calls` e o esperado; `max_calls`, o maximo (ex.: todos os cortes pedidos)."""
    return {"key": key, "label": label, "calls": calls, "max_calls": max(calls, max_calls or calls),
            "per_call_in": tokens_in, "per_call_out": tokens_out}


def _finish(items: list[dict], provider: str, calibrated: bool) -> dict:
    pin, pout = _prices()
    paid = provider == "anthropic"

    def cost(calls: int, i: dict) -> float:
        return calls * (i["per_call_in"] * pin + i["per_call_out"] * pout) / 1e6 if paid else 0.0

    usd = sum(cost(i["calls"], i) for i in items)
    # o pensamento adaptativo e o tamanho das respostas variam de uma chamada para outra: o teto soma o maximo de
    # chamadas com folga de 40%; e uma referencia, nao uma garantia
    high = sum(cost(i["max_calls"], i) for i in items) * 1.4
    out_items = [{"key": i["key"], "label": i["label"], "calls": i["calls"], "max_calls": i["max_calls"],
                  "input_tokens": int(i["calls"] * i["per_call_in"]), "output_tokens": int(i["calls"] * i["per_call_out"]),
                  "usd": round(cost(i["calls"], i), 4)} for i in items]
    status = spend_status()
    return {
        "provider": provider, "model": status["model"], "paid": paid,
        "calls": sum(i["calls"] for i in items), "usd": round(usd, 4), "usd_high": round(high, 4),
        "items": out_items,
        "spent_usd": status["spent_usd"], "budget_usd": status["budget_usd"],
        "remaining_usd": status["remaining_usd"], "budget_reached": status["budget_reached"],
        "fits_budget": status["remaining_usd"] is None or high <= status["remaining_usd"],
        "basis": ("Estimativa pela tabela de preços embutida e pelo tamanho da transcrição"
                  + (", calibrada pelas últimas chamadas desta instalação" if calibrated else "")
                  + ". O valor real é registrado no gasto do mês." if paid else
                  "IA local: sem custo por uso (só o processamento na sua máquina)."),
    }


def _require_ai() -> str:
    info = llm.resolve()
    if info.provider == "none":
        raise HTTPException(409, "Nenhuma IA configurada. Salve a chave da Anthropic em Configurações → Chaves e "
                                 "integrações (ou ligue o Ollama) e tente de novo.")
    if info.provider == "anthropic":
        status = spend_status()
        if status["budget_reached"]:
            raise HTTPException(409, f"Limite mensal de gastos com IA atingido (US$ {status['spent_usd']:.2f} de "
                                     f"US$ {status['budget_usd']:.2f}). Aumente o limite em Configurações para "
                                     "continuar.")
    return info.provider


# ============================================================================ refazer selecao (video)
def _analysis_paths(v: Video) -> tuple[Path, Path]:
    vdir = get_settings().videos_dir / str(v.id)
    return vdir / "transcript.json", vdir / "signals.npz"


def _locked_clip_ids(db, clip_ids: list[int]) -> set[int]:
    if not clip_ids:
        return set()
    return set(db.scalars(select(Publication.clip_id).where(
        Publication.clip_id.in_(clip_ids), Publication.status.in_(LOCKING_PUBLICATIONS))).all())


def _replaceable(db, v: Video) -> tuple[list[Clip], dict]:
    """Cortes que a nova selecao pode trocar: automaticos, pendentes e sem nenhuma publicacao.

    Ficam: aprovados, rejeitados (a decisao do usuario continua valendo e o trecho nao volta), manuais, cortes
    longos, variacoes (e quem tem variacao), cortes com publicacao e os que estao renderizando agora.
    """
    rows = db.scalars(select(Clip).where(Clip.video_id == v.id)).all()
    ids = [c.id for c in rows]
    any_pub = set(db.scalars(select(Publication.clip_id).where(Publication.clip_id.in_(ids))).all()) if ids else set()
    parents = {c.variant_of for c in rows if c.variant_of}
    out, kept = [], {"approved": 0, "published": 0, "manual": 0, "other": 0}
    for c in rows:
        manual = (c.signals or {}).get("fonte") == "manual" or (c.plan or {}).get("format") == "horizontal"
        if c.approval == "approved":
            kept["approved"] += 1
        elif c.id in any_pub:
            kept["published"] += 1
        elif manual:
            kept["manual"] += 1
        elif c.approval != "pending" or c.variant_of or c.id in parents or c.status == "rendering":
            kept["other"] += 1
        else:
            out.append(c)
    return out, kept


def _video_estimate(db, v: Video) -> dict:
    from ..pipeline import clips_wanted, load_transcript, prefs_of

    tpath, spath = _analysis_paths(v)
    if not tpath.exists() or not spath.exists():
        raise HTTPException(409, "A análise do vídeo ainda não terminou.")
    project = db.get(Project, v.project_id)
    prefs = prefs_of(project)
    tr = load_transcript(tpath, prefs)
    total = float(v.duration or (tr.segments[-1]["end"] if tr.segments else 0.0))
    hist = _history()
    windows, sel_in = 0, 0.0
    t = 0.0
    while t < total:
        t_end = min(total, t + SELECTION_WINDOW)
        chars = sum(len(s.get("text", "")) + 24 for s in tr.segments if s["end"] > t and s["start"] < t_end)
        windows += 1
        sel_in += DEFAULT_TOKENS["selecao_cortes"]["in_base"] + chars / CHARS_PER_TOKEN
        if t_end >= total:
            break
        t += SELECTION_WINDOW - SELECTION_OVERLAP
    # o chat anexado tambem entra no pedido da selecao: mede pelo historico quando ele existe
    h_sel = hist.get("selecao_cortes")
    if h_sel and windows:
        sel_in = max(sel_in, h_sel["in"] * windows * 0.8)
    n_max = clips_wanted(prefs, total) if total else 0
    if ((v.summary or {}).get("live") or {}).get("kind") == "mark":
        # video de um momento marcado na live (ou sugestao do chat aceita): a selecao procura um corte so
        n_max = n_expected = 1 if total else 0
    else:
        # a selecao raramente fica com todos os cortes pedidos (repeticoes, trechos fracos, partes de live): o
        # esperado e metade, e no maximo 1 a cada 5 min de video (lives reais com o Claude: 1 corte por parte de
        # 5-6,5 min); o teto conta todos
        n_expected = max(1, min(round(n_max / 2), round(total / 300.0))) if n_max else 0
    s_word = lambda n, one, many: one if n == 1 else many  # noqa: E731
    items = [
        _item("selecao", f"Escolha dos momentos ({windows} {s_word(windows, 'trecho', 'trechos')} de até 10 min da "
                         "transcrição)", windows, sel_in / max(1, windows), _out_tokens(hist, "selecao_cortes")),
        _item("revisao", "Revisão dos cortes achados só pelos sinais (volume, movimento, chat)", 1, _in_tokens(hist, "avaliar_cortes"),
              _out_tokens(hist, "avaliar_cortes")),
        _item("titulos", "Títulos e ganchos dos cortes", 1, _in_tokens(hist, "titulos_cortes"),
              _out_tokens(hist, "titulos_cortes")),
        _item("textos", f"Textos por plataforma dos cortes novos (cerca de {n_expected}, no máximo {n_max}; no "
                        "render)", n_expected, _in_tokens(hist, "metadados"), _out_tokens(hist, "metadados"),
              max_calls=n_max),
    ]
    return _finish(items, llm.resolve().provider, bool(hist))


def _clip_brief(c: Clip) -> dict:
    return {"id": c.id, "title": c.title, "start": c.start, "end": c.end, "status": c.status, "approval": c.approval}


def _video_preview(db, v: Video) -> dict:
    replace, kept = _replaceable(db, v)
    return {"estimate": _video_estimate(db, v), "replace": [_clip_brief(c) for c in replace], "kept": kept}


def _video_guard(db, v: Video) -> None:
    if not v.path or not Path(v.path).exists():
        raise HTTPException(400, "O arquivo original não está mais disponível.")
    active = db.scalars(select(Job).where(Job.video_id == v.id, Job.type.like("video.%"),
                                          Job.status.in_(("queued", "running")))).first()
    if active:
        raise HTTPException(409, "Este vídeo já está sendo processado.")


@router.get("/videos/{video_id}/ai-redo")
def video_ai_preview(video_id: int, db: DbSession) -> dict:
    """O que "Refazer com IA" vai fazer neste video e quanto deve custar (nada e executado)."""
    v = db.get(Video, video_id)
    if v is None:
        raise HTTPException(404, "Vídeo não encontrado.")
    return _video_preview(db, v)


class VideoRedoIn(BaseModel):
    replace_pending: bool = True


@router.post("/videos/{video_id}/ai-redo")
def video_ai_redo(video_id: int, body: VideoRedoIn, db: DbSession) -> dict:
    """Refaz a selecao dos cortes com a IA. Aprovados, publicados, manuais e rejeitados ficam como estao."""
    v = db.get(Video, video_id)
    if v is None:
        raise HTTPException(404, "Vídeo não encontrado.")
    _video_guard(db, v)
    _require_ai()
    preview = _video_preview(db, v)
    removed = 0
    if body.replace_pending:
        replace, _ = _replaceable(db, v)
        for c in replace:
            cancel_for(db, clip_id=c.id)
            storage.remove_tree(get_settings().clips_dir / str(c.id))
            from ..exports import unexport

            unexport(c)
            db.delete(c)
            removed += 1
    v.status, v.stage, v.error = "processing", "select", ""
    db.commit()
    if ((v.summary or {}).get("live") or {}).get("kind") == "mark":
        from ..live import reopen_mark_for_redo

        # a marca volta a "seleção em andamento": sem corte no fim, ela falha e a parte dona refaz o momento
        reopen_mark_for_redo(v.id)
    enqueue(db, "video.select", {"video_id": v.id, "force": False}, dedupe_key=f"video.select:{v.id}",
            video_id=v.id)
    return {"video": video_out(v), "replaced": removed, "estimate": preview["estimate"]}


# ============================================================================ refazer textos (corte)
def _clip_context(db, c: Clip) -> dict:
    """Tudo o que o render passa para `generate_metadata`, montado do mesmo jeito (pipeline.render)."""
    from ..pipeline import effective_language, prefs_of
    from ..profiles import MOMENT_KINDS

    v = db.get(Video, c.video_id)
    project = db.get(Project, c.project_id)
    plan = dict(c.plan or {})
    brand = dict(project.brand or {})
    prefs = prefs_of(project)
    game = project.game or (v.game if v and v.game_source in ("manual", "project", "heuristic") else "")
    language = effective_language(v.language if v else None, v.language_confidence if v else None, project.language,
                                  has_speech=bool(plan.get("words")))
    patterns = [f["value"] for f in (plan.get("references") or {}).get("features", [])
                if str(f.get("feature", "")).lower().startswith("título") and f.get("applied", True)]
    return {
        "video": v, "project": project, "prefs": prefs, "plan": plan, "game": game, "language": language,
        "kind_label": MOMENT_KINDS.get(c.kind, c.kind), "patterns": patterns,
        "streamer": dict(brand.get("streamer") or {}),
        "rights": str(prefs.get("source_rights") or "own"), "title_style": str(prefs.get("title_style") or "cortes"),
        "fmt": "horizontal" if plan.get("format") == "horizontal" else "vertical",
        "chat": dict((c.signals or {}).get("chat_assunto") or {}),
        "transcript": " ".join(w["text"] for w in plan.get("words", [])),
    }


def _clip_guard(db, c: Clip) -> None:
    if c.approval == "approved":
        raise HTTPException(409, "Este corte já foi aprovado: a IA não mexe em cortes aprovados. Edite os textos à "
                                 "mão, se precisar.")
    if _locked_clip_ids(db, [c.id]):
        raise HTTPException(409, "Este corte tem publicação agendada, em andamento ou feita: a IA não troca os "
                                 "textos dele.")


def _clip_estimate(ctx: dict) -> dict:
    hist = _history()
    chars = len(ctx["transcript"])
    # entrada: a parte fixa do pedido mais a fala do trecho (cortada como os modulos de ai/ cortam)
    items = [
        _item("titulo", "Título e gancho na tela", 1,
              DEFAULT_TOKENS["titulos_cortes"]["in_base"] + min(chars, 900) / CHARS_PER_TOKEN,
              _out_tokens(hist, "titulos_cortes")),
        _item("textos", "Descrição, legendas e hashtags por plataforma", 1,
              DEFAULT_TOKENS["metadados"]["in_base"] + min(chars, 3000) / CHARS_PER_TOKEN,
              _out_tokens(hist, "metadados")),
    ]
    return _finish(items, llm.resolve().provider, bool(hist))


@router.get("/clips/{clip_id}/ai-texts")
def clip_ai_preview(clip_id: int, db: DbSession) -> dict:
    c = db.get(Clip, clip_id)
    if c is None:
        raise HTTPException(404, "Corte não encontrado.")
    blocked = ""
    try:
        _clip_guard(db, c)
    except HTTPException as exc:
        blocked = str(exc.detail)
    return {"estimate": _clip_estimate(_clip_context(db, c)), "blocked": blocked}


@router.post("/clips/{clip_id}/ai-texts")
def clip_ai_texts(clip_id: int, db: DbSession) -> dict:
    """Refaz so os textos do corte com a IA: titulo, gancho na tela, descricao/legendas e hashtags.

    O trecho, o enquadramento e o resto da edicao nao mudam. Se o gancho mudar, o corte fica "precisa
    renderizar de novo" (o gancho e gravado no video); os outros textos valem sem novo render.
    """
    from ..ai.metadata import generate_metadata
    from ..ai.selection import Candidate, _fill_missing_text
    from ..pipeline import load_transcript
    from .library import _clip

    c = db.get(Clip, clip_id)
    if c is None:
        raise HTTPException(404, "Corte não encontrado.")
    _clip_guard(db, c)
    _require_ai()
    ctx = _clip_context(db, c)
    before = llm.month_spend_usd()

    # 1) titulo e gancho a partir da fala do trecho (mesma chamada da selecao para cortes sem texto)
    new_title, new_hook, text_ok = c.title, "", False
    tpath, _ = _analysis_paths(ctx["video"]) if ctx["video"] else (None, None)
    if tpath is not None and tpath.exists():
        tr = load_transcript(tpath, ctx["prefs"])
        n_words = len(tr.words(c.start, c.end))
        if n_words >= 4:
            sig = dict(c.signals or {})
            cand = Candidate(start=c.start, end=c.end, kind=c.kind, title="", hook_text="", reason=c.reason,
                             signals={"palavras": n_words, "chat_risadas": float(sig.get("chat_risadas") or 0),
                                      "chat_hype": float(sig.get("chat_hype") or 0)})
            if _fill_missing_text([cand], tr, ctx["game"]) and cand.title:
                text_ok = True
                new_title, new_hook = cand.title, cand.hook_text

    # 2) descricao, legendas e hashtags por plataforma (mesma chamada do render)
    meta = generate_metadata(title=new_title, hook_text=new_hook or ((ctx["plan"].get("hook") or {}).get("text") or ""),
                             reason=c.reason, transcript=ctx["transcript"], game=ctx["game"],
                             kind_label=ctx["kind_label"], language=ctx["language"],
                             tone=ctx["project"].tone, niche=ctx["project"].niche,
                             audience=ctx["project"].audience, channel=ctx["project"].channel_name,
                             title_patterns=ctx["patterns"], streamer=ctx["streamer"], rights=ctx["rights"],
                             title_style=ctx["title_style"], fmt=ctx["fmt"], chat=ctx["chat"])
    meta_ok = str(meta.get("source") or "").startswith("IA")
    cost = max(0.0, llm.month_spend_usd() - before)
    if not text_ok and not meta_ok:
        raise HTTPException(502, "A IA não conseguiu refazer os textos agora e nada foi alterado. Confira a chave "
                                 "em Configurações (botão “Testar chave”) e tente de novo."
                                 + (f" Custo desta tentativa: US$ {cost:.4f}." if cost else ""))

    # aplicado so agora, depois das chamadas (o corte pode ter mudado enquanto a IA respondia)
    db.refresh(c)
    _clip_guard(db, c)
    changed: list[str] = []
    needs_render = False
    if text_ok and new_title and new_title != c.title:
        c.title = new_title[:300]
        changed.append("título")
    plan = copy.deepcopy(c.plan or {})
    hook = plan.get("hook")
    if text_ok and new_hook and isinstance(hook, dict) and hook.get("text") != new_hook:
        plan["hook"] = {**hook, "text": new_hook}
        c.plan = plan
        c.render_hash = ""  # o gancho e gravado no video: precisa renderizar de novo
        needs_render = c.status == "rendered" or bool(c.output_path)
        changed.append("gancho")
    if meta_ok:
        c.meta = meta
        changed += ["descrição", "legendas", "hashtags"]
    db.commit()
    notes = []
    if not text_ok:
        notes.append("O título e o gancho ficaram como estavam (o trecho tem pouca fala, ou a IA não respondeu).")
    if not meta_ok:
        notes.append("Os textos por plataforma ficaram como estavam (sem fala nem chat no trecho, ou a IA não "
                     "respondeu).")
    if text_ok and new_hook == "" and isinstance(hook, dict):
        notes.append("A IA não achou um gancho fiel ao trecho: o gancho atual foi mantido.")
    return {"clip": _clip(c, full=True), "changed": changed, "needs_render": needs_render,
            "cost_usd": round(cost, 6), "notes": notes, "spend": spend_status()}
