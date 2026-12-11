"""Suporte ao app desktop: camadas de .env, formulario de chaves, GPU, pagina do OAuth, cabecalhos e
importacao por caminho local.

Contrato: docs/desktop-contrato.md, secoes 3, 4 e 7.
"""

from __future__ import annotations

import os
import re
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from clipador import config, gpu, settings_store
from clipador.db import session_scope
from clipador.models import Account

INTEGRATIONS = "/api/settings/integrations"
CALLBACK = "/api/oauth/youtube/callback"
REPO = Path(__file__).resolve().parents[2]
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob: https://i.ytimg.com https://*.ggpht.com; media-src 'self' blob:; "
       "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
GROUPS = {
    "youtube_research": ["CLIPADOR_YOUTUBE_API_KEY"],
    "twitch_clips": ["CLIPADOR_TWITCH_CLIENT_ID", "CLIPADOR_TWITCH_CLIENT_SECRET"],
    "youtube_oauth": ["CLIPADOR_GOOGLE_CLIENT_ID", "CLIPADOR_GOOGLE_CLIENT_SECRET"],
    "instagram_oauth": ["CLIPADOR_INSTAGRAM_APP_ID", "CLIPADOR_INSTAGRAM_APP_SECRET"],
    "tiktok_oauth": ["CLIPADOR_TIKTOK_CLIENT_KEY", "CLIPADOR_TIKTOK_CLIENT_SECRET"],
    "ai": ["CLIPADOR_LLM_PROVIDER", "CLIPADOR_ANTHROPIC_API_KEY", "CLIPADOR_ANTHROPIC_MODEL", "CLIPADOR_OLLAMA_URL",
           "CLIPADOR_OLLAMA_MODEL", "CLIPADOR_OLLAMA_VISION_MODEL"],
    "processing": ["CLIPADOR_WHISPER_MODEL", "CLIPADOR_WHISPER_DEVICE", "CLIPADOR_VIDEO_ENCODER",
                   "CLIPADOR_RENDER_FPS"],
    "watermark": ["CLIPADOR_WATERMARK_TEXT", "CLIPADOR_WATERMARK_MODE", "CLIPADOR_WATERMARK_POSITION"],
    "limits": ["CLIPADOR_MONTHLY_BUDGET_USD", "CLIPADOR_STORAGE_LIMIT_GB", "CLIPADOR_MAX_UPLOAD_GB",
               "CLIPADOR_MAX_VIDEO_HOURS"],
}
SECRETS = {"CLIPADOR_YOUTUBE_API_KEY", "CLIPADOR_GOOGLE_CLIENT_SECRET", "CLIPADOR_INSTAGRAM_APP_SECRET",
           "CLIPADOR_TIKTOK_CLIENT_KEY", "CLIPADOR_TIKTOK_CLIENT_SECRET", "CLIPADOR_ANTHROPIC_API_KEY",
           "CLIPADOR_TWITCH_CLIENT_SECRET"}


def _env_file() -> Path:
    return Path(os.environ["CLIPADOR_ENV_FILE"])


def _unset(monkeypatch, *keys: str) -> None:
    """Tira variaveis do ambiente real (postas pelo conftest) para o valor do arquivo passar a valer."""
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    settings_store.reload_settings()


def _setenv(monkeypatch, **values: str) -> None:
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    settings_store.reload_settings()


def _fields(payload: dict) -> dict[str, dict]:
    return {f["key"]: f for g in payload["groups"] for f in g["fields"]}


def _put(client, values: dict, **kwargs):
    return client.put(INTEGRATIONS, json={"values": values}, **kwargs)


def _fake_dll(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"")
    return folder


# ============================================================================ 4.1 camadas de .env
def test_env_files_are_layered_and_the_real_environment_wins(tmp_path, monkeypatch):
    target = _env_file()
    root = tmp_path / "raiz"
    root.mkdir()
    (root / ".env").write_text("CLIPADOR_WHISPER_MODEL=da-raiz\nCLIPADOR_ANTHROPIC_MODEL=da-raiz\n"
                               "CLIPADOR_OLLAMA_MODEL=da-raiz\n", encoding="utf-8")
    target.write_text("CLIPADOR_ANTHROPIC_MODEL=do-arquivo\nCLIPADOR_OLLAMA_MODEL=do-arquivo\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT_DIR", root)
    monkeypatch.setattr(config, "BUILTIN_APPS_FILE", tmp_path / "sem-apps-integrados.env")
    monkeypatch.delenv("CLIPADOR_IGNORE_ROOT_ENV")
    monkeypatch.setenv("CLIPADOR_OLLAMA_MODEL", "do-ambiente")
    settings_store.reload_settings()

    assert config.env_files() == (str(root / ".env"), str(target))
    s = config.get_settings()
    assert (s.whisper_model, s.anthropic_model, s.ollama_model) == ("da-raiz", "do-arquivo", "do-ambiente")
    assert s.env_file == str(target)  # o formulario grava no arquivo de maior prioridade

    # sem CLIPADOR_ENV_FILE (modo web) so vale o .env da raiz, que tambem e o destino do formulario
    monkeypatch.delenv("CLIPADOR_ENV_FILE")
    settings_store.reload_settings()
    s = config.get_settings()
    assert config.env_files() == (str(root / ".env"),)
    assert s.anthropic_model == "da-raiz" and s.env_file == str(root / ".env")


