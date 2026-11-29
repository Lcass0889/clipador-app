"""Gravação de live pelo programa: trechos gravados enquanto a live roda viram vídeos no pipeline, a tecla de
marcar momento recorta o lance do trecho que ainda está sendo gravado, e uma queda no meio não perde nada.

Os arquivos de teste imitam o que o MediaRecorder do programa escreve: Matroska sem duração e sem índice."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from sqlalchemy import select


def _raw_segment(path: Path, seconds: float) -> Path:
    """Matroska escrito "ao vivo" (saída em pipe): sem duração no cabeçalho e sem índice, como o do gravador."""
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={seconds}",
         "-f", "lavfi", "-i", f"sine=f=330:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
         "-c:a", "libopus", "-f", "matroska", "pipe:1"], capture_output=True, check=True)
    path.write_bytes(proc.stdout)
    return path


def _age(path: Path, seconds: float = 60.0) -> None:
    """O programa parou de escrever no arquivo há um tempo (o bruto só é apagado depois de parado)."""
    old = time.time() - seconds
    os.utime(path, (old, old))


def _run_live_jobs(types: tuple[str, ...] = ("live.segment", "live.mark")) -> list[tuple[str, str]]:
    """Roda só as tarefas da gravação (as do pipeline ficam na fila), inclusive as agendadas para daqui a pouco."""
    from clipador.db import session_scope
    from clipador.jobs import queue
    from clipador.models import Job

    done = []
    for _ in range(20):
        with session_scope() as db:
            job = db.scalars(select(Job).where(Job.status == "queued", Job.type.in_(types))
                             .order_by(Job.id)).first()
            if job is None:
                break
            job.status, job.attempts = "running", job.attempts + 1
            jid, kind = job.id, job.type
        done.append((kind, queue.run_job(jid)))
    return done


def _queued_types() -> list[str]:
    from clipador.db import session_scope
    from clipador.models import Job

    with session_scope() as db:
        return [j.type for j in db.scalars(select(Job).where(Job.status == "queued")).all()]


def _new_live(client, **extra) -> dict:
    pid = client.post("/api/projects", json={"name": "Lives do streamer"}).json()["id"]
    body = {"project_id": pid, "title": "Live de sexta", "source_label": "Tela 1", "segment_seconds": 600,
            "rights_confirmed": True, **extra}
    r = client.post("/api/lives", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_rota_registrada_e_direitos_obrigatorios(logged):
    pid = logged.post("/api/projects", json={"name": "P"}).json()["id"]
    r = logged.post("/api/lives", json={"project_id": pid, "title": "Live", "rights_confirmed": False})
    assert r.status_code == 400 and "autorização" in r.json()["detail"]
    assert logged.get("/api/lives").json() == []
    live = _new_live(logged)
    assert live["status"] == "recording" and live["overlap_seconds"] >= 90 and Path(live["folder"]).is_dir()
    # uma gravação por vez: começar outra interrompe a anterior
    second = _new_live(logged)
    assert logged.get(f"/api/lives/{live['id']}").json()["status"] == "interrupted"
    assert logged.get(f"/api/lives/{second['id']}").json()["status"] == "recording"


def test_trecho_fechado_e_remontado_e_vai_para_o_pipeline(logged):
    from clipador import live as live_mod

    live = _new_live(logged)
    sid = live["id"]
    raw = _raw_segment(live_mod.session_dir(sid) / "seg-0000.mkv", 12)
    assert subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                           str(raw)], capture_output=True, text=True).stdout.strip() == "N/A"

    assert logged.post(f"/api/lives/{sid}/segments",
                       json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "open"}).json()["queued"] is False
    r = logged.post(f"/api/lives/{sid}/segments",
                    json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "closed", "final": True,
                          "duration": 12})
    assert r.json()["queued"] is True
    # o mesmo fechamento repetido (o programa reenviou) não enfileira de novo
    assert logged.post(f"/api/lives/{sid}/segments",
                       json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "closed"}).json()["queued"] is False
    _age(raw)
    assert _run_live_jobs() == [("live.segment", "succeeded")]

    got = logged.get(f"/api/lives/{sid}").json()
    seg = got["segments"][0]
    assert seg["state"] == "closed" and seg["fixed"] == "parte-0001.mkv" and 11.5 < seg["duration"] < 12.5
    # a parte remontada mora na pasta do vídeo: apagar a gravação bruta não apaga a fonte dos cortes (C4)
    from clipador import storage

    assert not raw.exists() and not (live_mod.session_dir(sid) / "parte-0001.mkv").exists()
    assert (storage.video_dir(seg["video_id"]) / "parte-0001.mkv").is_file()
    video = got["videos"][0]
    assert video["id"] == seg["video_id"] and video["kind"] == "segment" and video["status"] == "processing"
    assert "video.ingest" in _queued_types()
    # o último trecho da live é dono de tudo até o fim
    from clipador.db import session_scope
    from clipador.models import Video

    with session_scope() as db:
        summary = db.get(Video, video["id"]).summary["live"]
    assert summary["own_from"] == 0.0 and summary["own_to"] is None and summary["offset"] == 0.0


def test_nome_de_arquivo_fora_do_padrao_e_recusado(logged):
    live = _new_live(logged)
    r = logged.post(f"/api/lives/{live['id']}/segments",
                    json={"index": 0, "file": "..\\x.mkv", "start": 0, "state": "open"})
    assert r.status_code == 400


def test_trecho_vazio_fica_com_erro_sem_virar_video(logged):
    from clipador import live as live_mod

    live = _new_live(logged)
    sid = live["id"]
    (live_mod.session_dir(sid) / "seg-0000.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"0" * 100)
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "open"})
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "closed", "final": True})
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["segments"][0]["state"] == "closed" and "vazio" in got["segments"][0]["error"]
    assert got["videos"] == []


def test_momento_marcado_e_recortado_do_trecho_ainda_aberto(logged):
    from clipador import live as live_mod

    live = _new_live(logged)
    sid = live["id"]
    _raw_segment(live_mod.session_dir(sid) / "seg-0000.mkv", 90)  # 1,5 min gravados até agora
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "open"})
    r = logged.post(f"/api/lives/{sid}/marks", json={"t": 65}).json()
    mark = r["mark"]
    assert mark["n"] == 1 and mark["status"] == "waiting" and r["merged"] is False and r["duplicate"] is False
    assert (mark["before"], mark["after"], mark["source"]) == (60.0, 20.0, "key")
    # duas teclas no mesmo lance viram uma marca só, com o recorte estendido até a segunda
    again = logged.post(f"/api/lives/{sid}/marks", json={"t": 70}).json()
    assert again["merged"] is True and again["mark"]["n"] == 1 and again["mark"]["ts"] == [65.0, 70.0]

    assert _run_live_jobs() == [("live.mark", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    assert len(got["marks"]) == 1 and got["marks"][0]["status"] == "extracted", got["marks"]
    video = next(v for v in got["videos"] if v["kind"] == "mark")
    assert video["mark"] == 1 and "momento 1:10" in video["title"]

    from clipador.db import session_scope
    from clipador.media.ffmpeg import probe
    from clipador.models import Video

    with session_scope() as db:
        v = db.get(Video, video["id"])
        summary, path = v.summary["live"], v.path
    # recorte [65 - 60, 70 + 20] = [5, 90]: o primeiro lance fica 60 s depois do começo do recorte
    assert summary["offset"] == 5.0 and summary["marks"] == [60.0, 65.0]
    assert 84.0 < probe(path).duration < 86.0
    # o trecho, quando fechar, não corta de novo a faixa do momento já cortado
    ctx = live_mod.select_context({"live": {"session_id": sid, "kind": "segment", "offset": 0, "own_from": 0,
                                            "own_to": None}}, 600.0, {})
    assert ctx["exclude"] == [(5.0, 90.0)] and ctx["marks"] == []


def test_momento_espera_o_trecho_chegar_ao_fim_do_recorte(logged):
    from clipador import live as live_mod
    from clipador.db import session_scope
    from clipador.models import Job

    live = _new_live(logged)
    sid = live["id"]
    _raw_segment(live_mod.session_dir(sid) / "seg-0000.mkv", 40)
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "open"})
    logged.post(f"/api/lives/{sid}/marks", json={"t": 35})  # precisa até 55 s; só há 40 gravados
    from clipador.jobs import queue

    with session_scope() as db:
        first = db.scalars(select(Job).where(Job.type == "live.mark")).first()
        first.status, first_id = "running", first.id
    assert queue.run_job(first_id) == "succeeded"
    with session_scope() as db:
        retry = db.scalars(select(Job).where(Job.type == "live.mark", Job.status == "queued")).all()
    assert len(retry) == 1 and retry[0].payload["try"] == 1  # tenta de novo daqui a pouco
    assert logged.get(f"/api/lives/{sid}").json()["marks"][0]["status"] == "waiting"


def test_queda_no_meio_da_live_nao_perde_o_que_foi_gravado(logged):
    from clipador import live as live_mod

    live = _new_live(logged)
    sid = live["id"]
    folder = live_mod.session_dir(sid)
    _raw_segment(folder / "seg-0000.mkv", 10)
    _raw_segment(folder / "seg-0001.mkv", 8)
    for i, start in ((0, 0), (1, 600)):
        logged.post(f"/api/lives/{sid}/segments",
                    json={"index": i, "file": f"seg-{i:04d}.mkv", "start": start, "state": "open"})

    # o programa caiu junto com o backend: na partida a sessão fica "orphan" e nada é fechado; sem sinal do
    # programa por mais de 1 min, a verificação a interrompe e os trechos seguem
    assert live_mod.recover_interrupted() == 1
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["status"] == "orphan" and [s["state"] for s in got["segments"]] == ["open", "open"]
    _silent_for(sid, 120)
    assert _run_live_jobs(("live.orphan_check",)) == [("live.orphan_check", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    assert got["status"] == "interrupted"
    assert [(s["state"], s["final"]) for s in got["segments"]] == [("processing", False), ("processing", True)]
    assert _run_live_jobs() == [("live.segment", "succeeded"), ("live.segment", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    assert [s["state"] for s in got["segments"]] == ["closed", "closed"]
    assert len(got["videos"]) == 2
    assert got["elapsed"] >= 607


def _silent_for(sid: int, seconds: float) -> None:
    """O último sinal do programa foi há `seconds` e o backend já está de pé há mais de 1 min."""
    from datetime import timedelta

    from clipador import live as live_mod
    from clipador.db import session_scope, utcnow
    from clipador.models import LiveSession

    live_mod._boot = time.monotonic() - 2 * live_mod.ORPHAN_GRACE
    with session_scope() as db:
        db.get(LiveSession, sid).last_seen_at = utcnow() - timedelta(seconds=seconds)


def _finish_video_jobs() -> None:
    """Simula o pipeline terminando (as tarefas pesadas não rodam aqui)."""
    from clipador.db import session_scope
    from clipador.models import Job

    with session_scope() as db:
        for j in db.scalars(select(Job).where(Job.status == "queued", Job.video_id.is_not(None))).all():
            j.status = "succeeded"


def test_parar_fecha_trechos_que_ficaram_abertos(logged):
    from clipador import live as live_mod
    from clipador.media.ffmpeg import probe

    live = _new_live(logged)
    sid = live["id"]
    raw = _raw_segment(live_mod.session_dir(sid) / "seg-0000.mkv", 6)
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "open"})
    stopped = logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 6, "status": "stopped"}).json()
    assert stopped["status"] == "stopped" and stopped["segments"][0]["state"] == "processing"
    assert stopped["raw_bytes"] == raw.stat().st_size and stopped["pending"] == 1
    assert logged.post(f"/api/lives/{sid}/marks", json={"t": 3}).status_code == 409
    # parte ainda sendo remontada, depois vídeo ainda processando: liberar espaço espera (C4)
    r = logged.delete(f"/api/lives/{sid}/files")
    assert r.status_code == 409 and "remontadas" in r.json()["detail"]
    _age(raw)
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    r = logged.delete(f"/api/lives/{sid}/files")
    assert r.status_code == 409 and "processados" in r.json()["detail"]
    _finish_video_jobs()
    freed = logged.delete(f"/api/lives/{sid}/files").json()
    assert freed["has_files"] is False and freed["raw_bytes"] == 0
    # a fonte do vídeo da parte continua no disco: o render dos cortes não perde o arquivo
    from clipador.db import session_scope
    from clipador.models import Video

    with session_scope() as db:
        path = db.get(Video, freed["videos"][0]["id"]).path
    assert Path(path).is_file() and 5.5 < probe(path).duration < 6.5


def test_sobra_curta_do_ultimo_trecho_e_descartada(logged):
    from clipador import live as live_mod

    live = _new_live(logged)
    sid = live["id"]
    folder = live_mod.session_dir(sid)
    _raw_segment(folder / "seg-0000.mkv", 10)
    _raw_segment(folder / "seg-0001.mkv", 3)
    for i, start in ((0, 0), (1, 600)):
        logged.post(f"/api/lives/{sid}/segments",
                    json={"index": i, "file": f"seg-{i:04d}.mkv", "start": start, "state": "open"})
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "closed", "final": True})
    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 1, "file": "seg-0001.mkv", "start": 600, "state": "discarded"})
    logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 603, "status": "stopped"})
    assert not (folder / "seg-0001.mkv").exists()
    _age(folder / "seg-0000.mkv")
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    assert [s["state"] for s in got["segments"]] == ["closed", "discarded"]
    assert len(got["videos"]) == 1


def test_recorte_do_momento_sai_do_trecho_que_contem_o_lance():
    from clipador.live import _pick_segment

    closed0 = {"index": 0, "start": 0.0, "duration": 9.0, "state": "closed"}
    closed1 = {"index": 1, "start": 6.0, "duration": 8.0, "state": "closed"}
    # marcado em 5,97 s: o trecho 1 começa depois do lance; o recorte sai do 0, que contém o momento
    assert _pick_segment([closed0, closed1], 0.0, 25.97, 5.97) is closed0
    # gravação real (trechos de 10 min, 2 min de sobreposição): o anterior ainda grava e cobre o recorte todo
    prev = {"index": 3, "start": 1800.0, "state": "open"}
    new = {"index": 4, "start": 2400.0, "state": "open"}
    assert _pick_segment([prev, new], 2390.0, 2470.0, 2450.0) is prev
    # mais tarde o anterior fecha e o novo já cobre o recorte inteiro
    prev_closed = {**prev, "state": "closed", "duration": 720.0}
    assert _pick_segment([prev_closed, new], 2450.0, 2530.0, 2510.0) is new
    # trecho descartado ou com erro nunca é usado; nada contém o lance: None
    assert _pick_segment([{**closed0, "state": "discarded"}], 0.0, 25.0, 5.0) is None
    assert _pick_segment([closed0], 20.0, 40.0, 30.0) is None
    # marca feita durante a reconexão: o instante cai no buraco, e o "antes" do lance está no trecho que fechou
    # na queda (pelo menos 5 s dele); com menos que isso, não há o que cortar
    dropped = {"index": 2, "start": 40.0, "duration": 18.0, "state": "closed"}  # caiu em 58 s
    resumed = {"index": 3, "start": 70.0, "state": "open"}  # voltou em 70 s
    assert _pick_segment([closed0, dropped, resumed], 31.9, 71.9, 61.9) is dropped
    assert _pick_segment([{**dropped, "duration": 1.0}, resumed], 31.9, 71.9, 61.9) is None
    # a sobra curta pulada (L19) não tem mais arquivo: o recorte sai do trecho anterior, que cobre o mesmo tempo
    before_drop = {"index": 1, "start": 21.0, "duration": 27.0, "state": "closed"}  # fechou na suspensão (48 s)
    leftover = {"index": 2, "start": 49.0, "duration": 10.0, "state": "closed", "skipped": True}
    assert _pick_segment([before_drop, leftover, resumed], 30.0, 70.0, 60.0) is before_drop


def test_area_da_live_e_recortada_ao_fechar_a_parte_e_no_momento(logged):
    from clipador import live as live_mod
    from clipador.media.ffmpeg import probe

    live = _new_live(logged, capture={"crop": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5}, "fps": 30})
    sid = live["id"]
    assert live["capture"] == {"crop": {"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5}, "fps": 30}
    folder = live_mod.session_dir(sid)
    _raw_segment(folder / "seg-0000.mkv", 90)  # 320x180: a área da live são os 160x90 do meio
    logged.post(f"/api/lives/{sid}/segments", json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "open"})
    # o momento é recortado do trecho ainda aberto (bruto): o recorte da área vale ali também
    logged.post(f"/api/lives/{sid}/marks", json={"t": 65})
    assert _run_live_jobs() == [("live.mark", "succeeded")]
    got = logged.get(f"/api/lives/{sid}").json()
    from clipador.db import session_scope
    from clipador.models import Video

    with session_scope() as db:
        mark_path = db.get(Video, got["marks"][0]["video_id"]).path
    info = probe(mark_path)
    assert (info.width, info.height) == (160, 90)

    logged.post(f"/api/lives/{sid}/segments",
                json={"index": 0, "file": "seg-0000.mkv", "start": 0, "state": "closed", "final": True})
    assert _run_live_jobs() == [("live.segment", "succeeded")]
    part = probe(folder / "parte-0001.mkv")
    assert (part.width, part.height) == (160, 90) and 29.5 < part.fps < 30.5 and 89 < part.duration < 91


def test_area_que_cobre_tudo_nao_recorta(logged):
    live = _new_live(logged, capture={"crop": {"x": 0, "y": 0, "w": 1, "h": 1}})
    assert live["capture"] == {"crop": None, "fps": 30}
    pid = live["project_id"]
    r = logged.post("/api/lives", json={"project_id": pid, "title": "x", "rights_confirmed": True,
                                         "capture": {"crop": {"x": 0.95, "y": 0, "w": 0.5, "h": 0.5}}})
    assert r.status_code == 422  # começa depois de 90% da largura


def test_banco_antigo_ganha_a_coluna_nova(tmp_path):
    import sqlite3

    from sqlalchemy import inspect

    from clipador import db
    from clipador.config import get_settings

    db.reset_engine()
    path = get_settings().db_path
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)  # live_sessions como era antes da área da live
    con.execute("CREATE TABLE live_sessions (id INTEGER PRIMARY KEY, project_id INTEGER, title VARCHAR(300), "
                "source_label VARCHAR(300), status VARCHAR(20), segment_seconds INTEGER, overlap_seconds INTEGER, "
                "elapsed FLOAT, segments JSON, marks JSON, rights_confirmed BOOLEAN, started_at DATETIME, "
                "ended_at DATETIME)")
    con.commit()
    con.close()
    db.init_db()
    cols = {c["name"] for c in inspect(db.get_engine()).get_columns("live_sessions")}
    assert "capture" in cols
    db.init_db()  # rodar de novo não faz nada
