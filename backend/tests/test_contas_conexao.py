"""Assistente de conexão de contas: passo a passo por plataforma e resultado da autorização no painel."""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse


def _state_of(url: str) -> str:
    return parse_qs(urlparse(url).query)["state"][0]


def test_accounts_traz_passo_a_passo_e_campos_do_app_sem_segredos(logged):
    body = logged.get("/api/accounts").json()
    assert isinstance(body["app_writable"], bool)
    by_key = {p["key"]: p for p in body["platforms"]}
    assert set(by_key) == {"youtube", "instagram", "tiktok"}
    for p in by_key.values():
        assert p["steps"] and p["limits"] and p["console_url"].startswith("https://")
        assert p["notes"] == [*p["steps"], *p["limits"]]  # formato antigo continua
        assert p["env"] == [f["key"] for f in p["app_fields"]]
        for field in p["app_fields"]:
            if field["secret"]:
                assert field["value"] is None  # segredo nunca volta
    assert [f["key"] for f in by_key["youtube"]["app_fields"]] == ["CLIPADOR_GOOGLE_CLIENT_ID",
                                                                  "CLIPADOR_GOOGLE_CLIENT_SECRET"]


def test_autorizacao_recusada_aparece_na_tentativa(logged):
    started = logged.post("/api/oauth/youtube/start").json()
    attempt = started["attempt"]
    assert logged.get(f"/api/oauth/attempts/{attempt}").json()["status"] == "pending"

    logged.get("/api/oauth/youtube/callback", params={"error": "access_denied", "state": _state_of(started["url"])},
               follow_redirects=False)
    result = logged.get(f"/api/oauth/attempts/{attempt}").json()
    assert result["status"] == "error" and result["platform"] == "youtube"
    assert "cancelou ou recusou" in result["message"]


def test_endereco_de_retorno_errado_vira_mensagem_clara(logged):
    started = logged.post("/api/oauth/youtube/start").json()
    logged.get("/api/oauth/youtube/callback",
               params={"error": "redirect_uri_mismatch", "error_description": "Bad Request",
                       "state": _state_of(started["url"])}, follow_redirects=False)
    message = logged.get(f"/api/oauth/attempts/{started['attempt']}").json()["message"]
    assert "endereço de retorno" in message and "Bad Request" in message


def test_autorizacao_concluida_marca_ok_com_o_nome_da_conta(logged, monkeypatch):
    from clipador.publish import youtube

    monkeypatch.setattr(youtube, "exchange_code", lambda code, http: {"access_token": "a", "scope": "s"})
    monkeypatch.setattr(youtube, "fetch_channel",
                        lambda token, http: {"id": "UC123", "handle": "@canal", "title": "Canal de Cortes"})
    started = logged.post("/api/oauth/youtube/start").json()
    logged.get("/api/oauth/youtube/callback", params={"code": "c", "state": _state_of(started["url"])},
               follow_redirects=False)
    result = logged.get(f"/api/oauth/attempts/{started['attempt']}").json()
    assert result == {"platform": "youtube", "status": "ok", "message": "Conta conectada: Canal de Cortes",
                      "names": "Canal de Cortes"}
    accounts = logged.get("/api/accounts").json()["accounts"]
    assert [a["label"] for a in accounts] == ["Canal de Cortes"]


def test_tentativa_desconhecida_e_404_e_pede_login(client, logged):
    assert logged.get("/api/oauth/attempts/nao-existe").status_code == 404
    client.post("/api/auth/logout")
    started_without_login = client.get("/api/oauth/attempts/qualquer")
    assert started_without_login.status_code == 401


def test_segunda_conexao_limpa_tentativas_antigas_sem_quebrar(logged):
    from datetime import timedelta

    from clipador.db import session_scope, utcnow
    from clipador.models import Setting

    first = logged.post("/api/oauth/youtube/start").json()["attempt"]
    with session_scope() as db:  # a primeira ficou velha
        row = db.get(Setting, f"oauth_attempt:{first}")
        row.value = {**row.value, "at": (utcnow() - timedelta(hours=2)).isoformat()}
    second = logged.post("/api/oauth/youtube/start")
    assert second.status_code == 200
    assert logged.get(f"/api/oauth/attempts/{first}").status_code == 404
    assert logged.get(f"/api/oauth/attempts/{second.json()['attempt']}").json()["status"] == "pending"


def test_no_programa_o_erro_do_navegador_chega_ao_painel(client, monkeypatch):
    from clipador import settings_store

    monkeypatch.setenv("CLIPADOR_DESKTOP", "1")
    monkeypatch.setenv("CLIPADOR_DESKTOP_TOKEN", "segredo-desta-abertura")
    settings_store.reload_settings()
    inside = {"X-Clipador-Desktop": "segredo-desta-abertura"}
    assert client.post("/api/auth/setup", headers=inside,
                       json={"username": "admin", "password": "senha-forte-123"}).status_code == 200
    started = client.post("/api/oauth/youtube/start", headers=inside).json()
    # o retorno chega pelo navegador padrao, sem o segredo da janela
    page = client.get("/api/oauth/youtube/callback", follow_redirects=False,
                      params={"error": "redirect_uri_mismatch", "state": _state_of(started["url"])})
    assert page.status_code == 400 and "text/html" in page.headers["content-type"]
    result = client.get(f"/api/oauth/attempts/{started['attempt']}", headers=inside).json()
    assert result["status"] == "error" and "endereço de retorno" in result["message"]