def test_apps_embutidos_valem_por_baixo_das_chaves_do_usuario(tmp_path, monkeypatch):
    target = _env_file()
    builtin = tmp_path / "apps_integrados.env"
    builtin.write_text("CLIPADOR_GOOGLE_CLIENT_ID=embutido.apps.googleusercontent.com\n"
                       "CLIPADOR_GOOGLE_CLIENT_SECRET=embutido\n", encoding="utf-8")
    target.write_text("CLIPADOR_GOOGLE_CLIENT_SECRET=do-usuario\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path / "raiz")
    monkeypatch.setattr(config, "BUILTIN_APPS_FILE", builtin)
    monkeypatch.delenv("CLIPADOR_IGNORE_ROOT_ENV")
    for key in ("CLIPADOR_GOOGLE_CLIENT_ID", "CLIPADOR_GOOGLE_CLIENT_SECRET"):
        monkeypatch.delenv(key, raising=False)
    settings_store.reload_settings()

    assert config.env_files()[0] == str(builtin)
    s = config.get_settings()
    assert (s.google_client_id, s.google_client_secret) == ("embutido.apps.googleusercontent.com", "do-usuario")
    assert s.env_file == str(target)  # o formulario nunca grava no arquivo embutido


def test_escape_hatch_keeps_a_developer_env_out_of_the_test_suite(tmp_path, monkeypatch):
    assert os.environ["CLIPADOR_IGNORE_ROOT_ENV"] == "1"  # posto pelo conftest
    assert os.environ["CLIPADOR_ENV_FILE"] == str(tmp_path / "config.env")
    assert config.env_files() == (str(tmp_path / "config.env"),)
    root = tmp_path / "raiz"
    root.mkdir()
    (root / ".env").write_text("CLIPADOR_WHISPER_MODEL=vazou\nCLIPADOR_DESKTOP=1\n", encoding="utf-8")
    monkeypatch.setattr(config, "ROOT_DIR", root)
    settings_store.reload_settings()
    s = config.get_settings()
    assert s.whisper_model == "large-v3-turbo" and s.desktop is False


def test_desktop_fields_and_env_file_saved_by_notepad(tmp_path, monkeypatch):
    s = config.get_settings()
    assert s.desktop is False and s.debug is False and s.gpu_dir is None
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1", CLIPADOR_GPU_DIR=str(tmp_path / "gpu"))
    s = config.get_settings()
    assert s.desktop is True and s.gpu_dir == tmp_path / "gpu"
    _setenv(monkeypatch, CLIPADOR_DESKTOP="", CLIPADOR_GPU_DIR="")  # definidas mas vazias: desligadas
    s = config.get_settings()
    assert s.desktop is False and s.gpu_dir is None
    # arquivo com BOM (Bloco de Notas) e lido normalmente
    _env_file().write_bytes(b"\xef\xbb\xbfCLIPADOR_WHISPER_MODEL=medium\r\nCLIPADOR_DEBUG=1\r\n")
    settings_store.reload_settings()
    s = config.get_settings()
    assert s.whisper_model == "medium" and s.debug is True


# ============================================================================ 4.2 formulario de chaves
def test_integrations_require_login(client):
    assert client.get(INTEGRATIONS).status_code == 401
    assert _put(client, {"CLIPADOR_WHISPER_MODEL": "medium"}).status_code == 401
    assert not _env_file().exists()


def test_form_lists_groups_and_fields_without_any_secret(logged):
    r = logged.get(INTEGRATIONS)
    assert r.status_code == 200
    body = r.json()
    assert body["env_file"] == str(_env_file()) and body["writable"] is True
    assert {g["key"]: [f["key"] for f in g["fields"]] for g in body["groups"]} == GROUPS
    for group in body["groups"]:
        assert group["label"] and group["help"].endswith(".") and isinstance(group["doc_anchor"], str)
    fields = _fields(body)
    assert {k for k, f in fields.items() if f["secret"]} == SECRETS
    for f in fields.values():
        assert {"key", "label", "help", "secret", "configured", "value", "placeholder", "type", "in_file",
                "overridden_by_env"} <= set(f)
        assert f["label"] and f["type"] in ("text", "number", "select")
        assert f["value"] is None if f["secret"] else isinstance(f["value"], str)
        assert ("options" in f) == (f["type"] == "select") and ("min" in f) == (f["type"] == "number")
        assert f["in_file"] is False
    options = {k: [o["value"] for o in f["options"]] for k, f in fields.items() if f["type"] == "select"}
    assert options == {"CLIPADOR_LLM_PROVIDER": ["auto", "anthropic", "ollama", "none"],
                       "CLIPADOR_WHISPER_DEVICE": ["auto", "cuda", "cpu"],
                       "CLIPADOR_VIDEO_ENCODER": ["auto", "h264_nvenc", "libx264"],
                       "CLIPADOR_RENDER_FPS": ["30", "60"],
                       "CLIPADOR_WATERMARK_MODE": ["off", "static", "moving"],
                       "CLIPADOR_WATERMARK_POSITION": ["center", "lower", "top_right", "bottom_left"]}
    assert all(o["label"] for f in fields.values() for o in f.get("options", []))
    assert {k for k, f in fields.items() if f["type"] == "number"} == set(GROUPS["limits"])
    # IDs nao sao segredo e voltam; chaves secretas so dizem se existem
    assert fields["CLIPADOR_GOOGLE_CLIENT_ID"]["value"] == "cid"
    assert fields["CLIPADOR_INSTAGRAM_APP_ID"]["value"] == "igid"
    assert fields["CLIPADOR_GOOGLE_CLIENT_SECRET"]["configured"] is True
    assert fields["CLIPADOR_YOUTUBE_API_KEY"]["configured"] is False
    # valores em uso (padroes incluidos) aparecem como texto
    assert fields["CLIPADOR_WHISPER_MODEL"]["value"] == "large-v3-turbo"
    assert fields["CLIPADOR_MONTHLY_BUDGET_USD"]["value"] == "20" and fields["CLIPADOR_RENDER_FPS"]["value"] == "30"
    assert fields["CLIPADOR_MAX_VIDEO_HOURS"]["min"] == 1 and fields["CLIPADOR_MAX_VIDEO_HOURS"]["max"] == 48
    for secret in ("csecret", "igsecret", "tkkey", "tksecret", "chave-de-teste"):
        assert secret not in r.text


def test_doc_anchors_name_sections_of_the_integration_guide(logged):
    guide = REPO / "docs" / "integracoes.md"
    if not guide.is_file():
        pytest.skip("docs/integracoes.md não está nesta cópia do projeto")
    headings = re.findall(r"(?m)^## (.+)$", guide.read_text(encoding="utf-8"))
    anchors = {re.sub(r"[^\w\- ]", "", h.strip().lower()).replace(" ", "-") for h in headings}
    used = {g["key"]: g["doc_anchor"] for g in logged.get(INTEGRATIONS).json()["groups"]}
    assert all(anchor in anchors for anchor in used.values() if anchor), used
    assert all(used[key] for key in ("youtube_research", "twitch_clips", "youtube_oauth", "instagram_oauth", "tiktok_oauth",
                                        "ai"))


def test_put_saves_keys_and_never_echoes_secrets(logged):
    r = _put(logged, {"CLIPADOR_YOUTUBE_API_KEY": "AIza-SEGREDO-1", "CLIPADOR_ANTHROPIC_API_KEY": "sk-ant-SEGREDO-2",
                      "CLIPADOR_TIKTOK_CLIENT_SECRET": "  SEGREDO-3  ", "CLIPADOR_WHISPER_MODEL": "medium"})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"env_file", "writable", "groups"}  # o mesmo formato do GET
    saved = _env_file().read_text(encoding="utf-8")
    for line in ("CLIPADOR_YOUTUBE_API_KEY=AIza-SEGREDO-1", "CLIPADOR_ANTHROPIC_API_KEY=sk-ant-SEGREDO-2",
                 "CLIPADOR_TIKTOK_CLIENT_SECRET=SEGREDO-3", "CLIPADOR_WHISPER_MODEL=medium"):
        assert line in saved.splitlines()
    fields = _fields(r.json())
    assert all(fields[k]["in_file"] for k in ("CLIPADOR_YOUTUBE_API_KEY", "CLIPADOR_WHISPER_MODEL"))
    assert fields["CLIPADOR_WHISPER_MODEL"]["value"] == "medium"
    everything = r.text + logged.get(INTEGRATIONS).text + logged.get("/api/settings").text
    assert "SEGREDO" not in everything
    assert not list(_env_file().parent.glob("config.env.*"))  # nenhum temporario esquecido


