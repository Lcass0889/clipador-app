"""Correções da revisão da gravação ao vivo v2 (lado do motor): id de gravação que nunca se repete (M1), "Liberar
espaço" decidido pelas tarefas ativas (M2, M3), reenvio de marca juntada (M4), sugestão aceita depois que a parte
já cortou o lance (M5), chat que não cai com o banco ocupado (M7) e posse recalculada ao remontar (M8)."""

from __future__ import annotations

import asyncio

from sqlalchemy import select

from tests.test_gravacao_live import _age, _new_live, _raw_segment, _run_live_jobs
from tests.test_gravacao_motor_v2 import _open, _row, _set


def _close_and_run(client, sid: int, seconds: float) -> int:
    from clipador import live as live_mod

    raw = live_mod.session_dir(sid) / "seg-0000.mkv"
    _raw_segment(raw, seconds)
    client.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": raw.name, "start": 0, "state": "open"})
    client.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": raw.name, "start": 0, "state": "closed",
                                                    "final": True, "duration": seconds})
    _age(raw)
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    return client.get(f"/api/lives/{sid}").json()["segments"][0]["video_id"]


# ----------------------------------------------------------------------------- M1
def test_gravacao_excluida_nunca_empresta_o_id_nem_o_video(logged):
    from clipador import storage
    from clipador.db import session_scope
    from clipador.models import Video

    a = _new_live(logged)
    sid_a, pid = a["id"], a["project_id"]
    va = _close_and_run(logged, sid_a, 6)
    part_a = storage.video_dir(va) / "parte-0001.mkv"
    size_a = part_a.stat().st_size
    logged.post(f"/api/lives/{sid_a}/marks", json={"t": 3})  # tarefa da gravação ainda na fila
    logged.post(f"/api/lives/{sid_a}/stop", json={"elapsed": 6})
    assert logged.delete(f"/api/lives/{sid_a}").status_code == 200
    from tests.test_gravacao_motor_v2 import _jobs

    assert [j.status for j in _jobs("live.mark")] == ["cancelled"]
    with session_scope() as db:
        lv = db.get(Video, va).summary["live"]
    assert lv["session_id"] == 0 and lv["deleted_session"] == sid_a  # o vídeo fica na biblioteca, desligado

    body = {"project_id": pid, "title": "Live B", "segment_seconds": 600, "rights_confirmed": True}
    b = logged.post("/api/lives", json=body).json()
    assert b["id"] > sid_a and b["videos"] == []
    vb = _close_and_run(logged, b["id"], 9)
    assert vb != va and part_a.stat().st_size == size_a  # a fonte dos cortes da live A não foi tocada
    # a reserva vale também depois de reiniciar (o maior id usado fica guardado) e com a tabela vazia
    logged.post(f"/api/lives/{b['id']}/stop", json={"elapsed": 9})
    assert logged.delete(f"/api/lives/{b['id']}").status_code == 200
    c = logged.post("/api/lives", json=body).json()
    assert c["id"] > b["id"]


def test_excluir_gravacao_antiga_leva_a_parte_para_a_pasta_do_video(logged):
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import Video

    sid = _new_live(logged)["id"]
    folder = live_mod.session_dir(sid)
    old_part = _raw_segment(folder / "parte-0001.mkv", 3)  # layout antigo: a parte morava na pasta da gravação
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 3})
    with session_scope() as db:
        v = Video(project_id=_row(sid).project_id, title="parte antiga", source_type="live", path=str(old_part),
                  status="ready", summary={"live": {"session_id": sid, "kind": "segment", "index": 0, "offset": 0}})
        db.add(v)
        db.flush()
        vid = v.id
    assert logged.delete(f"/api/lives/{sid}").status_code == 200
    with session_scope() as db:
        path = db.get(Video, vid).path
    assert not folder.exists() and path != str(old_part) and live_mod.Path(path).is_file()


# ----------------------------------------------------------------------------- M2 e M3
def test_marca_done_antiga_nao_bloqueia_liberar_espaco(logged):
    sid = _new_live(logged)["id"]
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 100})
    _set(sid, marks=[{"n": 1, "t": 50.0, "at": "", "status": "done", "video_id": 999, "error": ""}])
    assert logged.get(f"/api/lives/{sid}").json()["pending"] == 0
    assert logged.delete(f"/api/lives/{sid}/files").status_code == 200


