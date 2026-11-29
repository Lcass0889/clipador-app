"""Provedores de IA com saida JSON validada por schema.

- anthropic : API do Claude (SDK oficial), saida estruturada via `output_config.format`.
- ollama    : modelo local, sem custo por uso.
- none      : sem IA; os modulos chamadores usam suas heuristicas.

Todo consumo e registrado em `usage_events` para estimativa de custo e aplicacao do limite mensal.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import func, select

from ..config import get_settings
from ..db import session_scope, utcnow
from ..models import UsageEvent

# US$ por milhao de tokens (entrada, saida). Tabela de referencia; confira os precos atuais do provedor.
ANTHROPIC_PRICES = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


class LLMError(RuntimeError):
    pass


class BudgetExceeded(LLMError):
    pass


@dataclass
class LLMInfo:
    provider: str
    model: str
    vision: bool
    detail: str = ""


def month_spend_usd() -> float:
    start = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    with session_scope() as db:
        return float(db.scalar(select(func.coalesce(func.sum(UsageEvent.cost_usd), 0.0))
                               .where(UsageEvent.created_at >= start)) or 0.0)


def record_usage(kind: str, provider: str, amount: float, unit: str, cost_usd: float = 0.0,
                 detail: dict | None = None) -> None:
    with session_scope() as db:
        db.add(UsageEvent(kind=kind, provider=provider, amount=amount, unit=unit, cost_usd=cost_usd,
                          detail=detail or {}))


def usage_since(kind: str, hours: float) -> float:
    with session_scope() as db:
        return float(db.scalar(select(func.coalesce(func.sum(UsageEvent.amount), 0.0)).where(
            UsageEvent.kind == kind, UsageEvent.created_at >= utcnow() - timedelta(hours=hours))) or 0.0)


def _image_b64(path: Path) -> tuple[str, str]:
    data = base64.standard_b64encode(path.read_bytes()).decode("ascii")
    media = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return data, media


# ----------------------------------------------------------------------------- Ollama
OLLAMA_RETRY_SECONDS = 30.0  # lista vazia ou incompleta (Ollama fechado, falha em /api/show): consulta de novo logo
OLLAMA_TTL_SECONDS = 300.0   # lista completa: revalida de tempos em tempos (modelo baixado depois)
_ollama_probe: dict[str, tuple[float, bool]] = {}  # url -> (momento da consulta, lista completa?)
_ollama_fresh: dict[str, list[dict]] = {}  # resultado de uma reconsulta, a caminho do cache
_ollama_refreshing: set[str] = set()
_ollama_lock = threading.Lock()


def _query_ollama(url: str) -> list[dict]:
    """Consulta o Ollama agora e anota quando foi e se a lista veio completa."""
    try:
        r = httpx.get(f"{url}/api/tags", timeout=4)
        r.raise_for_status()
        models = r.json().get("models", [])
    except (httpx.HTTPError, ValueError):
        _ollama_probe[url] = (time.monotonic(), False)
        return []
    out = []
    complete = True
    for m in models:
        caps: list[str] = []
        try:
            show = httpx.post(f"{url}/api/show", json={"model": m["name"]}, timeout=6)
            show.raise_for_status()
            caps = show.json().get("capabilities") or []
        except (httpx.HTTPError, ValueError):
            complete = False
        out.append({"name": m["name"], "size": m.get("size", 0), "caps": caps})
    _ollama_probe[url] = (time.monotonic(), complete and bool(out))
    return out


@lru_cache(maxsize=4)
def _ollama_models(url: str) -> list[dict]:
    fresh = _ollama_fresh.pop(url, None)
    return fresh if fresh is not None else _query_ollama(url)


def _refresh_ollama(url: str) -> None:
    try:
        _ollama_fresh[url] = _query_ollama(url)
        _ollama_models.cache_clear()  # a proxima leitura pega o resultado novo
    finally:
        with _ollama_lock:
            _ollama_refreshing.discard(url)


def _ollama_list(url: str) -> list[dict]:
    """Lista de modelos com validade: o resultado guardado por `_ollama_models` nao vale para sempre.

    Sem isto, um Ollama que ainda nao estava no ar quando o Clipador abriu (ou um modelo baixado depois)
    ficaria invisivel ate o programa ser reiniciado. A reconsulta roda em segundo plano e quem chamou recebe
    a lista anterior: com o Ollama fechado, a tentativa de conexao leva cerca de 2 s no Windows, tempo que
    nao pode cair em cada leitura de /api/settings.
    """
    probe = _ollama_probe.get(url)
    if probe is not None and time.monotonic() - probe[0] > (OLLAMA_TTL_SECONDS if probe[1] else OLLAMA_RETRY_SECONDS):
        with _ollama_lock:
            start = url not in _ollama_refreshing
            _ollama_refreshing.add(url)
        if start:
            threading.Thread(target=_refresh_ollama, args=(url,), daemon=True, name="clipador-ollama").start()
    return _ollama_models(url)


def _pick_ollama(vision: bool) -> str:
    s = get_settings()
    if vision and s.ollama_vision_model:
        return s.ollama_vision_model
    if not vision and s.ollama_model:
        return s.ollama_model
    models = [m for m in _ollama_list(s.ollama_url.rstrip("/"))
              if "embedding" not in m["caps"] or "completion" in m["caps"]]
    models = [m for m in models if "embed" not in m["name"]]
    if vision:
        models = [m for m in models if "vision" in m["caps"]]
    else:
        plain = [m for m in models if "vision" not in m["caps"]]
        models = plain or models
    if not models:
        return ""
    return max(models, key=lambda m: m["size"])["name"]


# ----------------------------------------------------------------------------- resolucao
def resolve(vision: bool = False) -> LLMInfo:
    s = get_settings()
    want = s.llm_provider
    if want in ("auto", "anthropic") and s.anthropic_api_key:
        return LLMInfo("anthropic", s.anthropic_model, True)
    if want == "anthropic":
        return LLMInfo("none", "", False, "CLIPADOR_ANTHROPIC_API_KEY não configurada.")
    if want in ("auto", "ollama"):
        model = _pick_ollama(vision)
        if model:
            return LLMInfo("ollama", model, vision)
        if want == "ollama":
            return LLMInfo("none", "", False, "Ollama indisponível ou sem modelo compatível.")
    return LLMInfo("none", "", False, "Nenhum provedor de IA configurado; usando heurísticas locais.")


def available(vision: bool = False) -> bool:
    return resolve(vision).provider != "none"


def complete_json(
    system: str,
    user: str,
    schema: dict[str, Any],
    *,
    images: list[Path] | None = None,
    purpose: str = "geral",
    effort: str = "medium",
    max_tokens: int = 16000,
) -> dict[str, Any]:
    """Pede ao modelo um objeto JSON que respeite `schema`. Levanta LLMError em caso de falha."""
    info = resolve(vision=bool(images))
    if info.provider == "none":
        raise LLMError(info.detail or "IA indisponível.")
    if info.provider == "anthropic":
        return _anthropic_json(info, system, user, schema, images or [], purpose, effort, max_tokens)
    return _ollama_json(info, system, user, schema, images or [], purpose)


def _anthropic_json(info: LLMInfo, system: str, user: str, schema: dict, images: list[Path], purpose: str,
                    effort: str, max_tokens: int) -> dict:
    import anthropic

    s = get_settings()
    spent = month_spend_usd()
    if s.monthly_budget_usd > 0 and spent >= s.monthly_budget_usd:
        raise BudgetExceeded(
            f"Limite mensal de gastos com IA atingido (US$ {spent:.2f} de US$ {s.monthly_budget_usd:.2f}).")
    client = anthropic.Anthropic(api_key=s.anthropic_api_key)
    content: list[dict] = []
    for img in images:
        data, media = _image_b64(img)
        content.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
    content.append({"type": "text", "text": user})
    kwargs: dict[str, Any] = dict(
        model=info.model,
        max_tokens=max_tokens,
        system=system,
        thinking={"type": "adaptive"},
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": content}],
    )
    try:
        try:
            # Fallback do lado do servidor: se o modelo recusar por politica, outro modelo conclui a chamada.
            resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                                               **kwargs)
        except anthropic.BadRequestError as exc:
            if "fallback" not in str(exc).lower():
                raise
            resp = client.messages.create(**kwargs)
    except anthropic.AuthenticationError as exc:
        raise LLMError("Chave da API da Anthropic inválida.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise LLMError("A chave da Anthropic não tem permissão para este modelo.") from exc
    except anthropic.NotFoundError as exc:
        raise LLMError(f"Modelo não encontrado: {info.model}.") from exc
    except anthropic.RateLimitError as exc:
        raise LLMError("Limite de requisições da Anthropic atingido; tente novamente em instantes.") from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"Erro da API da Anthropic ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise LLMError("Sem conexão com a API da Anthropic.") from exc

    usage = resp.usage
    tin = int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "cache_read_input_tokens", 0) or 0) \
        + int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    tout = int(getattr(usage, "output_tokens", 0) or 0)
    served = getattr(resp, "model", info.model) or info.model
    pin, pout = ANTHROPIC_PRICES.get(served, ANTHROPIC_PRICES.get(info.model, (4.0, 20.0)))
    record_usage("llm_tokens", "anthropic", tin + tout, "tokens", cost_usd=(tin * pin + tout * pout) / 1_000_000,
                 detail={"model": served, "input": tin, "output": tout, "purpose": purpose})
    if resp.stop_reason == "refusal":
        raise LLMError("O modelo recusou a solicitação.")
    if resp.stop_reason == "max_tokens":
        raise LLMError("A resposta do modelo foi cortada por limite de tamanho.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise LLMError("O modelo devolveu um JSON inválido.") from exc


def _ollama_json(info: LLMInfo, system: str, user: str, schema: dict, images: list[Path], purpose: str) -> dict:
    s = get_settings()
    msg: dict[str, Any] = {"role": "user", "content": user}
    if images:
        msg["images"] = [_image_b64(p)[0] for p in images]
    body = {
        "model": info.model,
        "messages": [{"role": "system", "content": system}, msg],
        "format": schema,
        "stream": False,
        "think": False,
        "options": {"temperature": 0.2, "num_ctx": 16384},
        "keep_alive": "2m",
    }
    try:
        r = httpx.post(f"{s.ollama_url.rstrip('/')}/api/chat", json=body, timeout=600)
        if r.status_code == 400 and "think" in r.text:
            body.pop("think")
            r = httpx.post(f"{s.ollama_url.rstrip('/')}/api/chat", json=body, timeout=600)
        r.raise_for_status()
        data = r.json()
    except httpx.HTTPError as exc:
        raise LLMError(f"Falha ao consultar o Ollama local: {exc}") from exc
    record_usage("llm_tokens", "ollama",
                 float(data.get("prompt_eval_count", 0) + data.get("eval_count", 0)), "tokens", 0.0,
                 {"model": info.model, "purpose": purpose})
    text = (data.get("message") or {}).get("content", "")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise LLMError("O modelo local devolveu um JSON inválido.") from exc


def unload_ollama() -> None:
    """Libera a VRAM do modelo local antes de tarefas pesadas na GPU (transcricao)."""
    s = get_settings()
    for vision in (False, True):
        model = _pick_ollama(vision)
        if model:
            try:
                httpx.post(f"{s.ollama_url.rstrip('/')}/api/generate", json={"model": model, "keep_alive": 0},
                           timeout=5)
            except httpx.HTTPError:
                pass