def test_put_refuses_keys_outside_the_allow_list(logged):
    _put(logged, {"CLIPADOR_WHISPER_MODEL": "medium"})
    before = _env_file().read_bytes()
    for key in ("CLIPADOR_SECRET_KEY", "CLIPADOR_DATA_DIR", "CLIPADOR_BASE_URL", "CLIPADOR_DESKTOP", "PATH",
                "clipador_whisper_model", ""):
        # a chave valida do mesmo pedido tambem nao e gravada: ou tudo ou nada
        r = _put(logged, {"CLIPADOR_WHISPER_MODEL": "small", key: "SEGREDO-x"})
        assert r.status_code == 400, key
        assert "não permitida" in r.json()["detail"] and "SEGREDO" not in r.text
    assert _env_file().read_bytes() == before
    assert config.get_settings().whisper_model == "medium"
    # escrita vinda de outra origem continua barrada (CSRF)
    assert _put(logged, {"CLIPADOR_WHISPER_MODEL": "small"},
                headers={"origin": "https://site-malicioso.example"}).status_code == 403
    assert _put(logged, {}).status_code == 200  # nada a fazer nao e erro
    assert _env_file().read_bytes() == before


@pytest.mark.parametrize(("key", "value", "expected"), [
    ("CLIPADOR_YOUTUBE_API_KEY", "abc\nCLIPADOR_SECRET_KEY=SEGREDO", "quebra de linha"),
    ("CLIPADOR_YOUTUBE_API_KEY", "abc\r", "quebra de linha"),
    ("CLIPADOR_ANTHROPIC_MODEL", "claude\tSEGREDO", "caracteres inválidos"),
    ("CLIPADOR_ANTHROPIC_MODEL", "x${HOME}", "não pode conter"),
    ("CLIPADOR_ANTHROPIC_API_KEY", "S" * 2001, "longo demais"),
    ("CLIPADOR_LLM_PROVIDER", "gpt", "opções"),
    ("CLIPADOR_WHISPER_DEVICE", "gpu", "opções"),
    ("CLIPADOR_VIDEO_ENCODER", "hevc_nvenc", "opções"),
    ("CLIPADOR_RENDER_FPS", "45", "opções"),
    ("CLIPADOR_MONTHLY_BUDGET_USD", "muito", "número entre 0 e 10000"),
    ("CLIPADOR_MONTHLY_BUDGET_USD", "-1", "número entre 0 e 10000"),
    ("CLIPADOR_STORAGE_LIMIT_GB", "0", "número entre 1 e 100000"),
    ("CLIPADOR_MAX_UPLOAD_GB", "1001", "número entre 1 e 1000"),
    ("CLIPADOR_MAX_VIDEO_HOURS", "nan", "número entre 1 e 48"),
    ("CLIPADOR_MAX_VIDEO_HOURS", "inf", "número entre 1 e 48"),
    ("CLIPADOR_MAX_VIDEO_HOURS", 49, "número entre 1 e 48"),
    ("CLIPADOR_OLLAMA_URL", "localhost:11434", "http://"),
])
def test_invalid_values_are_refused_with_a_clear_message(logged, key, value, expected):
    r = _put(logged, {key: value})
    assert r.status_code == 400, r.text
    assert expected in r.json()["detail"] and "SEGREDO" not in r.text and "SSSS" not in r.text
    assert not _env_file().exists()


def test_values_are_typed_by_the_server_not_by_the_client(logged, monkeypatch):
    assert _put(logged, {"CLIPADOR_MAX_VIDEO_HOURS": True}).status_code == 422
    assert _put(logged, {"CLIPADOR_MAX_VIDEO_HOURS": ["3"]}).status_code == 422
    assert logged.put(INTEGRATIONS, json={"CLIPADOR_MAX_VIDEO_HOURS": "3"}).status_code == 422
    r = _put(logged, {"CLIPADOR_MAX_VIDEO_HOURS": 3, "CLIPADOR_MONTHLY_BUDGET_USD": "12,5",
                      "CLIPADOR_STORAGE_LIMIT_GB": " 120.0 ", "CLIPADOR_OLLAMA_URL": "http://127.0.0.1:11434"})
    assert r.status_code == 200, r.text
    fields = _fields(r.json())
    assert fields["CLIPADOR_MAX_VIDEO_HOURS"]["value"] == "3"
    assert fields["CLIPADOR_MONTHLY_BUDGET_USD"]["value"] == "12.5"
    assert fields["CLIPADOR_STORAGE_LIMIT_GB"]["value"] == "120"
    s = config.get_settings()
    assert (s.max_video_hours, s.monthly_budget_usd, s.storage_limit_gb) == (3.0, 12.5, 120.0)
    assert "CLIPADOR_MONTHLY_BUDGET_USD=12.5" in _env_file().read_text(encoding="utf-8").splitlines()


