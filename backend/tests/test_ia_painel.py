"""IA pelo painel: testar a chave, gasto do mes e "Refazer com IA" (video e corte).

O Claude e um servidor local falso (o SDK oficial aponta para ele): nenhuma chamada sai para a rede.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from sqlalchemy import select

from clipador.db import session_scope
from clipador.models import Clip, Job, Publication, UsageEvent, Video

KEY = "sk-ant-teste-NAO-PODE-VAZAR-123"


def _message(payload: dict, usage=(1000, 200)) -> dict:
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": usage[0], "output_tokens": usage[1]}}


class FakeClaude(BaseHTTPRequestHandler):
    requests: list[dict] = []
    status = 200
    error: dict | None = None

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        FakeClaude.requests.append({"body": body, "headers": dict(self.headers)})
        schema = (((body.get("output_config") or {}).get("format") or {}).get("schema") or {})
        required = schema.get("required") or []
        if FakeClaude.error is not None:
            data = FakeClaude.error
        elif "items" in required:  # titulo e gancho (ai/selection.py)
            data = _message({"items": [{"index": 0, "title": "Felps acha o diamante no último segundo",
                                        "hook_text": "1 diamante, 0 de vida", "kind": "jogada"}]})
        elif "youtube" in required:  # textos por plataforma (ai/metadata.py)
            data = _message({"youtube": {"title": "FELPS ACHA O DIAMANTE NO ÚLTIMO SEGUNDO",
                                         "description": "O Felps quase morre e acha o diamante.",
                                         "hashtags": ["felps", "minecraft"]},
                             "instagram": {"caption": "Achou no último segundo", "hashtags": ["felps"]},
                             "tiktok": {"caption": "No último segundo", "hashtags": ["felps"]},
                             "cover_text": "ÚLTIMO SEGUNDO"}, usage=(2000, 600))
        else:  # teste da chave
            data = _message({"ok": True}, usage=(40, 10))
        raw = json.dumps(data).encode()
        self.send_response(FakeClaude.status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture
def claude(monkeypatch):
    server = HTTPServer(("127.0.0.1", 0), FakeClaude)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeClaude.requests, FakeClaude.status, FakeClaude.error = [], 200, None
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("CLIPADOR_ANTHROPIC_API_KEY", KEY)
    monkeypatch.setenv("CLIPADOR_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_MAX_RETRIES", "0")
    from clipador import config

    config.get_settings.cache_clear()
    yield FakeClaude
    server.shutdown()


def _no_retries(monkeypatch):
    """O SDK repete 429/5xx sozinho; nos testes de erro a resposta tem de chegar na primeira tentativa."""
    import anthropic

    orig = anthropic.Anthropic.__init__

    def init(self, *a, **kw):
        kw.setdefault("max_retries", 0)
        orig(self, *a, **kw)

    monkeypatch.setattr(anthropic.Anthropic, "__init__", init)


# ============================================================================ gasto e chave
def test_status_needs_login_and_reports_month_spend(client, logged, monkeypatch):
    monkeypatch.setenv("CLIPADOR_MONTHLY_BUDGET_USD", "3")
    from clipador import config

    config.get_settings.cache_clear()
    with session_scope() as db:
        db.add(UsageEvent(kind="llm_tokens", provider="anthropic", amount=10, unit="tokens", cost_usd=0.75,
                          detail={"purpose": "metadados", "input": 2000, "output": 600}))
    s = logged.get("/api/ai/status").json()
    assert s["spent_usd"] == 0.75 and s["budget_usd"] == 3 and s["remaining_usd"] == 2.25
    assert s["budget_reached"] is False and s["key_configured"] is False
    logged.post("/api/auth/logout")
    assert client.get("/api/ai/status").status_code == 401


def test_key_test_without_key_explains_what_to_do(logged):
    r = logged.post("/api/ai/test-key").json()
    assert r["ok"] is False and r["status"] == "no_key" and "Cole a chave" in r["message"]


def test_key_test_ok_records_cost_and_never_returns_the_key(logged, claude, monkeypatch):
    monkeypatch.setenv("CLIPADOR_LLM_PROVIDER", "ollama")  # testa a chave mesmo com outro provedor escolhido
    from clipador import config

    config.get_settings.cache_clear()
    r = logged.post("/api/ai/test-key")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["status"] == "ok" and "Funcionou" in body["message"]
    assert KEY not in r.text
    req = claude.requests[-1]["body"]
    assert req["model"] == "claude-opus-5-5" and req["max_tokens"] <= 512
    assert req["output_config"]["effort"] == "low" and req["thinking"] == {"type": "adaptive"}
    assert body["cost_usd"] == pytest.approx((40 * 4.0 + 10 * 20.0) / 1e6)
    with session_scope() as db:
        ev = db.scalars(select(UsageEvent)).one()
        assert ev.detail["purpose"] == "teste_chave"


@pytest.mark.parametrize("status,error,expected,words", [
    (401, {"type": "authentication_error", "message": "invalid x-api-key"}, "invalid_key", "Chave inválida"),
    (400, {"type": "invalid_request_error",
           "message": "Your credit balance is too low to access the Anthropic API."}, "no_credit", "Sem crédito"),
    (403, {"type": "permission_error", "message": "not allowed"}, "no_permission", "Sem permissão"),
    (404, {"type": "not_found_error", "message": "model: x"}, "model_not_found", "não foi encontrado"),
])
def test_key_test_explains_each_failure_in_portuguese(logged, claude, monkeypatch, status, error, expected, words):
    _no_retries(monkeypatch)
    claude.status, claude.error = status, {"type": "error", "error": error}
    r = logged.post("/api/ai/test-key")
    body = r.json()
    assert body["ok"] is False and body["status"] == expected and words in body["message"]
    assert KEY not in r.text


def test_key_test_respects_monthly_budget(logged, claude, monkeypatch):
    monkeypatch.setenv("CLIPADOR_MONTHLY_BUDGET_USD", "0.5")
    from clipador import config

    config.get_settings.cache_clear()
    with session_scope() as db:
        db.add(UsageEvent(kind="llm_tokens", provider="anthropic", amount=1, unit="tokens", cost_usd=0.6))
    body = logged.post("/api/ai/test-key").json()
    assert body["status"] == "budget" and not claude.requests


# ============================================================================ refazer com IA
def _setup(logged, *, words=True) -> dict:
    """Projeto, video com transcricao e sinais (arquivos de verdade no disco) e cortes em varios estados."""
    from clipador.ai.transcribe import Transcript
    from clipador.config import get_settings

    pid = logged.post("/api/projects", json={"name": "Cortes do Felps"}).json()["id"]
    s = get_settings()
    with session_scope() as db:
        v = Video(project_id=pid, title="Live do Felps", duration=1500.0, status="ready", stage="done",
                  language="pt", language_confidence=0.99)
        db.add(v)
        db.flush()
        vdir = s.videos_dir / str(v.id)
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "source.mp4").write_bytes(b"x")
        v.path = str(vdir / "source.mp4")
        text = "olha o diamante aqui embaixo eu vou morrer não acredito achei".split()
        segs = []
        for i in range(60):  # uma fala a cada 25 s
            t0 = i * 25.0
            ws = [{"t0": t0 + k * 0.4, "t1": t0 + k * 0.4 + 0.35, "text": w, "p": 0.9} for k, w in enumerate(text)]
            segs.append({"id": i, "start": t0, "end": t0 + 5, "text": " ".join(text), "words": ws if words else []})
        Transcript(language="pt", language_probability=0.99, duration=1500, segments=segs).save(vdir / "transcript.json")
        (vdir / "signals.npz").write_bytes(b"x")  # so a existencia importa para estas rotas
        plan = {"hook": {"text": "Gancho antigo", "start": 0.0}, "words": [
            {"t0": k * 0.4, "t1": k * 0.4 + 0.35, "text": w} for k, w in enumerate(text)]}
        clips = {}
        for name, kw in {
            "candidato": dict(status="candidate"),
            "renderizado": dict(status="rendered", render_hash="h", output_path="x.mp4"),
            "aprovado": dict(status="rendered", approval="approved"),
            "rejeitado": dict(status="rendered", approval="rejected"),
            "manual": dict(status="rendered", signals={"fonte": "manual"}),
            "publicado": dict(status="rendered"),
        }.items():
            c = Clip(video_id=v.id, project_id=pid, start=100.0, end=130.0, title=f"Corte {name}", kind="jogada",
                     plan=dict(plan), meta={"youtube": {"title": "velho"}}, **kw)
            db.add(c)
            db.flush()
            clips[name] = c.id
        db.add(Publication(clip_id=clips["publicado"], platform="youtube", status="published",
                           dedupe_key="pub-1"))
        return {"project": pid, "video": v.id, "clips": clips}


def test_video_redo_needs_ai(logged):
    ids = _setup(logged)
    r = logged.post(f"/api/videos/{ids['video']}/ai-redo", json={})
    assert r.status_code == 409 and "Nenhuma IA" in r.json()["detail"]


def test_video_redo_estimates_then_replaces_only_pending_automatic_clips(logged, claude):
    ids = _setup(logged)
    preview = logged.get(f"/api/videos/{ids['video']}/ai-redo").json()
    est = preview["estimate"]
    assert est["paid"] and est["usd"] > 0 and est["usd_high"] > est["usd"]
    assert est["items"][0]["calls"] == 3  # 25 min em janelas de 10 min com sobreposicao
    assert {c["id"] for c in preview["replace"]} == {ids["clips"]["candidato"], ids["clips"]["renderizado"]}
    assert preview["kept"] == {"approved": 1, "published": 1, "manual": 1, "other": 1}
    assert not claude.requests  # estimar nao chama a IA

    r = logged.post(f"/api/videos/{ids['video']}/ai-redo", json={"replace_pending": True})
    assert r.status_code == 200, r.text
    assert r.json()["replaced"] == 2 and r.json()["video"]["status"] == "processing"
    with session_scope() as db:
        left = {c.title for c in db.scalars(select(Clip).where(Clip.video_id == ids["video"])).all()}
        assert left == {"Corte aprovado", "Corte rejeitado", "Corte manual", "Corte publicado"}
        job = db.scalars(select(Job).where(Job.type == "video.select")).one()
        assert job.payload["video_id"] == ids["video"]
    # ja na fila: um segundo pedido e recusado
    assert logged.post(f"/api/videos/{ids['video']}/ai-redo", json={}).status_code == 409


def test_video_redo_blocked_when_budget_is_reached(logged, claude, monkeypatch):
    monkeypatch.setenv("CLIPADOR_MONTHLY_BUDGET_USD", "1")
    from clipador import config

    config.get_settings.cache_clear()
    ids = _setup(logged)
    with session_scope() as db:
        db.add(UsageEvent(kind="llm_tokens", provider="anthropic", amount=1, unit="tokens", cost_usd=1.2))
    r = logged.post(f"/api/videos/{ids['video']}/ai-redo", json={})
    assert r.status_code == 409 and "Limite mensal" in r.json()["detail"]
    with session_scope() as db:
        assert len(db.scalars(select(Clip).where(Clip.video_id == ids["video"])).all()) == 6  # nada apagado


def test_clip_texts_redo_updates_title_hook_and_platform_texts(logged, claude):
    ids = _setup(logged)
    cid = ids["clips"]["renderizado"]
    preview = logged.get(f"/api/clips/{cid}/ai-texts").json()
    assert preview["blocked"] == "" and preview["estimate"]["calls"] == 2 and preview["estimate"]["usd"] > 0
    r = logged.post(f"/api/clips/{cid}/ai-texts")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["clip"]["title"] == "Felps acha o diamante no último segundo"
    assert body["clip"]["plan"]["hook"]["text"] == "1 diamante, 0 de vida"
    assert body["needs_render"] is True and body["clip"]["dirty"] is True
    assert body["clip"]["meta"]["source"].startswith("IA")
    assert "gancho" in body["changed"] and "hashtags" in body["changed"]
    assert body["cost_usd"] > 0 and KEY not in r.text
    with session_scope() as db:
        purposes = {e.detail.get("purpose") for e in db.scalars(select(UsageEvent)).all()}
        assert purposes == {"titulos_cortes", "metadados"}


@pytest.mark.parametrize("name", ["aprovado", "publicado"])
def test_clip_texts_redo_never_touches_approved_or_published(logged, claude, name):
    ids = _setup(logged)
    cid = ids["clips"][name]
    assert logged.get(f"/api/clips/{cid}/ai-texts").json()["blocked"]
    r = logged.post(f"/api/clips/{cid}/ai-texts")
    assert r.status_code == 409
    assert not claude.requests
    with session_scope() as db:
        assert db.get(Clip, cid).title == f"Corte {name}"


def test_clip_texts_redo_reports_failure_without_changing_anything(logged, claude, monkeypatch):
    _no_retries(monkeypatch)
    ids = _setup(logged)
    cid = ids["clips"]["renderizado"]
    claude.status = 401
    claude.error = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    r = logged.post(f"/api/clips/{cid}/ai-texts")
    assert r.status_code == 502 and "nada foi alterado" in r.json()["detail"]
    with session_scope() as db:
        c = db.get(Clip, cid)
        assert c.title == "Corte renderizado" and c.meta == {"youtube": {"title": "velho"}}
        assert c.plan["hook"]["text"] == "Gancho antigo"