def test_tarefa_de_recorte_cancelada_nao_prende_a_marca(logged):
    from clipador.db import session_scope
    from clipador.jobs.queue import request_cancel
    from clipador.models import Job

    sid = _new_live(logged)["id"]
    logged.post(f"/api/lives/{sid}/marks", json={"t": 30})
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 40})
    assert logged.delete(f"/api/lives/{sid}/files").status_code == 409  # ainda vai recortar
    with session_scope() as db:  # o usuário cancela pela tela de tarefas
        request_cancel(db, db.scalars(select(Job).where(Job.type == "live.mark")).one())
    mark = logged.get(f"/api/lives/{sid}").json()["marks"][0]
    assert mark["status"] == "failed" and "cancelado" in mark["error"]
    assert logged.get(f"/api/lives/{sid}").json()["pending"] == 0
    assert logged.delete(f"/api/lives/{sid}/files").status_code == 200


def test_tarefa_do_trecho_cancelada_fecha_o_trecho(logged):
    from clipador.jobs.queue import JobContext, _notify_hook

    sid = _new_live(logged)["id"]
    raw = _open(logged, sid, 0, 0)
    raw.write_bytes(b"x")
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": raw.name, "start": 0, "state": "closed"})
    _notify_hook(JobContext(1, "live.segment", {"session_id": sid, "index": 0}, 1, 3), "cancelled", "")
    seg = logged.get(f"/api/lives/{sid}").json()["segments"][0]
    assert seg["state"] == "closed" and seg["error"] == "Remontagem cancelada."


def test_render_cancelado_do_corte_do_momento_nao_prende_a_marca():
    from clipador import pipeline
    from clipador.db import session_scope
    from clipador.jobs.queue import JobContext, enqueue, request_cancel
    from clipador.models import Clip, Job, LiveSession, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        row = LiveSession(project_id=p.id, title="L", marks=[])
        db.add(row)
        db.flush()
        v = Video(project_id=p.id, title="m", source_type="live", status="processing",
                  summary={"live": {"session_id": row.id, "kind": "mark", "mark": 1, "offset": 0, "marks": [60]}})
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=p.id, start=10.0, end=40.0, status="candidate")
        db.add(c)
        db.flush()
        row.marks = [{"n": 1, "t": 60.0, "status": "extracted", "video_id": v.id}]
        sid, vid, cid = row.id, v.id, c.id
        job = enqueue(db, "clip.render", {"clip_id": cid}, video_id=vid, clip_id=cid)
        jid = job.id
    with session_scope() as db:
        request_cancel(db, db.get(Job, jid))  # o usuário cancela o render
    assert _row(sid).marks[0]["status"] == "clip_ready"  # o corte está na lista; pode renderizar depois
    # corte excluído antes do render: a marca vira "cancelled" e a parte não refaz o lance
    _set(sid, marks=[{"n": 1, "t": 60.0, "status": "extracted", "video_id": vid}])
    with session_scope() as db:
        db.delete(db.get(Clip, cid))
    pipeline._failure_hook(JobContext(jid, "clip.render", {"clip_id": cid}, 1, 3), "cancelled", "", False)
    assert _row(sid).marks[0]["status"] == "cancelled"


# ----------------------------------------------------------------------------- M4
def test_reenvio_de_marca_juntada_continua_juntada(logged):
    sid = _new_live(logged)["id"]
    logged.post(f"/api/lives/{sid}/marks", json={"t": 100, "client_id": "a"})
    first = logged.post(f"/api/lives/{sid}/marks", json={"t": 130, "client_id": "b"}).json()
    again = logged.post(f"/api/lives/{sid}/marks", json={"t": 130, "client_id": "b"}).json()
    assert first["merged"] is True and first["duplicate"] is False
    assert again["merged"] is True and again["duplicate"] is True and again["mark"]["n"] == 1
    plain = logged.post(f"/api/lives/{sid}/marks", json={"t": 100, "client_id": "a"}).json()
    assert plain["merged"] is False and plain["duplicate"] is True