def test_put_takes_effect_without_restart_and_null_removes(logged, monkeypatch):
    import httpx

    from clipador.ai import llm

    # o codificador comeca fixo no arquivo: sem isso, "auto" faria um teste real do NVENC com o FFmpeg
    _env_file().write_text("CLIPADOR_VIDEO_ENCODER=libx264\n", encoding="utf-8")
    _unset(monkeypatch, "CLIPADOR_YOUTUBE_API_KEY", "CLIPADOR_VIDEO_ENCODER")

    def no_ollama(*args, **kwargs):
        raise httpx.ConnectError("sem ollama")

    monkeypatch.setattr(llm.httpx, "get", no_ollama)
    assert llm._ollama_models("http://ollama.invalid") == [] and llm._ollama_models.cache_info().currsize == 1
    settings = logged.get("/api/settings").json()
    assert settings["integrations"]["youtube_research"] is False and settings["limits"]["max_video_hours"] == 8
    assert settings["media"] == {"encoder": "libx264", "render_fps": 30}
    assert logged.get("/api/references").json()["configured"] is False

    r = _put(logged, {"CLIPADOR_YOUTUBE_API_KEY": "AIza-chave", "CLIPADOR_MAX_VIDEO_HOURS": "3",
                      "CLIPADOR_RENDER_FPS": "60", "CLIPADOR_VIDEO_ENCODER": "h264_nvenc"})
    assert r.status_code == 200, r.text
    field = _fields(r.json())["CLIPADOR_YOUTUBE_API_KEY"]
    assert field["configured"] is True and field["value"] is None and field["in_file"] is True
    assert field["overridden_by_env"] is False
    assert llm._ollama_models.cache_info().currsize == 0  # lista de modelos do Ollama descartada
    settings = logged.get("/api/settings").json()
    assert settings["integrations"]["youtube_research"] is True
    assert settings["limits"]["max_video_hours"] == 3
    assert settings["media"] == {"encoder": "h264_nvenc", "render_fps": 60}  # cache do codificador descartado
    assert settings["gpu"]["nvenc"] is True
    assert logged.get("/api/references").json()["configured"] is True  # os outros modulos tambem enxergam

    # null e "" removem do arquivo; chave ausente no pedido fica como esta
    r = _put(logged, {"CLIPADOR_YOUTUBE_API_KEY": None, "CLIPADOR_RENDER_FPS": "",
                      "CLIPADOR_VIDEO_ENCODER": "libx264"})
    assert r.status_code == 200, r.text
    lines = _env_file().read_text(encoding="utf-8").splitlines()
    assert "CLIPADOR_MAX_VIDEO_HOURS=3" in lines and "CLIPADOR_VIDEO_ENCODER=libx264" in lines
    assert not any(line.startswith(("CLIPADOR_YOUTUBE_API_KEY", "CLIPADOR_RENDER_FPS")) for line in lines)
    fields = _fields(r.json())
    assert fields["CLIPADOR_YOUTUBE_API_KEY"]["configured"] is False
    assert fields["CLIPADOR_YOUTUBE_API_KEY"]["in_file"] is False
    assert fields["CLIPADOR_RENDER_FPS"]["value"] == "30"  # voltou ao padrao
    settings = logged.get("/api/settings").json()
    assert settings["integrations"]["youtube_research"] is False
    assert settings["media"] == {"encoder": "libx264", "render_fps": 30}
    assert settings["limits"]["max_video_hours"] == 3
    assert _put(logged, {"CLIPADOR_OLLAMA_MODEL": None}).status_code == 200  # remover o que nao existe nao e erro


def test_existing_file_keeps_comments_order_and_unknown_lines(logged):
    original = ("# minhas chaves\r\n\r\nOUTRA_COISA=fica\r\nexport CLIPADOR_WHISPER_MODEL=small  # antigo\r\n"
                "CLIPADOR_PORT=8000\r\n\r\n# fim\r\nclipador_whisper_model=repetida\r\nCLIPADOR_OLLAMA_MODEL=sai\r\n"
                "linha sem sentido\r\n")
    _env_file().write_bytes(original.encode("utf-8"))
    r = _put(logged, {"CLIPADOR_WHISPER_MODEL": "medium", "CLIPADOR_OLLAMA_MODEL": None,
                      "CLIPADOR_ANTHROPIC_MODEL": "claude-sonnet-5-5"})
    assert r.status_code == 200, r.text
    assert _env_file().read_bytes().decode("utf-8") == (
        "# minhas chaves\r\n\r\nOUTRA_COISA=fica\r\nCLIPADOR_WHISPER_MODEL=medium\r\n"
        "CLIPADOR_PORT=8000\r\n\r\n# fim\r\nlinha sem sentido\r\nCLIPADOR_ANTHROPIC_MODEL=claude-sonnet-5-5\r\n")
    assert config.get_settings().whisper_model == "medium"
    assert _put(logged, {"CLIPADOR_WHISPER_MODEL": "", "CLIPADOR_ANTHROPIC_MODEL": None}).status_code == 200
    assert _env_file().read_bytes().decode("utf-8") == (
        "# minhas chaves\r\n\r\nOUTRA_COISA=fica\r\nCLIPADOR_PORT=8000\r\n\r\n# fim\r\nlinha sem sentido\r\n")


def test_values_with_awkward_characters_come_back_exactly(logged, monkeypatch):
    _unset(monkeypatch, "CLIPADOR_GOOGLE_CLIENT_SECRET", "CLIPADOR_ANTHROPIC_API_KEY")
    tricky = "a b#c'd\"e\\f=g $h \\' fim\\"
    accents = "chave com acentuação é ok"
    r = _put(logged, {"CLIPADOR_GOOGLE_CLIENT_SECRET": tricky, "CLIPADOR_ANTHROPIC_API_KEY": accents})
    assert r.status_code == 200, r.text
    s = config.get_settings()
    assert s.google_client_secret == tricky and s.anthropic_api_key == accents
    assert "a b#c" not in r.text and "acentuação" not in r.text
    assert len(_env_file().read_text(encoding="utf-8").splitlines()) == 3  # cabecalho + uma linha por chave


def test_real_environment_variables_shadow_the_file_and_the_form_says_so(logged):
    fields = _fields(logged.get(INTEGRATIONS).json())
    assert fields["CLIPADOR_GOOGLE_CLIENT_ID"]["overridden_by_env"] is True  # o conftest define no ambiente
    assert fields["CLIPADOR_WHISPER_MODEL"]["overridden_by_env"] is False
    assert fields["CLIPADOR_WHISPER_MODEL"]["notice"] == ""
    r = _put(logged, {"CLIPADOR_GOOGLE_CLIENT_ID": "id-do-arquivo", "CLIPADOR_WHISPER_MODEL": "medium"})
    assert r.status_code == 200, r.text
    fields = _fields(r.json())
    shadowed = fields["CLIPADOR_GOOGLE_CLIENT_ID"]
    assert shadowed["in_file"] is True and shadowed["value"] == "cid"  # o ambiente continua valendo
    assert shadowed["overridden_by_env"] is True and shadowed["overridden"] is True
    assert "CLIPADOR_GOOGLE_CLIENT_ID" in shadowed["notice"] and "prioridade" in shadowed["notice"]
    free = fields["CLIPADOR_WHISPER_MODEL"]
    assert free["value"] == "medium" and free["in_file"] is True and free["overridden_by_env"] is False


