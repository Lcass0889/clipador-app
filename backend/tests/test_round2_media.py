"""Cancelamento pedido no fim de uma etapa, depois da ultima verificacao dela: a etapa para ali mesmo.

O pedido chega pela rota real ("Cancelar processamento") enquanto o handler real esta no passo final
(poster, identificacao do jogo, titulos pela IA...). Antes, a etapa terminava como concluida, enfileirava
a proxima e o video voltava a "processando".
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from clipador.db import session_scope
from clipador.jobs import queue
from clipador.jobs.queue import enqueue
from clipador.models import Clip, Job, Project, Publication, Video

NEXT_STAGE = {"ingest": "transcribe", "transcribe": "analyze", "analyze": "select"}


def _transcript():
    from clipador.ai.transcribe import Transcript

    words = [{"t0": 4.6 + i * 0.4, "t1": 5.0 + i * 0.4, "text": w, "p": 1}
             for i, w in enumerate(["Olha", "isso,", "que", "jogada!"])]
    return Transcript(language="pt", language_probability=0.99, duration=14.0, model="teste", device="cpu",
                      segments=[{"id": 0, "start": 4.6, "end": 6.4, "text": "Olha isso, que jogada!", "words": words}])


def _upload(logged, tiny_video, monkeypatch, **project) -> int:
    from clipador import pipeline

    monkeypatch.setattr(pipeline, "transcribe", lambda src, **kw: _transcript())
    monkeypatch.setattr(pipeline, "unload_model", lambda: None)
    pid = logged.post("/api/projects", json={"name": "Projeto", "game": "Valorant", "prefs": {
        "min_duration": 6, "max_duration": 12, "clips_per_video": 1}, **project}).json()["id"]
    video = logged.post("/api/videos/upload", content=tiny_video.read_bytes(), params={
        "project_id": pid, "filename": "partida.mp4", "rights_confirmed": "true"}).json()
    return video["id"]


def _run_next(expected: str) -> str:
    jid = queue.claim("teste", ("heavy", "light"))
    assert jid is not None, f"fila vazia; esperava {expected}"
    with session_scope() as db:
        assert db.get(Job, jid).type == expected
    return queue.run_job(jid)


def _cancelling(logged, video_id: int, real, answers: list):
    """`real`, mas o usuario confirma "Cancelar processamento" bem na hora em que ela comeca a trabalhar."""

    def wrapper(*args, **kwargs):
        if not answers:
            answers.append(logged.post(f"/api/videos/{video_id}/cancel").json())
        return real(*args, **kwargs)

    return wrapper


def _video(video_id: int) -> tuple[str, str]:
    with session_scope() as db:
        v = db.get(Video, video_id)
        return v.status, v.stage


def _jobs(video_id: int) -> list[tuple[str, str]]:
    with session_scope() as db:
        return [(j.type, j.status) for j in db.scalars(select(Job).where(Job.video_id == video_id).order_by(Job.id))]


@pytest.mark.parametrize("stage", ["ingest", "transcribe", "analyze"])
def test_cancel_at_the_end_of_a_stage_does_not_start_the_next_one(stage, logged, tiny_video, monkeypatch):
    from clipador import pipeline
    from clipador.ai import games

    vid = _upload(logged, tiny_video, monkeypatch)
    order = ["ingest", "transcribe", "analyze"]
    for earlier in order[:order.index(stage)]:
        assert _run_next(f"video.{earlier}") == "succeeded"

    answers: list = []
    if stage == "ingest":  # durante a extracao do poster
        monkeypatch.setattr(pipeline, "extract_frame", _cancelling(logged, vid, pipeline.extract_frame, answers))
    elif stage == "transcribe":  # no fim da transcricao
        monkeypatch.setattr(pipeline, "transcribe", _cancelling(logged, vid, pipeline.transcribe, answers))
    else:  # enquanto a identificacao do jogo espera a IA
        monkeypatch.setattr(games, "identify_game", _cancelling(logged, vid, games.identify_game, answers))

    assert _run_next(f"video.{stage}") == "cancelled"
    assert answers == [{"cancelled_jobs": 1}]
    assert _video(vid) == ("cancelled", stage)  # nao voltou a "processando" nem avancou de etapa
    assert _jobs(vid)[-1] == (f"video.{stage}", "cancelled")
    assert queue.claim("teste", ("heavy", "light")) is None  # a proxima etapa nao foi enfileirada

    # "Tentar de novo" repete a etapa cancelada e o processamento segue normalmente
    with session_scope() as db:
        last = db.scalars(select(Job.id).where(Job.video_id == vid).order_by(Job.id.desc())).first()
    assert logged.post(f"/api/jobs/{last}/retry").status_code == 200
    assert _run_next(f"video.{stage}") == "succeeded"
    assert _video(vid) == ("processing", NEXT_STAGE[stage])
    assert _jobs(vid)[-1] == (f"video.{NEXT_STAGE[stage]}", "queued")


def test_cancel_while_titles_are_generated_keeps_the_file_but_approves_nothing(logged, tiny_video, monkeypatch):
    """Projeto no modo automatico: o render ja terminou e a IA ainda escreve os titulos quando o usuario cancela."""
    from pathlib import Path

    from clipador import pipeline

    vid = _upload(logged, tiny_video, monkeypatch, mode="auto")
    for name in ("video.ingest", "video.transcribe", "video.analyze", "video.select"):
        assert _run_next(name) == "succeeded"
    answers: list = []
    monkeypatch.setattr(pipeline, "generate_metadata",
                        _cancelling(logged, vid, pipeline.generate_metadata, answers))
    assert _run_next("clip.render") == "cancelled"
    assert answers == [{"cancelled_jobs": 1}]
    with session_scope() as db:
        clip = db.scalars(select(Clip).where(Clip.video_id == vid)).one()
        # o arquivo novo ja estava no destino: o registro acompanha o que esta no disco...
        assert clip.status == "rendered" and Path(clip.output_path).exists()
        assert clip.render_hash and clip.content_hash
        # ...mas nada e aprovado nem agendado depois do cancelamento
        assert clip.approval == "pending"
        assert db.scalars(select(Publication)).all() == []
    assert _video(vid) == ("cancelled", "render")
    assert queue.claim("teste", ("heavy", "light")) is None


def test_cancel_after_the_download_does_not_start_the_processing(logged, monkeypatch):
    """Importacao por link: o cancelamento chega enquanto o arquivo baixado e conferido (hash)."""
    from clipador import pipeline, storage

    class FakeDownload:
        status_code = 200
        headers = {"content-type": "video/mp4", "content-length": "4096"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self, chunk_size=None):
            yield b"\0" * 4096

    monkeypatch.setattr(pipeline.httpx, "stream", lambda *args, **kwargs: FakeDownload())
    with session_scope() as db:
        project = Project(name="Projeto")
        db.add(project)
        db.flush()
        video = Video(project_id=project.id, title="Por link", source_type="url", rights_confirmed=True,
                      source_url="https://exemplo.com/arquivos/partida.mp4", status="processing", stage="ingest")
        db.add(video)
        db.flush()
        vid = video.id
        enqueue(db, "video.import_url", {"video_id": vid}, dedupe_key=f"video.import:{vid}", video_id=vid)

    answers: list = []
    monkeypatch.setattr(storage, "sha256_file", _cancelling(logged, vid, storage.sha256_file, answers))
    assert _run_next("video.import_url") == "cancelled"
    assert answers == [{"cancelled_jobs": 1}]
    assert _video(vid) == ("cancelled", "ingest")
    assert _jobs(vid) == [("video.import_url", "cancelled")]  # a validacao do arquivo nao entrou na fila
    with session_scope() as db:
        assert db.get(Video, vid).path == ""
    assert list(storage.video_dir(vid).iterdir()) == []  # como no cancelamento durante o download, nada fica