# ----------------------------------------------------------------------------- M5
def test_video_de_marca_nao_repete_lance_que_a_parte_ja_cortou():
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import Clip, LiveSession, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        row = LiveSession(project_id=p.id, title="L", marks=[])
        db.add(row)
        db.flush()
        part = Video(project_id=p.id, title="parte 2", source_type="live", status="ready",
                     summary={"live": {"session_id": row.id, "kind": "segment", "index": 1, "offset": 600.0,
                                       "own_from": 45.0, "own_to": 645.0}})
        db.add(part)
        db.flush()
        db.add_all([Clip(video_id=part.id, project_id=p.id, start=100.0, end=140.0, status="rendered"),
                    Clip(video_id=part.id, project_id=p.id, start=300.0, end=330.0, approval="rejected")])
        row.marks = [{"n": 1, "t": 730.0, "status": "waiting", "source": "chat"}]
        sid = row.id
    summary = {"live": {"session_id": sid, "kind": "mark", "mark": 1, "offset": 670.0, "marks": [60.0]}}
    ctx = live_mod.select_context(summary, 80.0, {})
    assert ctx["exclude"] == [(30.0, 70.0)]  # só o corte não rejeitado da parte, em tempo do vídeo da marca


# ----------------------------------------------------------------------------- M7
def test_falha_ao_gravar_o_estado_nao_derruba_o_chat():
    from clipador.livechat.twitch import TwitchChat

    def broken(status: str, error: str) -> None:
        raise RuntimeError("database is locked")

    chat = TwitchChat("canal", url="ws://127.0.0.1:9", on_message=lambda m: None, on_status=broken)
    asyncio.run(chat._emit("connecting"))  # não lança


# ----------------------------------------------------------------------------- M8
def test_trecho_fechado_pelo_backend_deixa_de_ser_o_ultimo(logged):
    from clipador.db import session_scope
    from clipador.models import Video

    sid = _new_live(logged)["id"]
    raw = _open(logged, sid, 0, 0, 8)
    # a verificação de órfãs fechou o trecho como o último da live, mas o programa seguiu gravando
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": raw.name, "start": 0, "state": "closed", "final": True, "duration": 8})
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    vid = logged.get(f"/api/lives/{sid}").json()["segments"][0]["video_id"]
    with session_scope() as db:
        assert db.get(Video, vid).summary["live"]["own_to"] is None
    _raw_segment(raw, 14)
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": raw.name, "start": 0, "state": "closed", "final": False, "duration": 14})
    assert _row(sid).segments[0]["final"] is False
    _run_live_jobs()
    with session_scope() as db:
        lv = db.get(Video, vid).summary["live"]
    half = _row(sid).overlap_seconds / 2  # dona só até a metade da sobreposição: a seguinte cuida do resto
    assert lv["own_to"] == 600 + half


# ----------------------------------------------------------------------------- P3 (conferência do motor)
def test_sugestao_aceita_depois_de_liberar_espaco_sai_da_parte(logged):
    """"Liberar espaço" só apaga os brutos seg-*: a parte remontada mora na pasta do vídeo, e uma sugestão do chat
    aceita depois disso é recortada dela."""
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import LiveSession
    from tests.test_gravacao_live import _finish_video_jobs

    sid = _new_live(logged)["id"]
    with session_scope() as db:
        got = live_mod.add_mark(db, db.get(LiveSession, sid), 15.0, source="chat", status="suggested", score=4.0)
    n = got["mark"]["n"]
    _close_and_run(logged, sid, 30)
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 30})
    _finish_video_jobs()
    raw = live_mod.session_dir(sid) / "seg-0000.mkv"
    _raw_segment(raw, 1)  # o bruto ainda na pasta (ex.: estava em uso quando a parte ficou pronta)
    assert logged.delete(f"/api/lives/{sid}/files").status_code == 200 and not raw.exists()
    assert logged.post(f"/api/lives/{sid}/marks/{n}/accept").status_code == 200
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    mark = logged.get(f"/api/lives/{sid}").json()["marks"][0]
    assert mark["status"] == "extracted" and mark["video_id"]