def test_failed_write_leaves_the_previous_file_intact(logged, monkeypatch):
    _put(logged, {"CLIPADOR_WHISPER_MODEL": "medium"})
    before = _env_file().read_bytes()

    def locked(src, dst):
        raise PermissionError("arquivo em uso")

    monkeypatch.setattr(settings_store.os, "replace", locked)
    monkeypatch.setattr(settings_store.time, "sleep", lambda seconds: None)
    r = _put(logged, {"CLIPADOR_WHISPER_MODEL": "small", "CLIPADOR_ANTHROPIC_API_KEY": "sk-ant-SEGREDO"})
    assert r.status_code == 409 and "gravar o arquivo de configurações" in r.json()["detail"]
    assert "SEGREDO" not in r.text
    assert _env_file().read_bytes() == before and config.get_settings().whisper_model == "medium"
    assert sorted(p.name for p in _env_file().parent.glob("config.env*")) == ["config.env"]  # sem temporario


def test_file_that_would_not_load_is_rolled_back(logged, monkeypatch):
    _put(logged, {"CLIPADOR_WHISPER_MODEL": "medium"})
    before = _env_file().read_bytes()
    # simula uma validacao que deixou passar um valor que o carregador de configuracoes recusa
    monkeypatch.setattr(settings_store, "_clean", lambda spec, raw: raw)
    r = _put(logged, {"CLIPADOR_RENDER_FPS": "muitos", "CLIPADOR_WHISPER_MODEL": "small"})
    assert r.status_code == 400 and "nada foi alterado" in r.json()["detail"]
    assert _env_file().read_bytes() == before
    s = config.get_settings()
    assert s.render_fps == 30 and s.whisper_model == "medium"
    assert logged.get("/api/settings").status_code == 200  # o programa segue funcionando


def test_form_is_read_only_when_there_is_no_file_to_write(logged, monkeypatch):
    _unset(monkeypatch, "CLIPADOR_ENV_FILE")  # e o .env da raiz segue ignorado pelo conftest
    body = logged.get(INTEGRATIONS).json()
    assert body["env_file"] == "" and body["writable"] is False
    r = _put(logged, {"CLIPADOR_WHISPER_MODEL": "medium"})
    assert r.status_code == 409 and "arquivo de configurações" in r.json()["detail"]


# ============================================================================ 4.3 desktop e GPU em /api/settings
def test_settings_report_desktop_mode_and_gpu_block(logged, tmp_path, monkeypatch):
    body = logged.get("/api/settings").json()
    assert body["desktop"] is False
    block = body["gpu"]
    assert set(block) == {"device_count", "cuda_libs", "nvenc", "gpu_dir", "detail"}
    assert isinstance(block["device_count"], int) and block["device_count"] >= 0
    assert isinstance(block["cuda_libs"], bool) and block["nvenc"] is False  # conftest fixa libx264
    assert block["gpu_dir"] is None and block["detail"].endswith(".")
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1", CLIPADOR_GPU_DIR=str(tmp_path / "gpu"))
    body = logged.get("/api/settings").json()
    assert body["desktop"] is True and body["gpu"]["gpu_dir"] == str(tmp_path / "gpu")


def test_cuda_libs_are_found_in_gpu_dir_and_site_packages(tmp_path, monkeypatch):
    gpu_dir = tmp_path / "gpu"
    monkeypatch.setattr(gpu, "_site_packages_dirs", lambda: [])
    _setenv(monkeypatch, CLIPADOR_GPU_DIR=str(gpu_dir), PATH=str(tmp_path / "vazio"))
    assert gpu.nvidia_bin_dirs() == [] and gpu.cuda_libs_present() is False
    cublas = _fake_dll(gpu_dir / "nvidia" / "cublas" / "bin", "cublas64_12.dll")
    (gpu_dir / "nvidia" / "sem_bin").mkdir()
    assert gpu.cuda_libs_present() is False  # ainda falta o cuDNN
    cudnn = _fake_dll(gpu_dir / "nvidia" / "cudnn" / "bin", "cudnn_ops64_9.dll")
    assert gpu.nvidia_bin_dirs() == [cublas, cudnn] and gpu.cuda_libs_present() is True

    _unset(monkeypatch, "CLIPADOR_GPU_DIR")
    assert gpu.cuda_libs_present() is False
    site = tmp_path / "venv" / "Lib" / "site-packages"
    _fake_dll(site / "nvidia" / "cublas" / "bin", "cublas64_12.dll")
    _fake_dll(site / "nvidia" / "cudnn" / "bin", "cudnn64_9.dll")
    monkeypatch.setattr(gpu, "_site_packages_dirs", lambda: [site])
    assert gpu.cuda_libs_present() is True

    # instalacao do CUDA no sistema (pastas do PATH) tambem conta
    monkeypatch.setattr(gpu, "_site_packages_dirs", lambda: [])
    system = tmp_path / "cuda" / "bin"
    _fake_dll(system, "cublas64_12.dll")
    _fake_dll(system, "cudnn64_9.dll")
    assert gpu.cuda_libs_present() is False
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "vazio"), str(system)]))
    assert gpu.cuda_libs_present() is True


def test_gpu_block_follows_the_optional_gpu_pack(logged, tmp_path, monkeypatch):
    gpu_dir = tmp_path / "gpu"
    monkeypatch.setattr(gpu, "_site_packages_dirs", lambda: [])
    monkeypatch.setattr(gpu, "cuda_device_count", lambda: 1)
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1", CLIPADOR_GPU_DIR=str(gpu_dir), PATH=str(tmp_path / "vazio"))
    block = logged.get("/api/settings").json()["gpu"]
    assert (block["device_count"], block["cuda_libs"], block["nvenc"]) == (1, False, False)
    assert "faltam as bibliotecas CUDA" in block["detail"] and "pacote de aceleração NVIDIA" in block["detail"]

    # o pacote e instalado com o app aberto: a resposta muda sem reiniciar
    _fake_dll(gpu_dir / "nvidia" / "cublas" / "bin", "cublas64_12.dll")
    _fake_dll(gpu_dir / "nvidia" / "cudnn" / "bin", "cudnn64_9.dll")
    block = logged.get("/api/settings").json()["gpu"]
    assert block["cuda_libs"] is True and block["detail"].startswith("Transcrição na GPU ativa.")
    _setenv(monkeypatch, CLIPADOR_VIDEO_ENCODER="h264_nvenc")
    block = logged.get("/api/settings").json()["gpu"]
    assert block["nvenc"] is True and block["detail"] == "Transcrição na GPU e codificação NVENC ativas."
    _setenv(monkeypatch, CLIPADOR_WHISPER_DEVICE="cpu")
    assert "configurada para usar o processador" in logged.get("/api/settings").json()["gpu"]["detail"]


