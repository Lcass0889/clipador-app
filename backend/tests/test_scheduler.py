"""Calendario, limites por conta, prevencao de duplicidade e recuperacao de falhas na publicacao."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from clipador.db import session_scope, utcnow
from clipador.media.render import render_clip
from clipador.models import Account, Clip, Job, Notification, Project, Publication, Video
from clipador.publish import scheduler, youtube
from clipador.publish.base import PublishError, PublishResult
from clipador.publish.scheduler import (ScheduleError, autopilot_schedule, create_publication, next_slot, tick,
                                        to_local, to_utc)
from clipador.security import encrypt_json
from tests.conftest import run_queue


@pytest.fixture(scope="module")
def rendered(tiny_video, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("render")
    return render_clip(tiny_video, 0.0, 8.0, {"layout": "fill", "words": []}, out, basename="c").output


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """As tarefas periodicas (metricas) nao podem tocar a rede durante os testes."""
    monkeypatch.setattr(youtube, "fetch_metrics", lambda token, ids, http: {})
    # a conferencia periodica das contas tambem nao pode tocar a rede
    from clipador.publish import instagram as _ig, tiktok as _tt
    monkeypatch.setattr(youtube, "check", lambda token, http: [])
    monkeypatch.setattr(_ig, "check", lambda token, ig_id, http: [])
    monkeypatch.setattr(_tt, "check", lambda token, http: [])
    # nem a busca do post no perfil do TikTok (depois de um envio para a caixa de entrada) e as metricas das outras
    # plataformas: com a rede de verdade, o token falso volta 401 e vira aviso de "Reconecte a conta"
    monkeypatch.setattr(_tt, "list_videos", lambda token, http, since_ts, max_pages=5: [])
    monkeypatch.setattr(_tt, "fetch_metrics", lambda token, ids, http: {})
    monkeypatch.setattr(_ig, "fetch_metrics", lambda token, ids, http: {})


def publish_results() -> list[str]:
    return [status for name, status in run_queue() if name == "publication.publish"]


@pytest.fixture
def world(rendered):
    """Projeto + video + corte renderizado e aprovado + conta do YouTube conectada."""
    with session_scope() as db:
        p = Project(name="P", prefs={"variant_min_days": 7})
        db.add(p)
        db.flush()
        v = Video(project_id=p.id, title="v", path="x", duration=14)
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=p.id, start=0, end=8, title="Corte", status="rendered",
                 approval="approved", output_path=str(rendered), output_duration=8.0, content_hash="hash-a",
                 meta={"youtube": {"title": "Título YT", "description": "Desc", "hashtags": ["valorant"]}})
        a = Account(platform="youtube", external_id="UC1", username="canal", label="Meu canal",
                    token_enc=encrypt_json({"access_token": "tok", "refresh_token": "ref", "expires_at": 9e12}),
                    timezone="America/Sao_Paulo", slots=["12:00", "18:00"], weekdays=[0, 1, 2, 3, 4, 5, 6],
                    daily_limit=2, min_interval_minutes=120, auto_publish=True)
        db.add_all([c, a])
        db.flush()
        return {"project": p.id, "video": v.id, "clip": c.id, "account": a.id}


def _clone_clip(db, world, content_hash: str, variant_of: int | None = None) -> Clip:
    base = db.get(Clip, world["clip"])
    c = Clip(video_id=base.video_id, project_id=base.project_id, start=0, end=8, title="Outro", status="rendered",
             approval="approved", output_path=base.output_path, output_duration=8.0, content_hash=content_hash,
             variant_of=variant_of, meta=base.meta)
    db.add(c)
    db.flush()
    return c


def test_timezone_conversion_round_trip():
    utc = to_utc(datetime(2026, 7, 1, 18, 30), "America/Sao_Paulo")
    assert utc == datetime(2026, 7, 1, 21, 30)
    assert to_local(utc, "America/Sao_Paulo").strftime("%H:%M") == "18:30"
    assert to_utc(datetime(2026, 7, 1, 18, 30), "Europe/Lisbon") == datetime(2026, 7, 1, 17, 30)


def test_next_slot_uses_account_slots_in_its_timezone(world):
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        when = next_slot(db, acc)
        local = to_local(when, acc.timezone)
        assert local.strftime("%H:%M") in ("12:00", "18:00") and when > utcnow()
        acc.weekdays = [(local.weekday() + 3) % 7]  # so um dia da semana permitido
        only = to_local(next_slot(db, acc), acc.timezone)
        assert only.weekday() == acc.weekdays[0]


def test_daily_limit_and_min_interval(world, monkeypatch):
    # relogio fixo (02:00 em Sao Paulo): os dois horarios do dia ainda estao por vir, a qualquer hora que o teste rode
    monkeypatch.setattr(scheduler, "utcnow", lambda: datetime(2026, 7, 1, 5, 0))
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        first = create_publication(db, db.get(Clip, world["clip"]), platform="youtube", account=acc, when=None)
        second = create_publication(db, _clone_clip(db, world, "hash-b"), platform="youtube", account=acc, when=None)
        third = create_publication(db, _clone_clip(db, world, "hash-c"), platform="youtube", account=acc, when=None)
        days = [to_local(p.scheduled_at, acc.timezone).date() for p in (first, second, third)]
        assert days[0] == days[1] and days[2] > days[1]  # limite de 2 por dia empurra o terceiro
        assert second.scheduled_at - first.scheduled_at >= timedelta(minutes=120)
        with pytest.raises(ScheduleError, match="menos de 120 min"):
            create_publication(db, _clone_clip(db, world, "hash-d"), platform="youtube", account=acc,
                               when=third.scheduled_at + timedelta(minutes=30))
        with pytest.raises(ScheduleError, match="Limite de 2"):
            create_publication(db, _clone_clip(db, world, "hash-e"), platform="youtube", account=acc,
                               when=first.scheduled_at + timedelta(hours=3))


def test_duplicate_publication_is_blocked(world):
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        clip = db.get(Clip, world["clip"])
        pub = create_publication(db, clip, platform="youtube", account=acc, when=None)
        with pytest.raises(ScheduleError, match="duplicidade"):
            create_publication(db, clip, platform="youtube", account=acc, when=None)
        # mesmo arquivo em outro corte tambem e duplicata (a chave usa o conteudo)
        with pytest.raises(ScheduleError, match="duplicidade"):
            create_publication(db, _clone_clip(db, world, "hash-a"), platform="youtube", account=acc, when=None)
        # o modo automatico nao duplica ao ser chamado de novo
        assert autopilot_schedule(db, clip) == []
        assert len(db.scalars(select(Publication)).all()) == 1
        # cancelar libera um novo agendamento
        pub.status, pub.dedupe_key = "cancelled", f"{pub.dedupe_key}:cancelled:{pub.id}"
        db.flush()
        assert create_publication(db, clip, platform="youtube", account=acc, when=None).id != pub.id


def test_variants_need_spacing_on_the_same_account(world):
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        acc.daily_limit, acc.min_interval_minutes = 10, 0
        root = db.get(Clip, world["clip"])
        first = create_publication(db, root, platform="youtube", account=acc, when=None)
        variant = _clone_clip(db, world, "hash-variante", variant_of=root.id)
        with pytest.raises(ScheduleError, match="menos de 7 dias"):
            create_publication(db, variant, platform="youtube", account=acc,
                               when=first.scheduled_at + timedelta(days=2))
        ok = create_publication(db, variant, platform="youtube", account=acc,
                                when=first.scheduled_at + timedelta(days=8))
        assert ok.status == "scheduled"


def _due_publication(world) -> int:
    with session_scope() as db:
        pub = create_publication(db, db.get(Clip, world["clip"]), platform="youtube",
                                 account=db.get(Account, world["account"]), when=None)
        pub.scheduled_at = utcnow() - timedelta(minutes=1)
        return pub.id


def test_publish_success_is_idempotent(world, monkeypatch):
    calls = []

    def fake_publish(token, req, state, save_state, progress, http):
        calls.append(req.title)
        save_state({"session_uri": "https://upload/sessao"})
        return PublishResult(status="published", external_id="VID123", url="https://www.youtube.com/shorts/VID123",
                             state={"video_id": "VID123"})

    monkeypatch.setattr(youtube, "publish", fake_publish)
    pub_id = _due_publication(world)
    assert tick()["queued"] == 1
    assert tick()["queued"] == 0  # o agendador nao enfileira duas vezes
    assert publish_results() == ["succeeded"]
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "published" and pub.external_url.endswith("VID123") and pub.published_at
        # rodar a tarefa de novo (ex.: apos reinicio) nao publica outra vez
        from clipador.jobs.queue import enqueue

        enqueue(db, "publication.publish", {"publication_id": pub_id})
    run_queue()
    assert calls == ["Título YT"]


def test_auth_failure_marks_account_and_asks_for_action(world, monkeypatch):
    def expired(token, http):
        raise PublishError("A autorização do Google expirou ou foi revogada. Reconecte a conta.",
                           needs_action=True, auth=True)

    monkeypatch.setattr(youtube, "ensure_token", expired)
    pub_id = _due_publication(world)
    tick()
    run_queue()
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        acc = db.get(Account, world["account"])
        assert pub.status == "needs_action" and "Reconecte" in pub.last_error
        assert acc.status == "expired"
        titles = [n.title for n in db.scalars(select(Notification)).all()]
        assert any("Reconecte a conta" in t for t in titles) and any("não concluída" in t for t in titles)
        assert not pub.external_id  # nada foi marcado como publicado


def _expire_access_token(world) -> None:
    """O token de acesso (1 h de validade) venceu; o de renovacao continua valido."""
    with session_scope() as db:
        db.get(Account, world["account"]).token_enc = encrypt_json(
            {"access_token": "velho", "refresh_token": "ref", "expires_at": 0})


def _account_state(world) -> tuple[str, str, list[str]]:
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        return acc.status, acc.status_detail, [n.title for n in db.scalars(select(Notification)).all()]


@respx.mock
def test_token_endpoint_hiccup_retries_the_publication_and_keeps_the_account_connected(world, monkeypatch):
    """Um 503 do Google ao renovar o token nao e conta expirada: a tarefa tenta de novo pelo backoff normal e
    publica quando o Google volta, sem o usuario precisar reconectar nada."""
    sent = []

    def fake_publish(token, req, state, save_state, progress, http):
        sent.append(token["access_token"])
        return PublishResult(status="published", external_id="VID1", url="https://www.youtube.com/shorts/VID1",
                             state={"video_id": "VID1"})

    monkeypatch.setattr(youtube, "publish", fake_publish)
    _expire_access_token(world)
    token_endpoint = respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(503))
    pub_id = _due_publication(world)
    tick()
    run_queue()
    # a publicacao e a conferencia periodica das contas tentaram renovar; nenhuma publicou nada
    assert token_endpoint.call_count == 2 and sent == []
    assert _account_state(world) == ("connected", "", [])  # nem "expirada", nem aviso de "Reconecte a conta"
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "scheduled" and "Erro temporário do Google" in pub.last_error
        job = db.scalars(select(Job).where(Job.type == "publication.publish")).one()
        assert job.status == "queued" and job.attempts == 1 and job.run_after > utcnow()
        job.run_after = utcnow() - timedelta(seconds=1)

    respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(200, json={"access_token": "novo",
                                                                              "expires_in": 3600}))
    assert publish_results() == ["succeeded"]
    assert sent == ["novo"]
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "published"
        assert db.get(Account, world["account"]).status == "connected"


@respx.mock
def test_token_endpoint_hiccup_during_metrics_does_not_expire_the_account(world):
    """A coleta de metricas (a cada 6 h) renova o token mesmo sem publicacao em andamento."""
    from clipador.jobs.queue import enqueue
    from clipador.security import decrypt_json

    _expire_access_token(world)
    with session_scope() as db:
        pub = create_publication(db, db.get(Clip, world["clip"]), platform="youtube",
                                 account=db.get(Account, world["account"]), when=None)
        pub.status, pub.published_at, pub.external_id = "published", utcnow(), "VID1"
        enqueue(db, "metrics.collect", {})
    token_endpoint = respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(429))
    assert run_queue() == [("metrics.collect", "succeeded")]
    assert token_endpoint.call_count == 1
    assert _account_state(world) == ("connected", "", [])

    # na coleta seguinte o Google responde e o token e renovado normalmente
    respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(200, json={"access_token": "novo",
                                                                              "expires_in": 3600}))
    with session_scope() as db:
        enqueue(db, "metrics.collect", {})
    assert run_queue() == [("metrics.collect", "succeeded")]
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        assert acc.status == "connected" and decrypt_json(acc.token_enc)["access_token"] == "novo"


def test_retryable_failure_backs_off_then_fails_without_fake_success(world, monkeypatch):
    attempts = []

    def flaky(token, req, state, save_state, progress, http):
        attempts.append(1)
        raise PublishError("Erro temporário do YouTube (503).", retryable=True)

    monkeypatch.setattr(youtube, "publish", flaky)
    pub_id = _due_publication(world)
    tick()
    for _ in range(6):
        run_queue()
        with session_scope() as db:
            for j in db.scalars(select(Job).where(Job.status == "queued")).all():
                assert j.run_after > utcnow() - timedelta(seconds=1)  # espera crescente entre tentativas
                j.run_after = utcnow() - timedelta(seconds=1)
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert len(attempts) == 4  # max_attempts da tarefa de publicacao
        assert pub.status == "failed" and "503" in pub.last_error and not pub.published_at


def test_quota_error_reschedules_without_consuming_attempts(world, monkeypatch):
    def quota(token, req, state, save_state, progress, http):
        raise PublishError("A cota diária da API do YouTube acabou.", retryable=True, retry_after=3 * 3600)

    monkeypatch.setattr(youtube, "publish", quota)
    pub_id = _due_publication(world)
    tick()
    run_queue()
    with session_scope() as db:
        job = db.scalars(select(Job).where(Job.type == "publication.publish")).one()
        assert job.status == "queued" and job.attempts == 0 and job.run_after > utcnow() + timedelta(hours=2)
        assert db.get(Publication, pub_id).status == "scheduled"


def test_overdue_posts_after_the_app_was_closed_do_not_all_go_out_at_once(world, monkeypatch):
    # 28/11/2026: o PC ficou desligado o dia todo e as 4 postagens do dia venceram juntas. Ao abrir o Clipador
    # (23:48 em Sao Paulo), so a mais antiga sai; as outras vao para os proximos horarios livres da conta.
    now = datetime(2026, 11, 29, 2, 48)  # 28/11 23:48 em Sao Paulo
    monkeypatch.setattr(scheduler, "utcnow", lambda: now)
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        acc.slots, acc.daily_limit = ["16:00", "18:00", "20:00", "22:00"], 4
        clips = [db.get(Clip, world["clip"])] + [_clone_clip(db, world, f"hash-{i}") for i in range(3)]
        ids = []
        for clip, hora in zip(clips, (16, 18, 20, 22)):
            pub = create_publication(db, clip, platform="youtube", account=acc,
                                     when=to_utc(datetime(2026, 11, 29, 9, 0), acc.timezone))
            pub.scheduled_at = to_utc(datetime(2026, 11, 28, hora, 0), acc.timezone)
            ids.append(pub.id)
        # amanha ja tem uma postagem as 16:00
        tomorrow = create_publication(db, _clone_clip(db, world, "hash-x"), platform="youtube", account=acc,
                                      when=to_utc(datetime(2026, 11, 29, 16, 0), acc.timezone))
        tomorrow_id = tomorrow.id
    out = tick()
    assert out["queued"] == 1 and out["rescheduled"] == 3
    with session_scope() as db:
        pubs = [db.get(Publication, i) for i in ids]
        assert pubs[0].status == "queued"
        assert all(p.status == "scheduled" for p in pubs[1:])
        local = [to_local(p.scheduled_at, "America/Sao_Paulo") for p in pubs[1:]]
        assert [f"{t:%d/%m %H:%M}" for t in local] == ["29/11 18:00", "29/11 20:00", "29/11 22:00"]
        assert db.get(Publication, tomorrow_id).scheduled_at == to_utc(datetime(2026, 11, 29, 16, 0), "America/Sao_Paulo")
        note = db.scalars(select(Notification).where(Notification.dedupe_key.like("catch-up:%"))).one()
        assert "4 postagens" in note.body and "29/11 18:00" in note.body
    assert tick()["queued"] == 0  # na rodada seguinte nada mais sai antes da hora


def test_paused_automation_publishes_nothing(world, monkeypatch):
    monkeypatch.setattr(youtube, "publish", lambda *a, **k: pytest.fail("não deveria publicar"))
    pub_id = _due_publication(world)
    with session_scope() as db:
        scheduler.set_setting(db, "automation_paused", True)
    assert tick()["queued"] == 0
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "scheduled"
        assert autopilot_schedule(db, db.get(Clip, world["clip"])) == []


def test_unapproved_clip_is_not_published(world, monkeypatch):
    monkeypatch.setattr(youtube, "publish", lambda *a, **k: pytest.fail("não deveria publicar"))
    _due_publication(world)
    with session_scope() as db:
        db.get(Clip, world["clip"]).approval = "pending"
    assert tick()["queued"] == 0


# ----------------------------------------------------------------------------- novo render do mesmo corte
def _rerender(world, new_hash: str = "hash-b") -> None:
    """Um novo render troca o arquivo e o hash do conteudo, que faz parte da chave de duplicidade."""
    with session_scope() as db:
        db.get(Clip, world["clip"]).content_hash = new_hash


def test_rerendered_clip_already_published_is_not_scheduled_again(world):
    with session_scope() as db:
        acc = db.get(Account, world["account"])
        acc.daily_limit, acc.min_interval_minutes = 10, 0
        pub = create_publication(db, db.get(Clip, world["clip"]), platform="youtube", account=acc, when=None)
        pub.status, pub.published_at, pub.external_id = "published", utcnow(), "VID1"
        published_at = pub.published_at
    _rerender(world)
    with session_scope() as db:
        clip, acc = db.get(Clip, world["clip"]), db.get(Account, world["account"])
        assert autopilot_schedule(db, clip) == []  # o modo automatico nao publica o mesmo corte de novo
        assert any("menos de 7 dias" in n.body for n in db.scalars(select(Notification)).all())
        with pytest.raises(ScheduleError, match="menos de 7 dias"):
            create_publication(db, clip, platform="youtube", account=acc, when=published_at + timedelta(days=2))
        assert len(db.scalars(select(Publication)).all()) == 1
        # passado o intervalo entre variacoes, a versao nova pode ser agendada como qualquer variacao
        later = create_publication(db, clip, platform="youtube", account=acc, when=published_at + timedelta(days=8))
        assert later.status == "scheduled"


def test_rerender_with_failed_publication_keeps_a_single_upload(world, logged, monkeypatch):
    uploads = []

    def fake_publish(token, req, state, save_state, progress, http):
        uploads.append(req.video_path)
        return PublishResult(status="published", external_id="VID1", url="https://www.youtube.com/shorts/VID1",
                             state={"video_id": "VID1"})

    monkeypatch.setattr(youtube, "publish", fake_publish)
    pub_id = _due_publication(world)
    for status in ("failed", "needs_action", "pending_approval", "scheduled"):
        with session_scope() as db:
            db.get(Publication, pub_id).status = status
        _rerender(world, f"hash-{status}")
        with session_scope() as db:
            clip, acc = db.get(Clip, world["clip"]), db.get(Account, world["account"])
            assert autopilot_schedule(db, clip) == []
            with pytest.raises(ScheduleError, match="em aberto"):
                create_publication(db, clip, platform="youtube", account=acc, when=None)
            assert len(db.scalars(select(Publication)).all()) == 1
    with session_scope() as db:
        db.get(Publication, pub_id).status = "failed"
    assert logged.post(f"/api/publications/{pub_id}/retry").status_code == 200  # "Tentar de novo"
    assert publish_results() == ["succeeded"]
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "published"
    assert len(uploads) == 1  # um unico envio do arquivo


# ----------------------------------------------------------------------------- tarefa de envio interrompida
def _publishing_job(world, monkeypatch, fake_publish) -> tuple[int, int]:
    monkeypatch.setattr(youtube, "publish", fake_publish)
    pub_id = _due_publication(world)
    assert tick()["queued"] == 1
    with session_scope() as db:
        return pub_id, db.scalars(select(Job).where(Job.type == "publication.publish")).one().id


def _assert_stopped_and_retryable(logged, pub_id: int, text: str) -> None:
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "failed" and text in pub.last_error and not pub.published_at  # nunca "publicado"
        assert any("não concluída" in n.title for n in db.scalars(select(Notification)).all())
    assert logged.post(f"/api/publications/{pub_id}/retry").status_code == 200  # as acoes voltam a funcionar


def test_cancelling_a_running_publish_job_releases_the_publication(world, logged, monkeypatch):
    import time

    uploads, job = [], {}

    def fake_publish(token, req, state, save_state, progress, http):
        if state.get("video_id"):  # envio ja confirmado numa tentativa anterior: so conclui
            return PublishResult(status="published", external_id=state["video_id"], state=dict(state))
        uploads.append(1)
        save_state({"video_id": "VID1"})
        assert logged.post(f"/api/jobs/{job['id']}/cancel").status_code == 200  # "Cancelar" na lista de tarefas
        time.sleep(1.1)  # o progresso e gravado no maximo 1x por segundo; e ali que o cancelamento aparece
        progress(1.0, "Envio concluído")
        raise AssertionError("o cancelamento deveria ter interrompido a tarefa")

    pub_id, job["id"] = _publishing_job(world, monkeypatch, fake_publish)
    assert publish_results() == ["cancelled"]
    with session_scope() as db:
        assert db.get(Publication, pub_id).remote_state == {"video_id": "VID1"}  # guardado para retomar
    _assert_stopped_and_retryable(logged, pub_id, "interrompido")
    assert publish_results() == ["succeeded"]
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "published" and pub.external_id == "VID1"
    assert len(uploads) == 1  # a nova tentativa retomou o mesmo envio, sem duplicar


def test_unexpected_error_on_last_attempt_does_not_leave_publication_publishing(world, logged, monkeypatch):
    def broken(token, req, state, save_state, progress, http):
        raise ValueError("resposta inesperada")

    pub_id, job_id = _publishing_job(world, monkeypatch, broken)
    for _ in range(4):  # max_attempts da tarefa de publicacao
        run_queue()
        with session_scope() as db:
            db.get(Job, job_id).run_after = utcnow() - timedelta(seconds=1)
    with session_scope() as db:
        assert db.get(Job, job_id).status == "failed"
    _assert_stopped_and_retryable(logged, pub_id, "resposta inesperada")


def test_publish_job_killed_on_last_attempt_does_not_leave_publication_publishing(world, logged, monkeypatch):
    from clipador.jobs import queue

    pub_id, job_id = _publishing_job(world, monkeypatch, lambda *a, **k: pytest.fail("não deveria publicar"))
    assert queue.claim("morto", ("light",)) == job_id
    with session_scope() as db:  # o programa foi encerrado no meio do envio, na ultima tentativa
        job = db.get(Job, job_id)
        job.attempts, job.heartbeat_at = job.max_attempts, utcnow() - timedelta(minutes=10)
        db.get(Publication, pub_id).status = "publishing"
    assert tick()["recovered"] == 1
    with session_scope() as db:
        assert db.get(Job, job_id).status == "failed"
    _assert_stopped_and_retryable(logged, pub_id, "interrompida")


def test_cancel_render_leaves_queued_publication_alone(world, logged, monkeypatch):
    from clipador.jobs import queue

    pub_id, job_id = _publishing_job(world, monkeypatch, lambda *a, **k: pytest.fail("não deveria publicar"))
    assert logged.post(f"/api/clips/{world['clip']}/cancel").json() == {"cancelled_jobs": 0}  # "Cancelar render"
    with session_scope() as db:
        assert db.get(Job, job_id).status == "queued" and db.get(Publication, pub_id).status == "queued"
        # quem cancela a tarefa ainda na fila devolve a publicacao ao agendador, em vez de deixa-la presa
        queue.request_cancel(db, db.get(Job, job_id))
    with session_scope() as db:
        assert db.get(Job, job_id).status == "cancelled" and db.get(Publication, pub_id).status == "scheduled"
        assert not db.scalars(select(Notification)).all()
    assert tick()["queued"] == 1


def test_approving_schedules_and_the_clip_shows_when_it_goes_live_and_when_it_posted(world, logged, monkeypatch):
    """Aprovar agenda nas contas com postagem automatica; o corte mostra quando vai ao ar e, depois, quando postou."""
    monkeypatch.setattr(scheduler, "publish_delay_hours", lambda db, clip: 0.0)
    with session_scope() as db:
        c = db.get(Clip, world["clip"])
        c.approval, c.render_hash = "pending", "render-ok"
    r = logged.post(f"/api/clips/{world['clip']}/approve")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scheduled"] == 1 and body["auto_accounts"] is True
    [p] = body["posting"]
    assert p["platform"] == "youtube" and p["status"] == "scheduled" and p["at"] and p["account"] == "Meu canal"

    def fake_publish(token, req, state, save_state, progress, http):
        return PublishResult(status="published", external_id="VID9", url="https://www.youtube.com/shorts/VID9")

    monkeypatch.setattr(youtube, "publish", fake_publish)
    with session_scope() as db:
        db.get(Publication, p["id"]).scheduled_at = utcnow() - timedelta(minutes=1)
    assert tick()["queued"] == 1
    assert publish_results() == ["succeeded"]
    listed = {c["id"]: c for c in logged.get(f"/api/clips?video_id={world['video']}").json()}
    [done] = listed[world["clip"]]["posting"]
    assert done["status"] == "published" and done["url"].endswith("VID9") and done["at"]
    assert logged.get(f"/api/clips/{world['clip']}").json()["posting"][0]["status"] == "published"


def test_approving_without_connected_accounts_says_so(world, logged):
    with session_scope() as db:
        db.get(Account, world["account"]).auto_publish = False
        c = db.get(Clip, world["clip"])
        c.approval, c.render_hash = "pending", "render-ok"
    body = logged.post(f"/api/clips/{world['clip']}/approve").json()
    assert body["scheduled"] == 0 and body["auto_accounts"] is False and body["posting"] == []


def test_new_connected_account_posts_automatically_by_default():
    from clipador.api.publishing import _upsert_account

    with session_scope() as db:
        acc = _upsert_account(db, "youtube", "UCnovo", "novo", "Canal novo", {"access_token": "t"}, "upload")
        db.flush()
        assert acc.auto_publish is True and acc.status == "connected"


# ----------------------------------------------------------------------------- saude das contas
def _run_account_check() -> None:
    from clipador.jobs.queue import enqueue

    with session_scope() as db:
        enqueue(db, "accounts.check", {}, dedupe_key="accounts.check")
    run_queue()


def test_account_problem_pauses_publication_and_resumes_when_account_is_fixed(world, monkeypatch):
    """Conta bloqueada (ex.: Meta pedindo confirmacao): a publicacao para, e volta sozinha quando a conta passa."""
    def blocked(token, req, state, save_state, progress, http):
        raise PublishError("A Meta bloqueou o acesso do Clipador a esta conta.", needs_action=True, account=True)

    monkeypatch.setattr(youtube, "publish", blocked)
    # enquanto o bloqueio dura, a conferencia da conta tambem falha
    monkeypatch.setattr(youtube, "check", lambda token, http: (_ for _ in ()).throw(
        PublishError("A Meta bloqueou o acesso do Clipador a esta conta.", needs_action=True, account=True)))
    pub_id = _due_publication(world)
    tick()
    run_queue()
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "needs_action" and pub.remote_state.get("account_issue")
        assert db.get(Account, world["account"]).status == "connected"  # nao pede reconexao a toa
        assert any("Conta com problema" in n.title for n in db.scalars(select(Notification)).all())

    # a conta foi liberada: a conferencia passa e a publicacao volta para a fila sozinha
    monkeypatch.setattr(youtube, "publish", lambda token, req, state, save_state, progress, http: PublishResult(
        status="published", external_id="VID9", url="https://www.youtube.com/shorts/VID9"))
    monkeypatch.setattr(youtube, "check", lambda token, http: [])
    _run_account_check()
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        assert pub.status == "scheduled" and not pub.last_error and "account_issue" not in pub.remote_state
        assert any("Conta de volta" in n.title for n in db.scalars(select(Notification)).all())
    tick()
    run_queue()
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "published"


def test_account_check_warns_before_failure_and_marks_expired_on_auth(world, monkeypatch):
    monkeypatch.setattr(youtube, "check", lambda token, http: ["A autorização do YouTube vence em cerca de 5 h."])
    _run_account_check()
    with session_scope() as db:
        assert any("Reconecte em breve" in n.title for n in db.scalars(select(Notification)).all())
        assert db.get(Account, world["account"]).status == "connected"

    def revoked(token, http):
        raise PublishError("Token do YouTube inválido. Reconecte a conta.", needs_action=True, auth=True)

    monkeypatch.setattr(youtube, "check", revoked)
    _run_account_check()
    with session_scope() as db:
        assert db.get(Account, world["account"]).status == "expired"


def test_tiktok_inbox_notice_carries_the_caption_to_paste(world, monkeypatch):
    from clipador.publish import tiktok as tt

    with session_scope() as db:
        acc = Account(platform="tiktok", external_id="TT1", username="tt", label="TT",
                      token_enc=encrypt_json({"access_token": "a", "refresh_token": "r", "expires_at": 9e12}),
                      slots=["12:00"], weekdays=[0, 1, 2, 3, 4, 5, 6], auto_publish=True,
                      options={"tiktok_mode": "inbox"})
        db.add(acc)
        db.flush()
        pub = create_publication(db, db.get(Clip, world["clip"]), platform="tiktok", account=acc, when=None)
        pub.scheduled_at = utcnow() - timedelta(minutes=1)
        pub_id = pub.id
    monkeypatch.setattr(tt, "publish", lambda token, req, state, save_state, progress, http: PublishResult(
        status="sent_to_inbox", external_id="P1", detail="Vídeo enviado para a caixa de entrada.",
        state={"publish_id": "P1", "caption": "Legenda pronta #gta6"}))
    tick()
    run_queue()
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "sent_to_inbox"
        notes = [n for n in db.scalars(select(Notification)).all() if "TikTok" in n.title]
        assert notes and "Legenda pronta #gta6" in notes[-1].body
