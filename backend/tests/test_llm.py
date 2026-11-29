"""Provedor Claude exercitado com o SDK oficial apontado para um servidor local falso.

Nao substitui um teste com credencial real, mas confirma: o SDK aceita os parametros enviados,
a resposta estruturada e lida, o custo e registrado e o limite mensal e aplicado.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from sqlalchemy import select

from clipador.ai import llm
from clipador.db import session_scope
from clipador.models import UsageEvent

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["game"],
          "properties": {"game": {"type": "string"}}}


class FakeAnthropic(BaseHTTPRequestHandler):
    requests: list[dict] = []
    reply: dict = {}
    status = 200

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        FakeAnthropic.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
        data = json.dumps(FakeAnthropic.reply).encode()
        self.send_response(FakeAnthropic.status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_api(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), FakeAnthropic)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeAnthropic.requests = []
    FakeAnthropic.status = 200
    FakeAnthropic.reply = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps({"game": "Valorant"})}],
        "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 1200, "output_tokens": 300},
    }
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("CLIPADOR_ANTHROPIC_API_KEY", "sk-ant-teste")
    monkeypatch.setenv("CLIPADOR_LLM_PROVIDER", "anthropic")
    from clipador import config

    config.get_settings.cache_clear()
    yield FakeAnthropic
    server.shutdown()


def test_claude_request_shape_and_cost_accounting(fake_api):
    assert llm.resolve().provider == "anthropic" and llm.resolve().model == "claude-opus-5-5"
    out = llm.complete_json("sistema", "qual jogo?", SCHEMA, purpose="teste", effort="low")
    assert out == {"game": "Valorant"}
    req = fake_api.requests[-1]
    body = req["body"]
    assert req["path"].startswith("/v1/messages")
    assert body["model"] == "claude-opus-5-5" and body["system"] == "sistema"
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert body["fallbacks"] == "default"
    headers = {k.lower(): v for k, v in req["headers"].items()}
    assert "server-side-fallback-2026-07-01" in headers.get("anthropic-beta", "")
    assert "sk-ant-teste" in (headers.get("authorization", "") + headers.get("x-api-key", ""))
    assert "temperature" not in body and "budget_tokens" not in json.dumps(body)
    with session_scope() as db:
        ev = db.scalars(select(UsageEvent).where(UsageEvent.kind == "llm_tokens")).one()
        assert ev.provider == "anthropic" and ev.amount == 1500
        assert abs(ev.cost_usd - (1200 * 4.0 + 300 * 20.0) / 1e6) < 1e-9
        assert ev.detail["purpose"] == "teste"


def test_monthly_budget_blocks_paid_calls(fake_api, monkeypatch):
    monkeypatch.setenv("CLIPADOR_MONTHLY_BUDGET_USD", "0.01")
    from clipador import config

    config.get_settings.cache_clear()
    llm.complete_json("s", "u", SCHEMA)  # custa ~US$ 0,0108 e estoura o teto
    calls = len(fake_api.requests)
    with pytest.raises(llm.BudgetExceeded, match="Limite mensal"):
        llm.complete_json("s", "u", SCHEMA)
    assert len(fake_api.requests) == calls  # nenhuma chamada paga depois do limite


def test_refusal_truncation_and_auth_errors_are_explicit(fake_api):
    fake_api.reply = {**fake_api.reply, "stop_reason": "refusal", "content": []}
    with pytest.raises(llm.LLMError, match="recusou"):
        llm.complete_json("s", "u", SCHEMA)
    fake_api.reply = {**fake_api.reply, "stop_reason": "max_tokens",
                      "content": [{"type": "text", "text": '{"game": "Val'}]}
    with pytest.raises(llm.LLMError, match="cortada"):
        llm.complete_json("s", "u", SCHEMA)
    fake_api.status = 401
    fake_api.reply = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    with pytest.raises(llm.LLMError, match="inválida"):
        llm.complete_json("s", "u", SCHEMA)


@pytest.fixture
def fake_ollama(monkeypatch):
    """Ollama local simulado: comeca fechado; `state["up"]` liga o servico e `state["show"]` o /api/show."""
    import httpx

    state = {"up": False, "show": True, "tags": 0, "models": [{"name": "qwen3:8b", "size": 5_000}]}

    def get(url, **kwargs):
        state["tags"] += 1
        if state.get("hang"):  # conexao que demora a ser recusada (Ollama fechado, no Windows)
            state["hang"].wait(10)
        if not state["up"]:
            raise httpx.ConnectError("conexão recusada")
        return httpx.Response(200, json={"models": state["models"]}, request=httpx.Request("GET", url))

    def post(url, **kwargs):
        if not state["show"]:
            return httpx.Response(500, request=httpx.Request("POST", url))
        caps = ["completion", "vision"] if "llava" in kwargs["json"]["model"] else ["completion"]
        return httpx.Response(200, json={"capabilities": caps}, request=httpx.Request("POST", url))

    monkeypatch.setattr(llm.httpx, "get", get)
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setenv("CLIPADOR_LLM_PROVIDER", "auto")
    from clipador import config

    config.get_settings.cache_clear()
    state["url"] = config.get_settings().ollama_url.rstrip("/")
    for store in (llm._ollama_probe, llm._ollama_fresh):
        store.clear()
    llm._ollama_models.cache_clear()
    yield state
    if state.get("hang"):
        state["hang"].set()
    _wait_ollama_refresh()
    for store in (llm._ollama_probe, llm._ollama_fresh):
        store.clear()
    llm._ollama_models.cache_clear()


def _wait_ollama_refresh() -> None:
    for thread in threading.enumerate():
        if thread.name == "clipador-ollama":
            thread.join(10)


def _time_passes(url: str, seconds: float) -> None:
    at, complete = llm._ollama_probe[url]
    llm._ollama_probe[url] = (at - seconds, complete)


def test_ollama_started_after_clipador_is_found_without_restart(fake_ollama):
    url = fake_ollama["url"]
    assert llm.resolve().provider == "none"  # o Clipador abriu antes do Ollama (ex.: iniciar com o Windows)
    assert llm.resolve(True).provider == "none" and fake_ollama["tags"] == 1  # nada de consulta a cada leitura
    fake_ollama["up"] = True
    _time_passes(url, llm.OLLAMA_RETRY_SECONDS - 5)
    assert llm.resolve().provider == "none" and fake_ollama["tags"] == 1  # ainda dentro do intervalo
    _time_passes(url, 10)
    llm.resolve()  # a lista vencida dispara a reconsulta em segundo plano, sem travar quem chamou
    _wait_ollama_refresh()
    found = llm.resolve()
    assert (found.provider, found.model) == ("ollama", "qwen3:8b") and fake_ollama["tags"] == 2
    assert llm._ollama_probe[url][1] is True
    # modelo baixado depois: aparece quando a lista completa vence
    fake_ollama["models"].append({"name": "llava:13b", "size": 8_000})
    assert not llm.available(vision=True)
    _time_passes(url, llm.OLLAMA_TTL_SECONDS + 1)
    llm.available(vision=True)
    _wait_ollama_refresh()
    assert llm.resolve(True).model == "llava:13b" and llm.resolve().model == "qwen3:8b"


def test_closed_ollama_does_not_hold_up_the_caller(fake_ollama):
    """Com o Ollama fechado a conexao demora a ser recusada (~2 s no Windows): a reconsulta fica em segundo
    plano e quem chamou segue com a lista anterior, em vez de travar cada leitura de /api/settings."""
    import time

    url = fake_ollama["url"]
    assert llm.resolve().provider == "none"
    fake_ollama["hang"] = threading.Event()  # a proxima consulta fica presa ate o evento
    _time_passes(url, llm.OLLAMA_RETRY_SECONDS + 1)
    started = time.monotonic()
    assert llm.resolve().provider == "none" and llm.resolve(True).provider == "none"
    assert time.monotonic() - started < 2
    assert fake_ollama["tags"] == 2  # uma unica reconsulta em andamento, por mais leituras que cheguem
    fake_ollama["up"] = True  # o Ollama acabou de abrir: a consulta em andamento ja o encontra
    fake_ollama["hang"].set()
    _wait_ollama_refresh()
    assert llm.resolve().provider == "ollama" and fake_ollama["tags"] == 2


def test_ollama_models_described_incompletely_are_probed_again(fake_ollama):
    url = fake_ollama["url"]
    fake_ollama.update(up=True, show=False, models=[{"name": "llava:13b", "size": 8_000}])
    assert not llm.available(vision=True)  # /api/show falhou: nao da para saber que o modelo enxerga imagens
    assert llm._ollama_probe[url][1] is False  # lista incompleta: vale so pelo intervalo curto
    fake_ollama["show"] = True
    _time_passes(url, llm.OLLAMA_RETRY_SECONDS + 1)
    llm.available(vision=True)
    _wait_ollama_refresh()
    assert llm.resolve(True).model == "llava:13b"


def test_without_provider_callers_fall_back(monkeypatch):
    assert llm.resolve().provider == "none" and not llm.available()
    with pytest.raises(llm.LLMError):
        llm.complete_json("s", "u", SCHEMA)
    from clipador.ai.metadata import generate_metadata

    meta = generate_metadata(title="Clutch 1v3", hook_text="", reason="", transcript="Olha isso, que jogada!",
                             game="Valorant", kind_label="Jogada impressionante", language="pt")
    assert meta["youtube"]["title"].startswith("Clutch 1v3") and "heurística" in meta["source"]
    assert "Valorant" in meta["youtube"]["hashtags"] and len(meta["youtube"]["title"]) <= 100