def test_gpu_block_never_raises(logged, monkeypatch):
    from clipador.media import ffmpeg

    def boom(*args, **kwargs):
        raise FileNotFoundError("ffmpeg ausente")

    monkeypatch.setitem(sys.modules, "ctranslate2", None)  # import ctranslate2 passa a falhar
    monkeypatch.setattr(gpu, "cuda_libs_present", boom)
    monkeypatch.setattr(ffmpeg, "run_capture", boom)  # FFmpeg ausente: o teste do NVENC nem consegue rodar
    _unset(monkeypatch, "CLIPADOR_VIDEO_ENCODER")  # "auto" faz o Clipador testar o NVENC
    with pytest.raises(FileNotFoundError):
        ffmpeg.pick_video_encoder()
    block = gpu.status()
    assert (block["device_count"], block["cuda_libs"], block["nvenc"]) == (0, False, False) and block["detail"]
    r = logged.get("/api/settings")
    assert r.status_code == 200 and r.json()["gpu"] == block and r.json()["media"]["encoder"] == "libx264"


# ============================================================================ 4.5 DLLs do CUDA e queda para a CPU
@pytest.mark.skipif(sys.platform != "win32", reason="as DLLs do CUDA só entram no caminho de busca no Windows")
def test_cuda_dll_dirs_include_the_gpu_pack_once(tmp_path, monkeypatch):
    from clipador.ai import transcribe

    bin_dir = _fake_dll(tmp_path / "gpu" / "nvidia" / "cudnn" / "bin", "cudnn64_9.dll")
    added: list[str] = []
    monkeypatch.setattr(gpu, "_site_packages_dirs", lambda: [])
    monkeypatch.setattr(os, "add_dll_directory", lambda folder: added.append(folder) or object())
    monkeypatch.setattr(transcribe, "_dll_dirs", {})
    _setenv(monkeypatch, CLIPADOR_GPU_DIR=str(tmp_path / "gpu"), PATH=str(tmp_path / "vazio"))
    transcribe._add_cuda_dll_dirs()
    transcribe._add_cuda_dll_dirs()  # chamada a cada carga do modelo: nao pode repetir a pasta
    assert added == [str(bin_dir)]
    assert os.environ["PATH"].split(os.pathsep) == [str(bin_dir), str(tmp_path / "vazio")]


@pytest.mark.skipif(sys.platform != "win32", reason="a conferência das DLLs só existe no Windows")
def test_cuda_is_not_attempted_without_the_libraries(monkeypatch):
    from clipador.ai import transcribe

    monkeypatch.setitem(sys.modules, "ctranslate2", types.SimpleNamespace(get_cuda_device_count=lambda: 1))
    monkeypatch.setattr(gpu, "cuda_libs_present", lambda: False)
    assert transcribe._candidates() == [("small", "cpu", "int8")]
    _setenv(monkeypatch, CLIPADOR_WHISPER_DEVICE="cuda")  # mesmo pedindo a placa, sem DLL vai para a CPU
    assert transcribe._candidates() == [("small", "cpu", "int8")]
    monkeypatch.setattr(gpu, "cuda_libs_present", lambda: True)
    assert transcribe._candidates() == [("large-v3-turbo", "cuda", "float16"),
                                        ("large-v3-turbo", "cuda", "int8_float16")]


def test_missing_cuda_dll_at_model_load_falls_back_to_cpu(monkeypatch):
    from clipador.ai import transcribe

    class FakeWhisper:
        def __init__(self, name, device, compute_type, download_root):
            if device == "cuda":
                raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
            self.device = device

    cuda = [("grande", "cuda", "float16"), ("grande", "cuda", "int8_float16")]
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=FakeWhisper))
    monkeypatch.setattr(transcribe, "_add_cuda_dll_dirs", lambda: None)
    monkeypatch.setattr(transcribe, "_model", None)
    monkeypatch.setattr(transcribe, "_model_key", None)
    monkeypatch.setattr(transcribe, "_candidates", lambda: [*cuda, ("small", "cpu", "int8")])
    model, key = transcribe.load_model()
    assert key == ("small", "cpu", "int8") and model.device == "cpu"

    # com CLIPADOR_WHISPER_DEVICE=cuda nao ha candidato de CPU; a segunda tentativa cria um
    monkeypatch.setattr(transcribe, "_model", None)
    monkeypatch.setattr(transcribe, "_candidates", lambda: cuda)
    with pytest.raises(RuntimeError) as failure:
        transcribe.load_model()
    assert transcribe._is_gpu_failure(failure.value)
    model, key = transcribe.load_model(force_cpu=True)
    assert key == ("small", "cpu", "int8") and model.device == "cpu"


class _FakeModel:
    def __init__(self, device: str, error: Exception | None, lazy: bool):
        self.device, self.error, self.lazy = device, error, lazy

    def _segments(self):
        if self.error is not None and self.lazy:
            raise self.error  # o CTranslate2 so falha quando o primeiro trecho e pedido
        word = types.SimpleNamespace(start=0.0, end=0.5, word=" olá", probability=0.9)
        yield types.SimpleNamespace(start=0.0, end=1.0, text=" olá ", words=[word])

    def transcribe(self, audio, **kwargs):
        if self.error is not None and not self.lazy:
            raise self.error
        return self._segments(), types.SimpleNamespace(language="pt", language_probability=0.99)

    def detect_language(self, audio=None, **kwargs):
        return "pt", 0.99, [("pt", 0.99), ("en", 0.01)]


def _fake_transcription(monkeypatch, error: Exception, lazy: bool) -> list[bool]:
    from clipador.ai import transcribe

    calls: list[bool] = []

    def fake_load(force_cpu: bool = False):
        calls.append(force_cpu)
        if force_cpu:
            return _FakeModel("cpu", None, lazy), ("small", "cpu", "int8")
        return _FakeModel("cuda", error, lazy), ("grande", "cuda", "float16")

    monkeypatch.setattr(transcribe, "load_model", fake_load)
    monkeypatch.setattr(transcribe, "_decode_audio", lambda src, start, length: np.zeros(16000, dtype=np.float32))
    return calls


@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("message", [
    "Library cublas64_12.dll is not found or cannot be loaded",
    "Library libcublas.so.12 is not found or cannot be loaded",
    "Could not load library cudnn_ops64_9.dll. Error code 126",
    "CUDA failed with error out of memory",
    "cuDNN failed with status CUDNN_STATUS_NOT_INITIALIZED",
    "[WinError 126] The specified module could not be found",
])
def test_gpu_failure_at_first_inference_falls_back_to_cpu(monkeypatch, tmp_path, message, lazy):
    from clipador.ai import transcribe

    calls = _fake_transcription(monkeypatch, RuntimeError(message), lazy)
    out = transcribe.transcribe(tmp_path / "video.mp4", duration=1.0)
    assert calls == [False, True]
    assert out.device == "cpu" and out.language == "pt" and [s["text"] for s in out.segments] == ["olá"]


