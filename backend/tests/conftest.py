"""Ambiente isolado para cada teste: pasta de dados temporaria, banco novo, sem IA e sem chaves reais."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ENV = {
    "CLIPADOR_EMBED_WORKER": "0", "CLIPADOR_LLM_PROVIDER": "none", "CLIPADOR_YOUTUBE_API_KEY": "",
    "CLIPADOR_ANTHROPIC_API_KEY": "", "CLIPADOR_GOOGLE_CLIENT_ID": "cid", "CLIPADOR_GOOGLE_CLIENT_SECRET": "csecret",
    "CLIPADOR_INSTAGRAM_APP_ID": "igid", "CLIPADOR_INSTAGRAM_APP_SECRET": "igsecret",
    "CLIPADOR_TIKTOK_CLIENT_KEY": "tkkey", "CLIPADOR_TIKTOK_CLIENT_SECRET": "tksecret",
    "CLIPADOR_SECRET_KEY": "chave-de-teste", "CLIPADOR_BASE_URL": "http://localhost:8000",
    "CLIPADOR_VIDEO_ENCODER": "libx264",
    # o chat ao vivo da Twitch nunca abre rede nos testes (os do chat usam um servidor falso local)
    "CLIPADOR_TWITCH_IRC_URL": "off",
    # O .env da raiz (de quem desenvolve) nunca entra nos testes; veja config.env_files().
    "CLIPADOR_IGNORE_ROOT_ENV": "1",
}
# Variaveis do ambiente real que podem continuar valendo: so dizem onde esta o FFmpeg nesta maquina.
KEEP_FROM_REAL_ENV = {"CLIPADOR_FFMPEG_PATH", "CLIPADOR_FFPROBE_PATH"}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    for key in [k for k in os.environ if k.upper().startswith("CLIPADOR_")]:
        if key.upper() not in KEEP_FROM_REAL_ENV:
            monkeypatch.delenv(key)  # nada do ambiente de quem roda os testes (ex.: CLIPADOR_DESKTOP) vaza
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CLIPADOR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CLIPADOR_ENV_FILE", str(tmp_path / "config.env"))  # arquivo do formulario de chaves
    monkeypatch.setenv("CLIPADOR_EXPORT_DIR", str(tmp_path / "prontos"))  # nunca a pasta Videos de quem roda
    from clipador import db, settings_store

    # configuracoes e tudo o que e calculado a partir delas (codificador, modelos do Ollama) recomecam do zero
    settings_store.reload_settings()
    db.reset_engine()
    db.init_db()
    from clipador import worker
    from clipador.api import auth

    worker.register_handlers()
    # o limite de tentativas de login fica na memoria do processo: falhas de um teste nao contam no seguinte
    monkeypatch.setattr(auth, "_FAILS", {})
    yield
    db.reset_engine()
    settings_store.reload_settings()


@pytest.fixture(scope="session")
def tiny_video(tmp_path_factory) -> Path:
    """Video sintetico 640x360 de 14 s: um objeto cruza a tela e ha dois 'eventos' sonoros (5 s e 10 s)."""
    out = tmp_path_factory.mktemp("media") / "tiny.mp4"
    # O quadrado amarelo atravessa a tela da esquerda para a direita (overlay conhece o tempo; drawbox nao).
    vf = ("color=c=0x203040:s=640x360:r=30:d=14[bg];color=c=yellow:s=60x60:r=30:d=14[box];"
          "[bg][box]overlay=x='40+36*t':y=150:eval=frame,"
          "drawbox=x=10:y=320:w=120:h=30:color=white@0.8:t=fill,format=yuv420p[v];"
          "sine=f=220:d=14,volume='if(between(t,5,6)+between(t,10,11),1.0,0.02)':eval=frame[a]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", vf, "-map", "[v]",
                    "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-t", "14", str(out)],
                   check=True)
    return out


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from clipador.main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture
def logged(client):
    r = client.post("/api/auth/setup", json={"username": "admin", "password": "senha-forte-123"})
    assert r.status_code == 200, r.text
    return client


def run_queue(max_jobs: int = 50) -> list[tuple[str, str]]:
    """Processa a fila ate esvaziar (tarefas agendadas para o futuro ficam de fora)."""
    from clipador.db import session_scope
    from clipador.jobs import queue
    from clipador.models import Job

    done = []
    for _ in range(max_jobs):
        jid = queue.claim("teste", ("heavy", "light"))
        if jid is None:
            break
        with session_scope() as db:
            name = db.get(Job, jid).type
        done.append((name, queue.run_job(jid)))
    return done
