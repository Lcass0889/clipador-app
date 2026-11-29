"""Gravação ao vivo v2, lado do motor (docs/gravacao-contrato-v2.md): sessão que sobrevive a um reinício do backend,
marcas idempotentes e juntadas, pré/pós e rótulo por marca, desfazer, sugestões do chat, posse das marcas entre
partes, cortes da live e os pequenos de baixo risco (L17, L18, L19)."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from tests.test_gravacao_live import _age, _new_live, _raw_segment, _run_live_jobs, _silent_for


def _open(client, sid: int, index: int, start: float, seconds: float | None = None) -> Path:
    from clipador import live as live_mod

    path = live_mod.session_dir(sid) / f"seg-{index:04d}.mkv"
    if seconds is not None:
        _raw_segment(path, seconds)
    r = client.post(f"/api/lives/{sid}/segments",
                    json={"index": index, "file": path.name, "start": start, "state": "open"})
    assert r.status_code == 200, r.text
    return path


def _row(sid: int):
    from clipador.db import session_scope
    from clipador.models import LiveSession

    with session_scope() as db:
        row = db.get(LiveSession, sid)
        db.expunge(row)
        return row


def _jobs(job_type: str) -> list:
    from clipador.db import session_scope
    from clipador.models import Job

    with session_scope() as db:
        rows = db.scalars(select(Job).where(Job.type == job_type).order_by(Job.id)).all()
        for j in rows:
            db.expunge(j)
        return rows


# ----------------------------------------------------------------------------- C1: reinício do backend
def test_reinicio_do_backend_deixa_a_sessao_orfa_e_a_marca_a_traz_de_volta(logged):
    from clipador import live as live_mod

    live = _new_live(logged)
    sid = live["id"]
    _open(logged, sid, 0, 0, 90)
    assert live_mod.recover_interrupted() == 1
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["status"] == "orphan" and got["segments"][0]["state"] == "open"  # nada foi fechado
    assert [j.run_after > j.created_at for j in _jobs("live.orphan_check")] == [True]
    # o programa continuou gravando: a próxima marca é aceita e a sessão volta a gravar
    r = logged.post(f"/api/lives/{sid}/marks", json={"t": 65})
    assert r.status_code == 200, r.text
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["status"] == "recording" and got["last_seen_at"] and got["segments"][0]["state"] == "open"
    # a verificação de 1 min depois não interrompe uma sessão que deu sinal
    _silent_for(sid, 0)
    assert _run_live_jobs(("live.orphan_check",)) == [("live.orphan_check", "succeeded")]
    assert logged.get(f"/api/lives/{sid}").json()["status"] == "recording"


def test_verificacao_de_orfas_espera_o_programa_ter_tempo_de_dar_sinal(logged):
    from clipador import live as live_mod

    sid = _new_live(logged)["id"]
    live_mod.recover_interrupted()  # backend acabou de subir
    assert _run_live_jobs(("live.orphan_check",))[0] == ("live.orphan_check", "queued")  # tenta de novo depois
    assert logged.get(f"/api/lives/{sid}").json()["status"] == "orphan"


def test_heartbeat_traz_a_orfa_de_volta_e_guarda_o_relogio(logged):
    from clipador import live as live_mod
    from clipador.db import utcnow

    sid = _new_live(logged)["id"]
    live_mod.recover_interrupted()
    before = utcnow()
    assert logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 120}).json() == {"status": "recording"}
    row = _row(sid)
    assert row.status == "recording" and row.elapsed == 120
    anchor = row.clock_anchor
    assert abs((before - timedelta(seconds=120) - anchor).total_seconds()) < 2
    # uma estimativa mais atrasada (pedido que demorou a chegar) não troca a âncora
    logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 100})
    assert _row(sid).clock_anchor == anchor
    # parada há pouco: o heartbeat só informa; parada há mais de 12 h: 409
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 130})
    assert logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 140}).json() == {"status": "stopped"}
    _set(sid, ended_at=utcnow() - timedelta(hours=13))
    assert logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 140}).status_code == 409


def _set(sid: int, **values) -> None:
    from clipador.db import session_scope
    from clipador.models import LiveSession

    with session_scope() as db:
        row = db.get(LiveSession, sid)
        for k, v in values.items():
            setattr(row, k, v)


def test_continuar_gravacao_interrompida(logged):
    from clipador import live as live_mod
    from clipador.db import utcnow

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 6)
    _open(logged, sid, 1, 600, 6)
    logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 606})
    live_mod.recover_interrupted()
    # retomada direto da órfã: os trechos abertos são da execução que caiu e seguem para o pipeline
    r = logged.post(f"/api/lives/{sid}/resume", json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "recording" and out["next_index"] == 2 and out["offset"] >= 606
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["status"] == "recording" and [s["state"] for s in got["segments"]] == ["processing", "processing"]
    # interrompida há pouco também continua; encerrada ou de mais de 12 h, não
    _set(sid, status="interrupted", ended_at=utcnow())
    assert logged.post(f"/api/lives/{sid}/resume", json={}).json()["next_index"] == 2
    _set(sid, status="interrupted", ended_at=utcnow() - timedelta(hours=13))
    assert logged.post(f"/api/lives/{sid}/resume", json={}).status_code == 409
    _set(sid, status="stopped", ended_at=utcnow())
    assert logged.post(f"/api/lives/{sid}/resume", json={}).status_code == 409


def test_primeiro_trecho_depois_de_um_buraco_e_dono_desde_o_comeco():
    from clipador.live import ownership
    from clipador.models import LiveSession

    row = LiveSession(segment_seconds=600, overlap_seconds=120, segments=[
        {"index": 0, "start": 0.0, "duration": 720.0, "state": "closed"},
        {"index": 1, "start": 600.0, "duration": 300.0, "state": "closed"},  # caiu aqui
        {"index": 2, "start": 1500.0, "duration": 0.0, "state": "open"}])  # retomada 10 min depois
    assert ownership(row, 1, False, 600.0) == (60.0, 660.0)  # normal: o vizinho cobre a sobreposição
    assert ownership(row, 2, True, 1500.0) == (0.0, None)  # depois do buraco ninguém cobre o começo


def test_bruto_que_ainda_cresce_nao_e_apagado(logged):
    from clipador import live as live_mod

    sid = _new_live(logged)["id"]
    raw = _open(logged, sid, 0, 0, 12)
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": raw.name, "start": 0, "state": "closed", "final": True, "duration": 12})
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    assert raw.is_file()  # escrito agora há pouco: pode ser que o programa ainda esteja gravando nele
    cleanup = _jobs("live.raw_cleanup")
    assert len(cleanup) == 1 and cleanup[0].payload["file"] == raw.name
    assert _run_live_jobs(("live.raw_cleanup",)) == [("live.raw_cleanup", "succeeded")]
    assert raw.is_file()  # ainda recente: fica
    from clipador.db import session_scope
    from clipador.jobs import queue

    with session_scope() as db:
        jid = queue.enqueue(db, "live.raw_cleanup", dict(cleanup[0].payload), dedupe_key="outra").id
    _age(raw)
    queue.run_job(jid)
    assert not raw.exists() and live_mod.raw_bytes(sid) == 0


def test_fechamento_com_duracao_maior_remonta_a_parte_de_novo(logged):
    from clipador import storage
    from clipador.db import session_scope
    from clipador.media.ffmpeg import probe
    from clipador.models import Job, Video

    sid = _new_live(logged)["id"]
    raw = _open(logged, sid, 0, 0, 12)
    # o backend fechou o trecho com o que havia (ex.: a verificação de órfãs), mas o programa seguiu gravando
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": raw.name, "start": 0, "state": "closed", "final": True, "duration": 12})
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    seg = logged.get(f"/api/lives/{sid}").json()["segments"][0]
    vid = seg["video_id"]
    (storage.video_dir(vid) / "transcript.json").write_text("{}", encoding="utf-8")  # feita com a parte curta
    _raw_segment(raw, 20)
    r = logged.post(f"/api/lives/{sid}/segments",
                    json={"index": 0, "file": raw.name, "start": 0, "state": "closed", "final": True, "duration": 20})
    assert r.json()["queued"] is True
    # primeiro cancela o processamento da parte curta, depois remonta
    assert _run_live_jobs() == [("live.segment", "queued"), ("live.segment", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["segments"][0]["state"] == "closed" and 19.5 < got["segments"][0]["duration"] < 20.5
    assert len(got["videos"]) == 1 and got["videos"][0]["id"] == vid
    with session_scope() as db:
        v = db.get(Video, vid)
        assert 19.5 < probe(v.path).duration < 20.5 and v.status == "processing"
        ingest = db.scalars(select(Job).where(Job.video_id == vid, Job.type == "video.ingest")).all()
    assert sorted(j.status for j in ingest) == ["cancelled", "queued"]
    assert not (storage.video_dir(vid) / "transcript.json").exists()
    # o mesmo fechamento de novo não faz nada
    assert logged.post(f"/api/lives/{sid}/segments", json={
        "index": 0, "file": raw.name, "start": 0, "state": "closed", "duration": 20}).json()["queued"] is False


def test_ouvintes_da_sessao_sao_avisados(logged):
    from clipador import live as live_mod

    seen: list[tuple[str, int]] = []
    started = lambda sid: seen.append(("started", sid))  # noqa: E731
    ended = lambda sid: seen.append(("ended", sid))  # noqa: E731
    live_mod.SESSION_LISTENERS["started"].append(started)
    live_mod.SESSION_LISTENERS["ended"].append(ended)
    try:
        sid = _new_live(logged, chat_channel="https://www.twitch.tv/Gaules", chat_enabled=True)["id"]
        live_mod.recover_interrupted()
        logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 5})  # de volta de "orphan"
        logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 10})  # já gravando: nada
        logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 12})
        logged.delete(f"/api/lives/{sid}")
    finally:
        live_mod.SESSION_LISTENERS["started"].remove(started)
        live_mod.SESSION_LISTENERS["ended"].remove(ended)
    assert seen == [("started", sid), ("started", sid), ("ended", sid), ("ended", sid)]


def test_canal_do_chat_fica_na_sessao(logged):
    live = _new_live(logged, chat_channel="#Gaules", chat_enabled=True)
    assert live["chat"] == {"platform": "twitch", "channel": "gaules", "enabled": True, "status": "off",
                            "messages": 0, "suggestions": 0, "error": ""}
    assert _new_live(logged)["chat"] is None
    pid = live["project_id"]
    r = logged.post("/api/lives", json={"project_id": pid, "title": "x", "rights_confirmed": True,
                                         "chat_channel": "canal com espaço"})
    assert r.status_code == 400 and "Twitch" in r.json()["detail"]


# ----------------------------------------------------------------------------- C2: marca idempotente
def test_mesmo_client_id_devolve_a_mesma_marca(logged):
    sid = _new_live(logged)["id"]
    body = {"t": 100, "client_id": "pc-1", "label": "clutch", "source": "tray"}
    first = logged.post(f"/api/lives/{sid}/marks", json=body).json()
    again = logged.post(f"/api/lives/{sid}/marks", json=body).json()
    assert first["duplicate"] is False and again == {"mark": first["mark"], "merged": False, "duplicate": True}
    assert first["mark"]["label"] == "clutch" and first["mark"]["source"] == "tray"
    # marca juntada a outra: o reenvio do id dela também é reconhecido
    joined = logged.post(f"/api/lives/{sid}/marks", json={"t": 120, "client_id": "pc-2"}).json()
    assert joined["merged"] is True
    assert logged.post(f"/api/lives/{sid}/marks", json={"t": 120, "client_id": "pc-2"}).json()["duplicate"] is True
    assert len(_jobs("live.mark")) == 1
    # depois de parar, o reenvio do diário local ainda é aceito; uma marca nova, não
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 130})
    assert logged.post(f"/api/lives/{sid}/marks", json=body).json()["duplicate"] is True
    assert logged.post(f"/api/lives/{sid}/marks", json={"t": 125, "client_id": "pc-3"}).status_code == 409
    assert len(logged.get(f"/api/lives/{sid}").json()["marks"]) == 1


def test_marca_antiga_done_e_lida_como_extracted(logged):
    sid = _new_live(logged)["id"]
    _set(sid, marks=[{"n": 1, "t": 30.0, "at": "", "status": "done", "video_id": None, "error": ""}])
    mark = logged.get(f"/api/lives/{sid}").json()["marks"][0]
    assert mark["status"] == "extracted" and (mark["before"], mark["after"], mark["label"]) == (60.0, 20.0, "")


# ----------------------------------------------------------------------------- C8: marcas próximas
def test_marcas_a_30_s_viram_um_unico_video_de_marca(logged):
    from clipador import live as live_mod

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 120)
    a = logged.post(f"/api/lives/{sid}/marks", json={"t": 70}).json()
    b = logged.post(f"/api/lives/{sid}/marks", json={"t": 100, "label": "rage"}).json()
    assert b["merged"] is True and b["mark"]["n"] == a["mark"]["n"] == 1 and b["mark"]["label"] == "rage"
    assert len(_jobs("live.mark")) == 1 and _jobs("live.mark")[0].priority == live_mod.PRIO_MARK
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    videos = [v for v in got["videos"] if v["kind"] == "mark"]
    assert len(videos) == 1
    from clipador.db import session_scope
    from clipador.models import Video

    with session_scope() as db:
        summary = db.get(Video, videos[0]["id"]).summary
    # recorte [70 - 60, 100 + 20] = [10, 120]: os dois instantes, a seleção pede um corte só
    assert summary["live"]["offset"] == 10.0 and summary["live"]["marks"] == [60.0, 90.0]
    ctx = live_mod.select_context(summary, 110.0, {})
    assert ctx["max_clips"] == 1 and ctx["label"] == "rage" and ctx["exclude"] == []


def test_marca_depois_de_outra_ja_recortada_nao_repete_o_trecho(logged):
    from clipador import live as live_mod

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 150)
    logged.post(f"/api/lives/{sid}/marks", json={"t": 70})
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    second = logged.post(f"/api/lives/{sid}/marks", json={"t": 110}).json()
    assert second["merged"] is False and second["mark"]["n"] == 2  # a primeira já foi recortada
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    from clipador.db import session_scope
    from clipador.models import Video

    vid = logged.get(f"/api/lives/{sid}").json()["marks"][1]["video_id"]
    with session_scope() as db:
        summary = db.get(Video, vid).summary
    ctx = live_mod.select_context(summary, 80.0, {})
    # recorte da 2ª: [50, 130]; o da 1ª, [10, 90], vira faixa excluída em tempo do vídeo da 2ª
    assert summary["live"]["offset"] == 50.0 and ctx["exclude"] == [(-40.0, 40.0)]


def test_juntar_nunca_passa_de_5_min_de_recorte(logged):
    sid = _new_live(logged)["id"]
    merged = [logged.post(f"/api/lives/{sid}/marks", json={"t": t}).json()["merged"]
              for t in (100, 150, 200, 250, 300, 350, 400)]
    # [100 - 60, 300 + 20] = 280 s cabe; com 350 passaria de 300 s: começa outra marca
    assert merged == [False, True, True, True, True, False, True]
    marks = logged.get(f"/api/lives/{sid}").json()["marks"]
    assert [m["ts"] for m in marks] == [[100.0, 150.0, 200.0, 250.0, 300.0], [350.0, 400.0]]


# ----------------------------------------------------------------------------- 1.3: pré/pós, rótulo, desfazer
def test_pre_e_pos_por_marca_sao_respeitados_no_recorte(logged):
    from clipador.db import session_scope
    from clipador.media.ffmpeg import probe
    from clipador.models import Video

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 90)
    mark = logged.post(f"/api/lives/{sid}/marks", json={"t": 60, "before": 30, "after": 10}).json()["mark"]
    assert (mark["before"], mark["after"]) == (30.0, 10.0)
    # limites: 5 a 300 s antes, 3 a 120 s depois
    clamped = logged.post(f"/api/lives/{sid}/marks", json={"t": 500, "before": 1, "after": 999}).json()["mark"]
    assert (clamped["before"], clamped["after"]) == (5.0, 120.0)
    logged.delete(f"/api/lives/{sid}/marks/{clamped['n']}")
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    vid = logged.get(f"/api/lives/{sid}").json()["marks"][0]["video_id"]
    with session_scope() as db:
        v = db.get(Video, vid)
        path, summary = v.path, v.summary["live"]
    assert 39.0 < probe(path).duration < 41.0 and summary["offset"] == 30.0 and summary["marks"] == [30.0]


def test_editar_rotulo_e_janela_e_desfazer(logged):
    from clipador.db import session_scope
    from clipador.models import Job, Video

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 90)
    n = logged.post(f"/api/lives/{sid}/marks", json={"t": 60}).json()["mark"]["n"]
    patched = logged.patch(f"/api/lives/{sid}/marks/{n}", json={"label": "  1v4  no   clutch ", "before": 20}).json()
    assert patched["label"] == "1v4 no clutch" and patched["before"] == 20.0
    assert logged.patch(f"/api/lives/{sid}/marks/99", json={"label": "x"}).status_code == 404
    # desfazer com o recorte ainda pendente: a tarefa é cancelada e nenhum vídeo nasce
    undone = logged.delete(f"/api/lives/{sid}/marks/{n}").json()
    assert undone["status"] == "cancelled"
    assert [j.status for j in _jobs("live.mark")] == ["cancelled"]
    assert _run_live_jobs() == []
    assert logged.get(f"/api/lives/{sid}").json()["videos"] == []
    assert logged.delete(f"/api/lives/{sid}/marks/{n}").json()["status"] == "cancelled"  # repetir não muda nada

    # depois do recorte: o rótulo ainda muda (e vai para o vídeo), a janela não
    m2 = logged.post(f"/api/lives/{sid}/marks", json={"t": 70, "label": "rage"}).json()["mark"]
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    assert logged.patch(f"/api/lives/{sid}/marks/{m2['n']}", json={"after": 40}).status_code == 409
    logged.patch(f"/api/lives/{sid}/marks/{m2['n']}", json={"label": "rage quit"})
    mark = logged.get(f"/api/lives/{sid}").json()["marks"][1]
    with session_scope() as db:
        assert db.get(Video, mark["video_id"]).summary["live"]["label"] == "rage quit"
    # desfazer depois de virar vídeo: o vídeo fica
    assert logged.delete(f"/api/lives/{sid}/marks/{m2['n']}").json()["status"] == "cancelled"
    with session_scope() as db:
        assert db.get(Video, mark["video_id"]) is not None
        assert db.scalars(select(Job).where(Job.video_id == mark["video_id"])).first() is not None


def test_desfazer_durante_o_recorte_nao_cria_video(logged, monkeypatch):
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.jobs import queue
    from clipador.models import Job

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 90)
    n = logged.post(f"/api/lives/{sid}/marks", json={"t": 60}).json()["mark"]["n"]
    real = live_mod.run_ffmpeg

    def ffmpeg_then_undo(args, **kw):  # a tecla de desfazer chega enquanto o FFmpeg recorta
        real(args, **kw)
        logged.delete(f"/api/lives/{sid}/marks/{n}")

    monkeypatch.setattr(live_mod, "run_ffmpeg", ffmpeg_then_undo)
    with session_scope() as db:
        job = db.scalars(select(Job).where(Job.type == "live.mark")).first()
        job.status, jid = "running", job.id
    queue.run_job(jid)
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["marks"][0]["status"] == "cancelled" and got["videos"] == []
    assert not (live_mod.session_dir(sid) / "marca-001.mp4").exists()


def test_sugestao_do_chat_so_vira_corte_quando_aceita(logged):
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import LiveSession

    sid = _new_live(logged)["id"]
    _open(logged, sid, 0, 0, 90)
    with session_scope() as db:
        row = db.get(LiveSession, sid)
        s1 = live_mod.add_mark(db, row, 40, source="chat", status="suggested", score=4.2)["mark"]
        s2 = live_mod.add_mark(db, row, 60, source="chat", status="suggested", score=3.1)["mark"]
    assert (s1["status"], s1["source"], s1["score"]) == ("suggested", "chat", 4.2)
    assert s2["n"] == 2  # sugestões nunca se juntam
    assert _jobs("live.mark") == []
    # sugestão no trecho entra como candidata (sem forçar) na seleção da parte
    ctx = live_mod.select_context({"live": {"session_id": sid, "kind": "segment", "offset": 0, "own_from": 0,
                                            "own_to": None}}, 600.0, {})
    assert ctx["marks"] == [] and [h["t"] for h in ctx["hints"]] == [40.0, 60.0]

    accepted = logged.post(f"/api/lives/{sid}/marks/1/accept").json()
    assert accepted["status"] == "waiting" and len(_jobs("live.mark")) == 1
    assert logged.post(f"/api/lives/{sid}/marks/1/accept").status_code == 409
    assert logged.post(f"/api/lives/{sid}/marks/2/dismiss").json()["status"] == "dismissed"
    assert logged.post(f"/api/lives/{sid}/marks/2/accept").status_code == 409
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    marks = logged.get(f"/api/lives/{sid}").json()["marks"]
    assert [m["status"] for m in marks] == ["extracted", "dismissed"]


# ----------------------------------------------------------------------------- C7: posse e falha das marcas
def test_marca_na_divisa_e_excluida_das_duas_partes():
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import LiveSession, Project

    from clipador.models import Clip, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        # "clip_ready" só conta como cortada com o corte do momento ainda na lista (claude-v3)
        mark_v = Video(project_id=p.id, title="momento", source_type="live")
        db.add(mark_v)
        db.flush()
        db.add(Clip(video_id=mark_v.id, project_id=p.id, start=0.0, end=40.0, status="rendered"))
        row = LiveSession(project_id=p.id, title="L", segment_seconds=600, overlap_seconds=90, marks=[
            {"n": 1, "t": 640.0, "status": "clip_ready", "video_id": mark_v.id},  # own_to - 5 da parte 1
            {"n": 2, "t": 650.0, "status": "extracted", "video_id": 10},  # own_from + 5 da parte 2
            {"n": 3, "t": 300.0, "status": "failed"}, {"n": 4, "t": 660.0, "status": "waiting"},
            {"n": 5, "t": 200.0, "status": "cancelled"}])
        db.add(row)
        db.flush()
        sid = row.id
    part1 = {"live": {"session_id": sid, "kind": "segment", "offset": 0, "own_from": 0, "own_to": 645}}
    part2 = {"live": {"session_id": sid, "kind": "segment", "offset": 600, "own_from": 45, "own_to": None}}
    c1 = live_mod.select_context(part1, 690.0, {})
    c2 = live_mod.select_context(part2, 300.0, {})
    assert c1["exclude"] == [(580.0, 660.0), (590.0, 670.0)]
    assert c2["exclude"] == [(-20.0, 60.0), (-10.0, 70.0)]
    # a falha e a ainda pendente entram forçadas só na parte dona; a desfeita, em nenhuma
    assert c1["marks"] == [300.0] and c2["marks"] == [60.0]


def test_vinda_de_falha_no_video_da_marca_reseleciona_a_parte_dona():
    from clipador import live as live_mod
    from clipador import pipeline
    from clipador.db import session_scope
    from clipador.jobs.queue import JobContext
    from clipador.models import Job, LiveSession, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        row = LiveSession(project_id=p.id, title="L", segment_seconds=600, overlap_seconds=90, marks=[])
        db.add(row)
        db.flush()
        part = Video(project_id=p.id, title="parte 1", source_type="live", status="ready", stage="done",
                     duration=690.0, summary={"live": {"session_id": row.id, "kind": "segment", "index": 0,
                                                       "offset": 0.0, "own_from": 0.0, "own_to": 645.0}})
        mark_v = Video(project_id=p.id, title="momento", source_type="live", status="processing",
                       summary={"live": {"session_id": row.id, "kind": "mark", "mark": 1, "offset": 240.0,
                                         "marks": [60.0]}})
        db.add_all([part, mark_v])
        db.flush()
        row.marks = [{"n": 1, "t": 300.0, "status": "extracted", "video_id": mark_v.id}]
        sid, part_id, mark_id = row.id, part.id, mark_v.id
    pipeline._failure_hook(JobContext(1, "video.transcribe", {"video_id": mark_id}, 2, 2), "failed", "GPU caiu",
                           False)
    m = _row(sid).marks[0]
    assert m["status"] == "failed" and m["error"] == "GPU caiu"
    with session_scope() as db:
        assert db.get(Video, part_id).status == "processing"
        job = db.scalars(select(Job).where(Job.type == "video.select", Job.video_id == part_id)).one()
        assert job.priority == pipeline.PRIO_SEGMENT
    ctx = live_mod.select_context(db_summary(part_id), 690.0, {})
    assert ctx["marks"] == [300.0]  # agora forçada na parte


def db_summary(video_id: int) -> dict:
    from clipador.db import session_scope
    from clipador.models import Video

    with session_scope() as db:
        return dict(db.get(Video, video_id).summary)


def test_corte_pronto_do_video_da_marca_deixa_a_marca_clip_ready():
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import LiveSession, Project, Video

    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        row = LiveSession(project_id=p.id, title="L", marks=[])
        db.add(row)
        db.flush()
        v = Video(project_id=p.id, title="m", source_type="live",
                  summary={"live": {"session_id": row.id, "kind": "mark", "mark": 1, "offset": 0, "marks": [60]}})
        db.add(v)
        db.flush()
        row.marks = [{"n": 1, "t": 60.0, "status": "extracted", "video_id": v.id},
                     {"n": 2, "t": 600.0, "status": "cancelled", "video_id": None}]
        sid, vid = row.id, v.id
    live_mod.mark_video_result(vid, ok=True)
    assert [m["status"] for m in _row(sid).marks] == ["clip_ready", "cancelled"]
    live_mod.mark_video_result(vid, ok=False)  # só sai de "extracted": nada muda
    assert _row(sid).marks[0]["status"] == "clip_ready"


# ----------------------------------------------------------------------------- C4 e 1.5
def test_liberar_espaco_preserva_partes_de_sessoes_antigas(logged):
    from clipador import live as live_mod
    from clipador import pipeline
    from clipador.db import session_scope
    from clipador.models import Video

    sid = _new_live(logged)["id"]
    folder = live_mod.session_dir(sid)
    old_part = _raw_segment(folder / "parte-0001.mkv", 4)  # sessão antiga: a parte morava na pasta da gravação
    raw = _raw_segment(folder / "seg-0001.mkv", 4)
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 4})
    with session_scope() as db:
        pid = _row(sid).project_id
        v = Video(project_id=pid, title="parte antiga", source_type="live", path=str(old_part), status="ready",
                  summary={"live": {"session_id": sid, "kind": "segment", "index": 0, "offset": 0}})
        db.add(v)
        db.flush()
        vid = v.id
    assert logged.get(f"/api/lives/{sid}").json()["has_files"] is True
    freed = logged.delete(f"/api/lives/{sid}/files").json()
    assert freed["has_files"] is False and not raw.exists() and old_part.is_file()
    pipeline._load_video(vid)  # o render ainda acha a fonte (não lança PermanentError)


def test_cortes_da_live_com_instante_na_live(logged):
    from clipador.db import session_scope
    from clipador.models import Clip, Video

    live = _new_live(logged)
    sid, pid = live["id"], live["project_id"]
    logged.post(f"/api/lives/{sid}/marks", json={"t": 700, "source": "panel"})
    with session_scope() as db:
        part = Video(project_id=pid, title="parte 2", source_type="live", status="ready",
                     summary={"live": {"session_id": sid, "kind": "segment", "index": 1, "offset": 600.0}})
        mark = Video(project_id=pid, title="momento", source_type="live",
                     summary={"live": {"session_id": sid, "kind": "mark", "mark": 1, "offset": 640.0}})
        other = Video(project_id=pid, title="upload qualquer", source_type="upload")
        db.add_all([part, mark, other])
        db.flush()
        db.add_all([Clip(video_id=part.id, project_id=pid, start=30.0, end=60.0, title="a"),
                     Clip(video_id=mark.id, project_id=pid, start=20.0, end=68.0, title="b"),
                     Clip(video_id=other.id, project_id=pid, start=1.0, end=20.0, title="c")])
    clips = logged.get(f"/api/lives/{sid}/clips").json()
    assert [(c["title"], c["live_start"], c["origin"], c["mark_n"]) for c in clips] == [
        ("b", 660.0, "mark", 1), ("a", 630.0, "segment", None)]
    assert clips[0]["mark_source"] == "panel" and clips[0]["video_id"] and "approval" in clips[0]
    assert logged.get("/api/lives/999/clips").status_code == 404
    out = logged.get(f"/api/lives/{sid}").json()
    assert out["pending"] == 1 and out["raw_bytes"] == 0 and out["chat"] is None and out["last_seen_at"]


def test_liberar_espaco_espera_marca_sendo_cortada(logged):
    sid = _new_live(logged)["id"]
    logged.post(f"/api/lives/{sid}/marks", json={"t": 30})
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 40})
    r = logged.delete(f"/api/lives/{sid}/files")
    assert r.status_code == 409 and "momentos" in r.json()["detail"]


# ----------------------------------------------------------------------------- C11 (L17, L18, L19)
def test_so_trecho_open_conta_como_aberto():
    from clipador.live import _pick_segment

    # trecho já fechado pelo programa e ainda remontando: termina onde a duração diz, não "no infinito"
    still_open = {"index": 0, "start": 0.0, "state": "open"}
    processing = {"index": 1, "start": 10.0, "duration": 20.0, "state": "processing"}
    assert _pick_segment([still_open, processing], 25.0, 45.0, 40.0) is still_open


def test_marcas_ao_mesmo_tempo_nao_se_perdem(logged):
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import LiveSession

    sid = _new_live(logged)["id"]
    errors: list[BaseException] = []
    gate = threading.Barrier(8)

    def mark(i: int) -> None:
        try:
            with session_scope() as db:
                row = db.get(LiveSession, sid)  # cada pedido leu a lista antes de os outros gravarem
                gate.wait(timeout=10)
                live_mod.add_mark(db, row, 1000.0 * (i + 1), source="chat", status="suggested")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=mark, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    marks = _row(sid).marks
    assert len(marks) == 8 and sorted(m["n"] for m in marks) == list(range(1, 9))
    assert sorted(m["t"] for m in marks) == [1000.0 * (i + 1) for i in range(8)]


def test_sobra_final_que_nao_e_dona_de_nada_nao_vira_video(logged):
    sid = _new_live(logged)["id"]  # trechos de 600 s com 120 s de sobreposição: metade = 60 s
    first = _open(logged, sid, 0, 0, 8)
    # (arquivos curtos de teste: o seguinte começa 4 s depois, ainda dentro do anterior, como na sobreposição)
    leftover = _open(logged, sid, 1, 4, 8)  # 8 s < 60 s de posse: o trecho anterior cobre este tempo
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": first.name, "start": 0, "state": "closed",
                                                    "duration": 8})
    logged.post(f"/api/lives/{sid}/segments", json={"index": 1, "file": leftover.name, "start": 4,
                                                    "state": "closed", "final": True, "duration": 8})
    _age(first)
    _age(leftover)
    assert _run_live_jobs() == [("live.segment", "succeeded"), ("live.segment", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    segs = got["segments"]
    assert segs[1]["state"] == "closed" and segs[1]["skipped"] is True and segs[1]["video_id"] is None
    assert [v["index"] for v in got["videos"]] == [0] and not leftover.exists()


def test_falha_definitiva_da_tarefa_do_trecho_nao_deixa_o_trecho_preso(logged):
    from clipador.jobs.queue import JobContext, _notify_hook

    sid = _new_live(logged)["id"]
    raw = _open(logged, sid, 0, 0)
    raw.write_bytes(b"x")
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": raw.name, "start": 0, "state": "closed"})
    _notify_hook(JobContext(1, "live.segment", {"session_id": sid, "index": 0}, 3, 3), "failed", "disco cheio")
    seg = logged.get(f"/api/lives/{sid}").json()["segments"][0]
    assert seg["state"] == "closed" and seg["error"] == "disco cheio"


def test_sobra_vazia_de_poucos_segundos_no_meio_e_descartada_sem_erro(logged):
    """Smoke real: o gravador reabriu um trecho logo antes de uma queda e ele fechou com 3 s e quase sem bytes.
    Antes ficava 'closed' com erro na tela; o trecho seguinte cobre o mesmo tempo, entao e so uma sobra."""
    sid = _new_live(logged)["id"]
    tiny = _open(logged, sid, 0, 0)
    tiny.write_bytes(b"\x1aE\xdf\xa3" + b"\0" * 1000)  # cabecalho e quase nada
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": tiny.name, "start": 0, "state": "closed",
                                                    "duration": 3.08})
    _age(tiny)
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    seg = logged.get(f"/api/lives/{sid}").json()["segments"][0]
    assert seg["state"] == "discarded" and not seg.get("error") and not tiny.exists()


def test_trecho_longo_sem_bytes_continua_avisando_o_erro(logged):
    sid = _new_live(logged)["id"]
    empty = _open(logged, sid, 0, 0)
    empty.write_bytes(b"\0" * 100)
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": empty.name, "start": 0, "state": "closed",
                                                    "duration": 40})
    _age(empty)
    _run_live_jobs()
    seg = logged.get(f"/api/lives/{sid}").json()["segments"][0]
    assert seg["state"] == "closed" and "curto demais" in seg["error"]