def test_unrelated_transcription_errors_are_not_retried_on_cpu(monkeypatch, tmp_path):
    from clipador.ai import transcribe

    calls = _fake_transcription(monkeypatch, ValueError("áudio corrompido"), lazy=True)
    with pytest.raises(ValueError, match="corrompido"):
        transcribe.transcribe(tmp_path / "video.mp4", duration=1.0)
    assert calls == [False]


# ============================================================================ 4.4 retorno do OAuth no desktop
def test_web_mode_callback_keeps_redirecting(client):
    r = client.get(CALLBACK, params={"error": "access_denied"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"].startswith("/contas?erro=")


def test_desktop_callback_shows_an_escaped_error_page(client, monkeypatch):
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1")
    r = client.get(CALLBACK, follow_redirects=False, params={
        "error": "access_denied", "error_description": '<script>alert("x")</script> & <img src=x onerror=y>'})
    assert r.status_code == 400 and "location" not in r.headers
    assert r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-store"
    assert r.headers["content-security-policy"] == CSP
    page = r.text
    assert '<html lang="pt-BR">' in page and "Não foi possível conectar a conta" in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &lt;img src=x onerror=y&gt;" in page
    assert "<script" not in page and "<img" not in page
    assert "http://" not in page and "https://" not in page and "url(" not in page  # nenhum recurso externo
    assert "volte ao Clipador" in page

    forged = client.get(CALLBACK, params={"code": "x", "state": "forjado.assinatura"}, follow_redirects=False)
    assert forged.status_code == 400 and "Assinatura do estado OAuth inválida." in forged.text
    cancelled = client.get(CALLBACK, params={"error": "access_denied"}, follow_redirects=False)
    assert cancelled.status_code == 400 and "Você cancelou ou recusou a autorização." in cancelled.text
    with session_scope() as db:
        assert db.scalars(select(Account)).all() == []


def test_desktop_callback_success_page_and_web_redirect(client, monkeypatch):
    from clipador.publish import youtube
    from clipador.security import sign_state

    monkeypatch.setattr(youtube, "exchange_code", lambda code, http: {
        "access_token": "AT-SEGREDO", "refresh_token": "RT-SEGREDO", "scope": "youtube.upload"})
    monkeypatch.setattr(youtube, "fetch_channel", lambda token, http: {
        "id": "UC1", "title": "Canal <b>Teste</b>", "handle": "@canal"})
    params = {"code": "codigo", "state": sign_state({"p": "youtube", "u": 1, "n": "nonce"})}

    web = client.get(CALLBACK, params=params, follow_redirects=False)
    assert web.status_code == 302 and web.headers["location"].startswith("/contas?conectado=Conta%20conectada")

    _setenv(monkeypatch, CLIPADOR_DESKTOP="1")
    r = client.get(CALLBACK, params=params, follow_redirects=False)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["content-security-policy"] == CSP
    assert "<h1>Conta conectada</h1>" in r.text and "Canal &lt;b&gt;Teste&lt;/b&gt;" in r.text
    assert "Pode fechar esta aba e voltar ao Clipador." in r.text
    assert "<b>Teste" not in r.text and "SEGREDO" not in r.text and "codigo" not in r.text
    with session_scope() as db:
        account = db.scalars(select(Account)).one()
        assert (account.platform, account.external_id, account.status) == ("youtube", "UC1", "connected")
        assert "SEGREDO" not in account.token_enc


# ============================================================================ 4.5 cabecalhos e documentacao da API
def test_html_responses_carry_the_content_security_policy(client):
    from clipador import main

    assert main.CONTENT_SECURITY_POLICY == CSP
    contract = REPO / "docs" / "desktop-contrato.md"
    if contract.is_file():
        assert CSP in contract.read_text(encoding="utf-8")  # exatamente a politica escrita no contrato
    r = client.get("/")
    assert r.status_code == 200
    if r.headers["content-type"].startswith("text/html"):
        assert r.headers["content-security-policy"] == CSP
    else:  # painel ainda nao compilado: "/" responde JSON, que nao leva a politica
        assert "content-security-policy" not in r.headers
    health = client.get("/api/health")
    assert "content-security-policy" not in health.headers
    assert health.headers["x-frame-options"] == "DENY" and health.headers["x-content-type-options"] == "nosniff"


def test_interactive_api_docs_exist_only_when_debugging(client):
    from fastapi import FastAPI

    from clipador import main

    assert config.get_settings().debug is False
    assert (main.app.docs_url, main.app.redoc_url, main.app.openapi_url) == (None, None, None)
    assert not {"/docs", "/redoc", "/openapi.json"} & {getattr(route, "path", "") for route in main.app.routes}
    for path in ("/openapi.json", "/docs", "/redoc"):
        r = client.get(path)
        # sem o painel compilado e 404; com ele, no maximo a pagina do painel (nunca o esquema da API)
        assert r.status_code == 404 or r.headers["content-type"].startswith("text/html"), path
        assert "swagger" not in r.text.lower() and '"openapi"' not in r.text
    assert main.docs_config(False) == {"docs_url": None, "redoc_url": None, "openapi_url": None}
    debug_app = FastAPI(**main.docs_config(True))
    assert (debug_app.docs_url, debug_app.redoc_url, debug_app.openapi_url) == ("/docs", "/redoc", "/openapi.json")


# ============================================================================ 7 importacao por caminho local
def test_local_path_import_uses_the_file_in_place_and_never_deletes_it(logged, tiny_video, tmp_path):
    """O que "Adicionar video" faz no app desktop: um POST /api/videos/import por arquivo, com `local_path`."""
    source = tmp_path / "Gravações do jogo" / "partida final.mp4"
    source.parent.mkdir()
    source.write_bytes(tiny_video.read_bytes())
    pid = logged.post("/api/projects", json={"name": "Projeto"}).json()["id"]
    body = {"project_id": pid, "local_path": str(source), "rights_confirmed": True}

    assert logged.post("/api/videos/import", json={**body, "rights_confirmed": False}).status_code == 400
    missing = logged.post("/api/videos/import", json={**body, "local_path": str(source.with_name("sumiu.mp4"))})
    assert missing.status_code == 400 and "não encontrado" in missing.json()["detail"]
    wrong = source.with_suffix(".txt")
    wrong.write_bytes(source.read_bytes())
    refused = logged.post("/api/videos/import", json={**body, "local_path": str(wrong)})
    assert refused.status_code == 400 and "Formato não suportado" in refused.json()["detail"]

    r = logged.post("/api/videos/import", json=body)
    assert r.status_code == 200, r.text
    video = r.json()
    assert (video["source_type"], video["original_filename"], video["title"]) == (
        "local", "partida final.mp4", "partida final")
    assert video["has_file"] is True and video["size_bytes"] == source.stat().st_size
    assert video["status"] == "processing" and video["rights_confirmed"] is True
    # o arquivo e usado onde esta: nada e copiado para a pasta de dados
    assert not [p for p in config.get_settings().videos_dir.rglob("*") if p.is_file()]
    # o caminho copiado do Explorador ("Copiar como caminho") vem entre aspas
    quoted = logged.post("/api/videos/import", json={**body, "local_path": f'"{source}"'})
    assert quoted.status_code == 200 and quoted.json()["original_filename"] == source.name

    # excluir o video da biblioteca nunca apaga o original do usuario
    for item in (video, quoted.json()):
        assert logged.delete(f"/api/videos/{item['id']}").json() == {"ok": True}
    assert source.is_file() and logged.get("/api/videos").json() == []


# ----------------------------------------------------------------------------- so dentro do programa
def test_panel_and_api_answer_only_to_the_program_window(client, monkeypatch):
    """Com o segredo do Clipador.exe definido, um navegador comum nao abre o painel nem fala com a API."""
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1", CLIPADOR_DESKTOP_TOKEN="segredo-desta-abertura")
    inside = {"X-Clipador-Desktop": "segredo-desta-abertura"}

    # fora da janela do programa: nada do painel, nada da API (nem a tela de login)
    page = client.get("/")
    assert page.status_code == 403 and "Abra o Clipador" in page.text and "<script" not in page.text
    for path in ("/api/auth/status", "/api/projects", "/api/settings", "/contas", "/assets/qualquer.js"):
        assert client.get(path).status_code == 403, path
    blocked = client.post("/api/auth/setup", json={"username": "invasor", "password": "senha-forte-123"})
    assert blocked.status_code == 403 and "programa para Windows" in blocked.json()["detail"]
    assert client.get("/api/auth/status", headers={"X-Clipador-Desktop": "errado"}).status_code == 403

    # excecoes necessarias: checagem de vida e retorno do OAuth (chega pelo navegador padrao)
    assert client.get("/api/health").status_code == 200
    callback = client.get("/api/oauth/youtube/callback", params={"error": "access_denied"}, follow_redirects=False)
    assert callback.status_code != 403 and "text/html" in callback.headers["content-type"]
    assert "Abra o Clipador" not in callback.text  # e a pagina de resultado do OAuth, nao o bloqueio
    assert client.get("/api/oauth/youtube/start").status_code == 403  # so o callback e publico

    # dentro da janela do programa tudo funciona como antes
    assert client.get("/api/auth/status", headers=inside).json()["needs_setup"] is True
    created = client.post("/api/auth/setup", headers=inside,
                          json={"username": "admin", "password": "senha-forte-123"})
    assert created.status_code == 200
    assert client.get("/api/projects", headers=inside).status_code == 200


def test_without_the_program_secret_nothing_is_locked(client, monkeypatch):
    """Modo de desenvolvimento (sem segredo): o comportamento continua o de sempre."""
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1", CLIPADOR_DESKTOP_TOKEN="")
    assert client.get("/api/auth/status").status_code == 200
    _setenv(monkeypatch, CLIPADOR_DESKTOP="", CLIPADOR_DESKTOP_TOKEN="sobrou-no-ambiente")
    assert client.get("/api/auth/status").status_code == 200  # fora do modo desktop o segredo e ignorado


# ----------------------------------------------------------------------------- nomes que o Windows nao aceita
# Caminhos que nunca podem ser um arquivo no Windows: caractere proibido, de controle ou nome com mais de 255
# unidades UTF-16. Antes, a busca de arquivos do painel estourava com WinError 123 e cada pedido virava um
# erro 500 com um traceback inteiro no log.
UNSERVABLE = ["/a%3Fb", "/%2A", "/x%7Cy", "/contas%3Ferro=1", "/a%3Cb%3E", "/a%22b", "/a%0Ab", "/a%5Cb",
              "/index.html%3A%3A$DATA", "/" + "a" * 256, "/assets/" + "a" * 300, "/" + "%F0%9F%98%80" * 128]


def test_paths_windows_cannot_store_get_404_instead_of_a_server_error(client, caplog):
    for path in UNSERVABLE:
        r = client.get(path)
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}, path
        assert r.headers["x-content-type-options"] == "nosniff", path  # os cabecalhos de seguranca continuam
    for method in ("HEAD", "POST", "PUT", "DELETE", "OPTIONS"):
        assert client.request(method, "/x%7Cy").status_code == 404, method
    assert not [rec for rec in caplog.records if rec.name == "clipador" and rec.levelname == "ERROR"]
    # nada muda para os caminhos de verdade (um nome de 255 letras e so um arquivo que nao existe)
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/" + "a" * 255).status_code == 404
    web_callback = client.get(CALLBACK, params={"error": "access_denied"}, follow_redirects=False)
    assert web_callback.status_code == 302


def test_only_the_exact_oauth_callback_is_public_in_the_program(client, monkeypatch):
    """ "//api/oauth/x/callback" nao e a rota do OAuth (cai na busca de arquivos do painel): sem o segredo do
    programa leva 403 como qualquer outro pedido, em vez de passar pelo bloqueio e derrubar o painel."""
    _setenv(monkeypatch, CLIPADOR_DESKTOP="1", CLIPADOR_DESKTOP_TOKEN="segredo-desta-abertura")
    inside = {"X-Clipador-Desktop": "segredo-desta-abertura"}
    # URL absoluta: o cliente de teste leria um "//api" relativo como nome de servidor
    crafted = "http://testserver//api/oauth/..%5C..%5C%2A/callback"

    for url in (crafted, "http://testserver//api/oauth/youtube/callback", "http://testserver//api/health",
                "/api/oauth/youtube/callback/", "/api/oauth//callback", "/api/oauth/youtube/callback/x"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 403 and "Clipador" in r.text, url
    for path in UNSERVABLE:
        assert client.get(path).status_code == 403, path

    # as duas excecoes de verdade continuam publicas
    assert client.get("/api/health").status_code == 200
    callback = client.get(CALLBACK, params={"error": "access_denied"}, follow_redirects=False)
    assert callback.status_code == 400 and "Você cancelou ou recusou a autorização." in callback.text
    # uma "plataforma" com nome impossivel passa pelo bloqueio como retorno do OAuth, mas nao derruba nada
    assert client.get("/api/oauth/%2A/callback").status_code in (400, 404)

    # a janela do programa continua abrindo o painel, e os caminhos impossiveis nao derrubam nada
    assert client.get("/", headers=inside).status_code == 200
    for path in [*UNSERVABLE, crafted]:
        assert client.get(path, headers=inside).status_code == 404, path
