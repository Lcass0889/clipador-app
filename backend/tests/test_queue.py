"""Fila persistente: duplicidade, tentativas, cancelamento e recuperacao apos reinicio."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from clipador import db as dbmod
from clipador.db import session_scope, utcnow
from clipador.jobs import queue
from clipador.jobs.queue import JobCancelled, PermanentError, RetryLater, enqueue, handler
from clipador.models import Job

calls: dict[str, int] = {}


@handler("t.ok", lane="light")
def _ok(ctx):
    calls["ok"] = calls.get("ok", 0) + 1


@handler("t.flaky", lane="light", max_attempts=3)
def _flaky(ctx):
    calls["flaky"] = calls.get("flaky", 0) + 1
    if calls["flaky"] < 3:
        raise ConnectionError("rede caiu")


@handler("t.always_fails", lane="light", max_attempts=2)
def _always(ctx):
    raise ValueError("sempre falha")


@handler("t.permanent", lane="light", max_attempts=5)
def _permanent(ctx):
    calls["permanent"] = calls.get("permanent", 0) + 1
    raise PermanentError("arquivo inválido")


@handler("t.later", lane="light")
def _later(ctx):
    raise RetryLater("limite diário", 3600)


@handler("t.cancellable", lane="light")
def _cancellable(ctx):
    with session_scope() as db:
        db.get(Job, ctx.job_id).cancel_requested = True
    ctx.progress(0.5, "meio", force=True)  # detecta o pedido de cancelamento
    raise AssertionError("não deveria continuar depois do cancelamento")


def _job(jid: int) -> Job:
    with session_scope() as db:
        j = db.get(Job, jid)
        db.expunge(j)
        return j


def _make_due(jid: int) -> None:
    with session_scope() as db:
        db.get(Job, jid).run_after = utcnow() - timedelta(seconds=1)


def test_dedupe_key_prevents_duplicate_active_jobs():
    with session_scope() as db:
        a = enqueue(db, "t.ok", {"x": 1}, dedupe_key="video:1")
        b = enqueue(db, "t.ok", {"x": 1}, dedupe_key="video:1")
        assert a.id == b.id
    assert queue.run_job(queue.claim("w", ("light",))) == "succeeded"
    with session_scope() as db:  # depois de terminar, a mesma chave pode ser usada de novo
        c = enqueue(db, "t.ok", {"x": 1}, dedupe_key="video:1")
        assert c.id != a.id


def test_claim_is_exclusive_and_respects_lane():
    with session_scope() as db:
        jid = enqueue(db, "t.ok").id
    assert queue.claim("w1", ("heavy",)) is None
    assert queue.claim("w1", ("light",)) == jid
    assert queue.claim("w2", ("light",)) is None  # ja reservada


def test_retry_with_backoff_then_success():
    calls.clear()
    with session_scope() as db:
        jid = enqueue(db, "t.flaky").id
    assert queue.run_job(queue.claim("w", ("light",))) == "queued"
    j = _job(jid)
    assert j.attempts == 1 and j.run_after > utcnow() and "conexão" in j.error.lower()
    assert queue.claim("w", ("light",)) is None  # ainda no periodo de espera
    _make_due(jid)
    assert queue.run_job(queue.claim("w", ("light",))) == "queued"
    _make_due(jid)
    assert queue.run_job(queue.claim("w", ("light",))) == "succeeded"
    assert calls["flaky"] == 3


def test_fails_after_max_attempts_with_readable_message():
    with session_scope() as db:
        jid = enqueue(db, "t.always_fails").id
    assert queue.run_job(queue.claim("w", ("light",))) == "queued"
    _make_due(jid)
    assert queue.run_job(queue.claim("w", ("light",))) == "failed"
    j = _job(jid)
    assert j.attempts == 2 and "sempre falha" in j.error and j.finished_at is not None


def test_permanent_error_is_not_retried():
    calls.clear()
    with session_scope() as db:
        jid = enqueue(db, "t.permanent").id
    assert queue.run_job(queue.claim("w", ("light",))) == "failed"
    assert calls["permanent"] == 1 and _job(jid).error == "arquivo inválido"


def test_retry_later_does_not_consume_attempts():
    with session_scope() as db:
        jid = enqueue(db, "t.later").id
    assert queue.run_job(queue.claim("w", ("light",))) == "queued"
    j = _job(jid)
    assert j.attempts == 0 and j.run_after > utcnow() + timedelta(minutes=50)


def test_cancel_queued_and_running():
    with session_scope() as db:
        queued = enqueue(db, "t.ok")
        queue.request_cancel(db, queued)
        assert queued.status == "cancelled"
        running_id = enqueue(db, "t.cancellable").id
    assert queue.run_job(queue.claim("w", ("light",))) == "cancelled"
    assert _job(running_id).status == "cancelled"


def test_ctx_progress_raises_when_cancel_requested():
    with session_scope() as db:
        jid = enqueue(db, "t.ok").id
        db.get(Job, jid).cancel_requested = True
    ctx = queue.JobContext(jid, "t.ok", {}, 1, 3)
    try:
        ctx.progress(0.1, "x", force=True)
    except JobCancelled:
        return
    raise AssertionError("cancelamento não detectado")


def test_recovery_after_restart_requeues_orphans():
    """Simula queda do processo: tarefa 'running' sem heartbeat volta para a fila; o banco persiste."""
    with session_scope() as db:
        jid = enqueue(db, "t.ok").id
    assert queue.claim("morto", ("light",)) == jid
    with session_scope() as db:
        db.get(Job, jid).heartbeat_at = utcnow() - timedelta(minutes=10)
    dbmod.reset_engine()  # "reinicia" o processo: nova conexao com o mesmo arquivo
    assert queue.recover_stale() == 1
    j = _job(jid)
    assert j.status == "queued" and "Retomando" in j.stage
    assert queue.run_job(queue.claim("novo", ("light",))) == "succeeded"


def test_recovery_gives_up_when_attempts_exhausted():
    with session_scope() as db:
        jid = enqueue(db, "t.ok", max_attempts=1).id
    queue.claim("morto", ("light",))
    with session_scope() as db:
        db.get(Job, jid).heartbeat_at = utcnow() - timedelta(minutes=10)
    queue.recover_stale()
    j = _job(jid)
    assert j.status == "failed" and "interrompida" in j.error


def test_fresh_heartbeat_is_not_recovered():
    with session_scope() as db:
        jid = enqueue(db, "t.ok").id
    queue.claim("vivo", ("light",))
    assert queue.recover_stale() == 0
    assert _job(jid).status == "running"


# ----------------------------------------------------------------------------- reflexo no video e no corte
def _video_with_clips(n_clips: int, *, stage: str, clip_status: str = "candidate") -> tuple[int, list[int]]:
    from clipador.models import Clip, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        v = Video(project_id=p.id, title="Partida", path="x", duration=60, status="processing", stage=stage,
                  progress=0.86 if stage == "render" else 0.2)
        db.add(v)
        db.flush()
        clips = [Clip(video_id=v.id, project_id=p.id, start=i * 10, end=i * 10 + 8, title=f"Corte {i}",
                      status=clip_status) for i in range(n_clips)]
        db.add_all(clips)
        db.flush()
        return v.id, [c.id for c in clips]


def _interrupt_until_given_up(jid: int, lane: str) -> None:
    """O processo morre durante a tarefa ate as tentativas acabarem (cada reinicio conta uma)."""
    for _ in range(_job(jid).max_attempts):
        assert queue.claim("morto", (lane,)) == jid
        with session_scope() as db:
            db.get(Job, jid).heartbeat_at = utcnow() - timedelta(minutes=10)
        assert queue.recover_stale() == 1


def test_recovery_giving_up_marks_the_video_as_failed_and_notifies():
    from clipador.models import Notification, Video

    video_id, _ = _video_with_clips(0, stage="transcribe")
    with session_scope() as db:
        jid = enqueue(db, "video.transcribe", {"video_id": video_id}, video_id=video_id).id
    _interrupt_until_given_up(jid, "heavy")
    assert _job(jid).status == "failed"
    with session_scope() as db:
        v = db.get(Video, video_id)
        assert v.status == "failed" and "interrompida" in v.error  # nao fica "processando" para sempre
        notes = db.scalars(select(Notification)).all()
        assert len(notes) == 1 and "Falha ao processar" in notes[0].title


def test_cancel_honoured_in_the_middle_of_a_stage_leaves_a_message_on_the_video():
    from clipador import pipeline
    from clipador.models import Video

    video_id, _ = _video_with_clips(0, stage="transcribe")
    ctx = queue.JobContext(1, "video.transcribe", {"video_id": video_id}, 1, 3)
    pipeline._failure_hook(ctx, "cancelled", "", False)  # a etapa em execucao atendeu o cancelamento
    with session_scope() as db:
        v = db.get(Video, video_id)
        assert (v.status, v.stage, v.error) == ("cancelled", "transcribe", "Processamento cancelado.")


def test_recovery_giving_up_releases_clip_and_video():
    from clipador.models import Clip, Video

    video_id, (clip_id,) = _video_with_clips(1, stage="render", clip_status="rendering")
    with session_scope() as db:
        jid = enqueue(db, "clip.render", {"clip_id": clip_id}, video_id=video_id, clip_id=clip_id).id
    _interrupt_until_given_up(jid, "heavy")
    with session_scope() as db:
        clip, v = db.get(Clip, clip_id), db.get(Video, video_id)
        assert clip.status == "failed" and "interrompida" in clip.error  # volta a oferecer "Renderizar"
        assert (v.status, v.stage, v.progress) == ("ready", "done", 1.0)


def test_cancelling_queued_renders_does_not_leave_the_video_processing():
    from clipador.models import Clip, Video

    video_id, clip_ids = _video_with_clips(3, stage="render")
    with session_scope() as db:
        for cid in clip_ids:
            enqueue(db, "clip.render", {"clip_id": cid}, dedupe_key=f"clip.render:{cid}", video_id=video_id,
                    clip_id=cid)
        for cid in clip_ids[:2]:
            assert queue.cancel_for(db, clip_id=cid) == 1
    with session_scope() as db:
        assert db.get(Video, video_id).status == "processing"  # ainda ha um render na fila
        assert queue.cancel_for(db, clip_id=clip_ids[2], job_type="video.select") == 0  # filtro por tipo
        assert queue.cancel_for(db, clip_id=clip_ids[2], job_type="clip.render") == 1
    with session_scope() as db:
        v = db.get(Video, video_id)
        assert (v.status, v.stage, v.progress) == ("ready", "done", 1.0)
        assert {db.get(Clip, cid).status for cid in clip_ids} == {"candidate"}


def test_momento_marcado_na_live_passa_na_frente_da_parte(tiny_video, monkeypatch):
    """C6: duas cadeias na fila (parte primeiro, marca depois): toda etapa da marca sai antes, até o render."""
    import shutil

    from clipador import pipeline, storage
    from clipador.ai.transcribe import Transcript
    from clipador.models import Project, Video
    from tests.conftest import run_queue

    monkeypatch.setattr(pipeline, "transcribe", lambda src, **kw: Transcript(
        language="pt", duration=14.0, model="teste", device="cpu", segments=[]))
    monkeypatch.setattr(pipeline, "unload_model", lambda: None)
    with session_scope() as db:
        p = Project(name="Lives", prefs={"min_duration": 6, "max_duration": 12, "clips_per_video": 1})
        db.add(p)
        db.flush()
        ids = {}
        for kind, extra in (("segment", {"index": 0, "own_from": 0.0, "own_to": None}),
                            ("mark", {"mark": 1, "marks": [7.0]})):
            v = Video(project_id=p.id, title=kind, source_type="live", rights_confirmed=True,
                      summary={"live": {"session_id": 0, "kind": kind, "offset": 0.0, **extra}})
            db.add(v)
            db.flush()
            target = storage.video_dir(v.id) / "fonte.mp4"
            shutil.copy(tiny_video, target)
            v.path = str(target)
            ids[kind] = v.id
        for kind in ("segment", "mark"):  # a parte entra na fila primeiro
            pipeline.start_pipeline(db, db.get(Video, ids[kind]))
    with session_scope() as db:
        assert {j.video_id: j.priority for j in db.scalars(select(Job)).all()} == {
            ids["segment"]: pipeline.PRIO_SEGMENT, ids["mark"]: pipeline.PRIO_MARK}

    order: list[tuple[str, int]] = []
    real_run = queue.run_job

    def spy(jid):
        with session_scope() as db:
            j = db.get(Job, jid)
            order.append((j.type, j.video_id))
        return real_run(jid)

    monkeypatch.setattr(queue, "run_job", spy)
    results = run_queue()
    assert all(status == "succeeded" for _, status in results), results
    mark_steps = [t for t, vid in order if vid == ids["mark"]]
    assert mark_steps[:4] == ["video.ingest", "video.transcribe", "video.analyze", "video.select"]
    assert "clip.render" in mark_steps
    last_mark = max(i for i, (_, vid) in enumerate(order) if vid == ids["mark"])
    first_part = min(i for i, (_, vid) in enumerate(order) if vid == ids["segment"])
    assert last_mark < first_part, order  # a marca chega ao render antes de a parte começar
    with session_scope() as db:
        renders = db.scalars(select(Job).where(Job.type == "clip.render")).all()
        assert {j.video_id: j.priority for j in renders}[ids["mark"]] == pipeline.PRIO_MARK
