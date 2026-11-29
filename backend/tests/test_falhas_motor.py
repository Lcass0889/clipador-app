"""Regressoes das falhas do motor achadas no teste de ponta a ponta (biblioteca, API geral e programa).

Cada teste cita a falha que reproduz (ex.: biblioteca:F1)."""

from __future__ import annotations

import math
import os
import socket
import sqlite3
import time
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from clipador.db import session_scope, utcnow
from clipador.models import Clip, Job, Notification, Project, Publication, Video
from tests.conftest import run_queue
from tests.test_selecao_lives import _event, _signals, _transcript


# ============================================================================ helpers
def _project(logged, **extra) -> int:
    r = logged.post("/api/projects", json={"name": "Projeto", **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _clip_row(pid: int, *, output: Path | None = None, plan: dict | None = None, start=0.0, end=20.0) -> int:
    with session_scope() as db:
        v = Video(project_id=pid, title="Live", path="", duration=60.0)
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=pid, start=start, end=end, title="Corte", plan=plan or {},
                 status="rendered" if output else "candidate", output_path=str(output) if output else "",
                 output_duration=end - start)
        db.add(c)
        db.flush()
        return c.id


def _processed(logged, tiny_video, monkeypatch, prefs: dict | None = None) -> tuple[int, int]:
    from clipador import pipeline
    from clipador.ai.transcribe import Transcript

    words = [{"t0": 4.6 + i * 0.4, "t1": 5.0 + i * 0.4, "text": w, "p": 1}
             for i, w in enumerate(["Olha", "isso,", "que", "jogada!"])]
    monkeypatch.setattr(pipeline, "transcribe", lambda src, **kw: Transcript(
        language="pt", language_probability=0.99, duration=14.0, model="teste", device="cpu",
        segments=[{"id": 0, "start": 4.6, "end": 6.4, "text": "Olha isso, que jogada!", "words": words}]))
    monkeypatch.setattr(pipeline, "unload_model", lambda: None)
    pid = _project(logged, game="Valorant", prefs={"min_duration": 6, "max_duration": 12, "clips_per_video": 1,
                                                    "auto_render": False, **(prefs or {})})
    video = logged.post("/api/videos/upload", content=tiny_video.read_bytes(), params={
        "project_id": pid, "filename": "partida.mp4", "rights_confirmed": "true"}).json()
    assert all(status == "succeeded" for _, status in run_queue())
    return pid, video["id"]


# ============================================================================ biblioteca:F1
def test_long_horizontal_cut_does_not_block_a_new_selection(logged, tiny_video, monkeypatch):
    _, vid = _processed(logged, tiny_video, monkeypatch)
    clips = logged.get("/api/clips", params={"video_id": vid}).json()
    assert len(clips) == 1
    # corte longo horizontal cobrindo o video inteiro (montado a mao) e o corte vertical sai
    with session_scope() as db:
        v = db.get(Video, vid)
        db.add(Clip(video_id=vid, project_id=v.project_id, start=0.0, end=14.0, title="Longo", status="rendered",
                    approval="approved", plan={"format": "horizontal"}))
    assert logged.delete(f"/api/clips/{clips[0]['id']}").status_code == 200
    assert logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "select"}).status_code == 200
    run_queue()
    video = logged.get(f"/api/videos/{vid}").json()
    assert video["summary"]["clips_created"] == 1  # antes: 0, o corte longo "repetia" qualquer candidato
    formats = sorted(c["format"] for c in logged.get("/api/clips", params={"video_id": vid}).json())
    assert formats == ["horizontal", "vertical"]


def test_reselection_without_new_clips_tells_why(logged, tiny_video, monkeypatch):
    _, vid = _processed(logged, tiny_video, monkeypatch)
    cid = logged.get("/api/clips", params={"video_id": vid}).json()[0]["id"]
    with session_scope() as db:
        db.get(Clip, cid).approval = "approved"  # aprovado: a nova selecao nao o substitui
    logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "select"})
    run_queue()
    assert logged.get(f"/api/videos/{vid}").json()["summary"]["clips_created"] == 0
    with session_scope() as db:
        titles = [n.title for n in db.scalars(select(Notification)).all()]
    assert any("Nenhum corte novo" in t for t in titles)


# ============================================================================ biblioteca:F2, F4 (texto sem IA)
def _victory_transcript():
    lines = [(2.0, "Boa noite chat, bora pra mais uma live."), (20.0, "Faltam dois."), (21.5, "Falta um."),
             (23.0, "Vai, vai, vai."), (24.6, "Ganhamos."), (25.6, "Subimos de patente."),
             (28.0, "Valeu demais por assistir, até a próxima.")]
    return _transcript(lines, 40.0, step=0.4)


def test_heuristic_title_describes_the_moment_not_the_farewell():
    from clipador.ai.selection import _heuristic_title, sentence_bounds

    tr = _victory_transcript()
    title = _heuristic_title(tr, 18.0, 33.0, "vitoria", [25.0], sentence_bounds(tr))
    assert title == "Ganhamos. Subimos de patente"  # antes: "Valeu demais por assistir, até a próxima"


def test_clips_get_a_hook_from_the_speech_without_ai():
    sig = _signals(60.0, rms=-34.0, motion=3.0, noise=0.4)
    _event(sig, 24.5, 26.0, rms=-6.0, motion=14.0)
    from clipador.ai.selection import SelectionPrefs, select_clips

    chosen, info = select_clips(_victory_transcript(), sig, SelectionPrefs(min_duration=12, max_duration=30))
    assert chosen and info["ia"] is False
    c = chosen[0]
    assert c.hook_text and "valeu" not in c.hook_text.lower()  # antes: hook vazio em todo corte sem IA
    assert "Ganhamos" in c.title or "Subimos" in c.title
    assert info["ganchos_da_fala"] >= 1


def test_funny_clip_hook_does_not_give_away_the_punchline():
    from clipador.ai.selection import Candidate, _heuristic_hook, sentence_bounds

    tr = _transcript([(10.0, "Ontem eu fui no mercado de pijama."), (13.0, "A moça perguntou se eu ia dormir."),
                      (16.0, "Eu falei que sim."), (19.0, "Ela não riu.")], 30.0, step=0.4)
    c = Candidate(start=9.5, end=21.0, kind="engracado", peaks=[17.0])
    assert "riu" not in _heuristic_hook(c, tr, sentence_bounds(tr)).lower()


def test_story_clip_with_only_long_lines_gets_a_teaser_hook():
    # verificacao final: o corte "engracado" da live de teste saia sem gancho, porque toda fala antes do pico
    # passava de 40 caracteres ou repetia a primeira frase
    from clipador.ai.selection import Candidate, _heuristic_hook, sentence_bounds

    tr = _transcript([(10.0, "Ontem eu fui no mercado de pijama."),
                      (13.0, "E a moça do caixa perguntou se eu tava indo dormir ou acordando."),
                      (19.0, "Eu falei que tava fazendo os dois ao mesmo tempo."), (24.0, "Ela não riu.")],
                     30.0, step=0.4)
    c = Candidate(start=9.5, end=26.0, kind="engracado", peaks=[22.0])
    hook = _heuristic_hook(c, tr, sentence_bounds(tr))
    assert hook and len(hook) <= 40 and len(hook.split()) <= 7
    assert "riu" not in hook.lower() and not hook.lower().startswith("e ")


# ============================================================================ biblioteca:F3 (atraso do chat)
def test_chat_peak_with_a_too_long_lag_is_moved_to_the_play_and_the_clip_keeps_the_reaction():
    from clipador.ai.selection import SelectionPrefs, select_clips
    from clipador.chat import chat_signal

    total = 200.0
    lines = [(t, "a gente tá conversando aqui.") for t in np.arange(1.0, 190.0, 6.0) if not 95 <= t <= 115]
    lines += [(96.0, "Olha esse cara parado ali, ele não me viu."), (100.0, "Um, dois, três."),
              (102.4, "Que jogada absurda."), (104.3, "Pegou todo mundo.")]
    tr = _transcript(sorted(lines), total, step=0.4)
    sig = _signals(total, rms=-32.0, motion=4.0, noise=0.4, seed=5)
    _event(sig, 101.0, 102.5, rms=-5.0, motion=16.0)  # o lance
    # o chat reage 2 a 5 s depois do lance (atraso real), mas o projeto usa o atraso padrao de 18 s
    msgs = [(float(t), "msg") for t in np.arange(0.0, total, 2.0)]
    msgs += [(103.0 + i * 0.05, "KKKKK QUE ISSO") for i in range(80)]
    chat = chat_signal(sorted(msgs), total, sig.rate, lag=18.0)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=12, max_duration=40), chat=chat)
    assert info["picos_do_chat_realinhados"] >= 1
    play = [c for c in chosen if c.start <= 101.5 <= c.end]
    assert play, [(c.start, c.end) for c in chosen]
    c = play[0]
    # antes: o pico do chat caia ~16 s antes do lance e o corte acabava antes da reacao
    assert c.end >= 105.0 and "Pegou todo mundo" in tr.text_between(c.start, c.end)


def test_reanchor_keeps_the_chat_peak_without_a_clear_play():
    from clipador.ai.selection import reanchor_chat_peaks

    base = np.full(400, 0.2, np.float32)
    peaks = [{"t": 50.0, "strength": 1.1, "chat": {"chat_excesso": 2.0}}]
    out, moved = reanchor_chat_peaks(peaks, base, 4, 18.0, min_gap_s=12.0)
    assert moved == 0 and out[0]["t"] == 50.0
    base[int(60.0 * 4)] = 0.9
    out, moved = reanchor_chat_peaks(peaks, base, 4, 18.0, min_gap_s=12.0)
    assert moved == 1 and out[0]["t"] == 60.0 and out[0]["chat_t"] == 50.0


# ============================================================================ programa-electron:F10
def test_video_shorter_than_the_minimum_duration_gives_no_clip():
    from clipador.ai.selection import SelectionPrefs, select_clips

    sig = _signals(11.2, rms=-34.0, motion=3.0, noise=0.4)
    _event(sig, 5.0, 6.0, rms=-6.0, motion=14.0)
    tr = _transcript([(1.0, "Agora vai, olha isso aqui."), (5.0, "Que jogada absurda!")], 11.2)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59))
    assert chosen == [] and info["descartados_por_duracao"] >= 1  # antes: corte de 0 a 11,2 s


# ============================================================================ biblioteca:F5 (ids)
def test_ids_are_never_reused_after_a_delete(logged):
    a = _project(logged)
    assert logged.delete(f"/api/projects/{a}").status_code == 200
    b = _project(logged)
    assert b > a
    c1 = _clip_row(b)
    with session_scope() as db:
        db.delete(db.get(Clip, c1))
    assert _clip_row(b) > c1


def test_old_database_without_autoincrement_is_migrated_keeping_rows_and_links(tmp_path, monkeypatch):
    from clipador import db as dbmod
    from clipador import settings_store

    data = tmp_path / "antigo"
    monkeypatch.setenv("CLIPADOR_DATA_DIR", str(data))
    settings_store.reload_settings()
    dbmod.reset_engine()
    from clipador.config import get_settings

    path = get_settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    from sqlalchemy.dialects import sqlite as sqlite_dialect
    from sqlalchemy.schema import CreateIndex, CreateTable

    from clipador.db import Base

    con = sqlite3.connect(path)
    for table in Base.metadata.sorted_tables:  # o banco como as versoes anteriores criavam (sem AUTOINCREMENT)
        con.execute(str(CreateTable(table).compile(dialect=sqlite_dialect.dialect())).replace(" AUTOINCREMENT", ""))
        for index in table.indexes:
            con.execute(str(CreateIndex(index).compile(dialect=sqlite_dialect.dialect())))
    con.execute("INSERT INTO projects (id, name, game, channel_name, niche, audience, language, tone, mode, prefs, "
                "brand, created_at) VALUES (1, 'A', '', '', '', '', 'pt', '', 'review', '{}', '{}', '2025-01-01'), "
                "(7, 'B', '', '', '', '', 'pt', '', 'review', '{}', '{}', '2025-01-01')")
    con.commit()
    con.close()
    (get_settings().data_dir / "exports" / "pub_41_youtube").mkdir(parents=True)  # pacote que ficou no disco
    dbmod.init_db()
    with dbmod.get_engine().connect() as conn:
        sql = conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name = 'projects'").scalar()
        names = [r[0] for r in conn.exec_driver_sql("SELECT name FROM projects ORDER BY id").all()]
        idx = [r[0] for r in conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE type = 'index' "
                                                  "AND tbl_name = 'clips'").all()]
    assert "AUTOINCREMENT" in sql.upper() and names == ["A", "B"] and "ix_clips_video_id" in idx
    with session_scope() as s:
        s.delete(s.get(Project, 7))
        s.flush()
        p = Project(name="C")
        s.add(p)
        s.flush()
        assert p.id == 8  # o 7 apagado nao volta
        v = Video(project_id=p.id, title="v")
        s.add(v)
        s.flush()
        c = Clip(video_id=v.id, project_id=p.id, start=0, end=10)
        s.add(c)
        s.flush()
        pub = Publication(clip_id=c.id, platform="youtube", dedupe_key="k")
        s.add(pub)
        s.flush()
        assert pub.id > 41  # passa da pasta de exportacao que ficou no disco
        s.delete(p)  # a cascata continua valendo depois da troca das tabelas
        s.flush()
        assert s.get(Clip, c.id) is None
    dbmod.init_db()  # segunda vez: nada a refazer


# ============================================================================ api-geral:F1, F3 (pacote manual)
def test_export_of_a_publication_without_package_is_404_not_the_working_folder(logged):
    pid = _project(logged)
    cid = _clip_row(pid)
    with session_scope() as db:
        pubs = [Publication(clip_id=cid, platform="youtube", mode="api", dedupe_key="a", remote_state={}),
                Publication(clip_id=cid, platform="tiktok", mode="manual", dedupe_key="b",
                            remote_state={"export_dir": str(Path.cwd())})]
        db.add_all(pubs)
        db.flush()
        ids = [p.id for p in pubs]
    for pub_id in ids:
        r = logged.get(f"/api/publications/{pub_id}/export")
        assert r.status_code == 404, r.content[:200]


def test_manual_package_is_rebuilt_from_scratch(logged, tiny_video):
    from clipador.config import get_settings
    from clipador.publish.scheduler import build_manual_package

    pid = _project(logged)
    cid = _clip_row(pid, output=tiny_video)
    with session_scope() as db:
        pub = Publication(clip_id=cid, platform="tiktok", mode="manual", dedupe_key="m")
        db.add(pub)
        db.flush()
        stale = get_settings().data_dir / "exports" / f"pub_{pub.id}_tiktok"
        stale.mkdir(parents=True)
        for name in ("capa.jpg", "legendas.srt", "clipador_999.mp4"):  # restos de um corte apagado
            (stale / name).write_bytes(b"velho")
        out = build_manual_package(pub, db.get(Clip, cid))
    assert sorted(p.name for p in out.iterdir()) == [f"clipador_{cid}.mp4", "texto.txt"]


def test_deleting_a_clip_removes_its_manual_packages(logged, tiny_video):
    from clipador.publish.scheduler import build_manual_package

    pid = _project(logged)
    cid = _clip_row(pid, output=tiny_video)
    with session_scope() as db:
        pub = Publication(clip_id=cid, platform="youtube", mode="manual", dedupe_key="d")
        db.add(pub)
        db.flush()
        folder = build_manual_package(pub, db.get(Clip, cid))
    assert folder.exists()
    assert logged.delete(f"/api/clips/{cid}").status_code == 200
    assert not folder.exists()


# ============================================================================ api-geral:F2, F9 (plano do corte)
@pytest.mark.parametrize("plan", [
    {"hook": "texto"}, {"captions": "x"}, {"fps": "x"}, {"words": [{"t0": 1, "text": "oi"}]}, {"split": "abc"},
    {"silence": "x"}, {"layout": ["fill"]}, {"zooms": [{"t": "a"}]}, {"crop": {"keyframes": [[0, "meio"]]}},
    {"audio": {"gain_db": "alto"}}, {"cover_t": float("inf")}, {"texts": "oi"},
])
def test_plan_patch_with_wrong_types_is_refused_and_nothing_is_saved(logged, plan):
    import json

    pid = _project(logged)
    cid = _clip_row(pid, plan={"layout": "fill", "hook": None, "captions": {"style": "frase"}})
    with session_scope() as db:
        before = dict(db.get(Clip, cid).plan)
    r = logged.patch(f"/api/clips/{cid}", content=json.dumps({"plan": plan}),  # json do Python aceita Infinity
                     headers={"content-type": "application/json"})
    assert r.status_code == 400, r.text
    with session_scope() as db:
        assert db.get(Clip, cid).plan == before
    assert logged.get("/api/clips").status_code == 200


def test_meta_patch_with_wrong_types_is_refused(logged):
    cid = _clip_row(_project(logged))
    assert logged.patch(f"/api/clips/{cid}", json={"meta": {"youtube": "x"}}).status_code == 400
    ok = logged.patch(f"/api/clips/{cid}", json={"meta": {"youtube": {"title": "Título", "hashtags": ["a"]}}})
    assert ok.status_code == 200 and ok.json()["meta"]["youtube"]["title"] == "Título"


def test_clip_list_survives_a_plan_saved_with_wrong_types_before_the_fix(logged):
    pid = _project(logged)
    _clip_row(pid, plan={"hook": "texto", "captions": "x"})
    r = logged.get("/api/clips")
    assert r.status_code == 200 and r.json()[0]["hook_text"] == ""


def test_valid_plan_patch_still_works(logged):
    cid = _clip_row(_project(logged), plan={"layout": "fill", "hook": None, "captions": {"style": "frase"}})
    r = logged.patch(f"/api/clips/{cid}", json={"plan": {
        "hook": {"text": "TRÊS DE UMA VEZ", "start": 0, "end": 4, "position": 0.2, "uppercase": True},
        "fps": "60", "words": [{"t0": 0.1, "t1": 0.5, "text": "oi"}], "zooms": [], "sfx": [],
        "audio": {"gain_db": 2, "bleep": {"mode": "beep", "until": 7}}}})
    assert r.status_code == 200, r.text
    plan = r.json()["plan"]
    assert plan["fps"] == 60 and plan["hook"]["text"] == "TRÊS DE UMA VEZ" and plan["words"][0]["t1"] == 0.5


# ============================================================================ api-geral:F4 (live x projeto)
def test_project_with_a_live_recording_cannot_be_deleted_and_raw_files_go_with_it(logged):
    from clipador import live

    pid = _project(logged)
    sid = logged.post("/api/lives", json={"project_id": pid, "title": "Live", "rights_confirmed": True}).json()["id"]
    raw = live.session_dir(sid) / "seg-0000.webm"
    raw.write_bytes(b"x" * 5000)
    r = logged.delete(f"/api/projects/{pid}")
    assert r.status_code == 409 and "Pare a gravação" in r.json()["detail"]
    assert logged.post(f"/api/lives/{sid}/heartbeat", json={"elapsed": 5}).status_code == 200  # segue gravando
    assert logged.post(f"/api/lives/{sid}/stop", json={"elapsed": 6}).status_code == 200
    assert logged.delete(f"/api/projects/{pid}").status_code == 200
    assert not live.session_dir(sid).exists()  # antes: o bruto ficava no disco sem aparecer no painel


# ============================================================================ api-geral:F5 (uso de disco)
def test_storage_usage_counts_live_recordings_and_manual_packages():
    from clipador import storage
    from clipador.config import get_settings

    data = get_settings().data_dir
    (data / "lives" / "8").mkdir(parents=True)
    (data / "lives" / "8" / "seg-0000.webm").write_bytes(b"x" * 5000)
    (data / "exports" / "pub_1_tiktok").mkdir(parents=True)
    (data / "exports" / "pub_1_tiktok" / "clipador_1.mp4").write_bytes(b"x" * 3000)
    usage = storage.storage_usage()
    assert usage["lives_bytes"] == 5000 and usage["exports_bytes"] == 3000 and usage["used_bytes"] >= 8000


# ============================================================================ api-geral:F6, F7, F16 (projeto)
@pytest.mark.parametrize("prefs", [
    {"min_duration": "abc"}, {"fps": "60fps"}, {"intensity": "alta"}, {"priorities": 5}, {"avoid_words": 7},
    {"edit_style": ["cortes"]}, {"clips_per_hour": "x"}, {"publish_delay_hours": "inf"}, {"variant_min_days": "x"},
    {"auto_render": "talvez"}, {"themes": [1, 2]}, {"cam_rect": "x"}, {"glossary": "x"}, {"min_duration": 1e400},
])
def test_project_prefs_with_wrong_types_are_refused(logged, prefs):
    import json

    r = logged.post("/api/projects", content=json.dumps({"name": "P2", "prefs": prefs}),
                    headers={"content-type": "application/json"})
    assert r.status_code == 400, r.text


def test_project_prefs_are_converted_and_empty_values_use_the_default(logged):
    r = logged.post("/api/projects", json={"name": "P", "prefs": {"fps": None, "min_duration": "20",
                                                                   "variant_min_days": "3", "clips_per_hour": 5.6}})
    assert r.status_code == 200, r.text
    prefs = r.json()["prefs"]
    assert prefs["fps"] == 30 and prefs["min_duration"] == 20.0 and prefs["variant_min_days"] == 3
    assert prefs["clips_per_hour"] == 6


def test_bad_variant_days_saved_before_the_fix_do_not_break_scheduling():
    from clipador.publish.scheduler import variant_min_days

    assert variant_min_days(Project(name="x", prefs={"variant_min_days": "x"})) == 7
    assert variant_min_days(Project(name="x", prefs={"variant_min_days": 3})) == 3


@pytest.mark.parametrize("brand", [
    {"captions": {"font": ["Anton"]}}, {"captions": {"style": {"a": 1}}}, {"captions": "abc"},
    {"logo_width": "grande"}, {"accent": "javascript:alert(1)"}, {"captions": {"primary": "red"}},
])
def test_project_brand_with_wrong_types_is_refused(logged, brand):
    assert logged.post("/api/projects", json={"name": "P2", "brand": brand}).status_code == 400


def test_project_brand_values_are_clamped(logged):
    r = logged.post("/api/projects", json={"name": "P", "brand": {"cta_duration": -50, "logo_width": 5000,
                                                                   "accent": "#112233"}})
    brand = r.json()["brand"]
    assert brand["cta_duration"] == 1.0 and brand["logo_width"] == 600 and brand["accent"] == "#112233"


def test_blank_names_and_titles_are_refused(logged):
    assert logged.post("/api/projects", json={"name": "   "}).status_code == 400
    pid = _project(logged)
    assert logged.put(f"/api/projects/{pid}", json={"name": "  "}).status_code == 400
    r = logged.post("/api/lives", json={"project_id": pid, "title": "   ", "rights_confirmed": True})
    assert r.status_code == 400


# ============================================================================ api-geral:F8 (perfil)
def test_profile_overrides_are_type_checked(logged, tiny_video, monkeypatch):
    profiles = logged.get("/api/profiles").json()
    pid = profiles[0]["id"]
    bad = logged.patch(f"/api/profiles/{pid}", json={"overrides": {"duration": "abc", "captions": "x"}})
    assert bad.status_code == 400
    ok = logged.patch(f"/api/profiles/{pid}", json={"overrides": {"duration": {"target": 30}, "pre_roll": 4,
                                                                  "desconhecido": 1}})
    assert ok.status_code == 200 and ok.json()["overrides"] == {"duration": {"target": 30}, "pre_roll": 4}


# ============================================================================ api-geral:F10, F11, F14 (videos)
@pytest.mark.parametrize("url", ["https://youtube.com:443/watch?v=x", "https://user@youtube.com/watch?v=x",
                                 "https://WWW.Twitch.tv./videos/1", "http://user:pw@m.youtube.com:8080/x"])
def test_platform_links_cannot_bypass_the_block_with_port_or_user(logged, url):
    pid = _project(logged)
    r = logged.post("/api/videos/import", json={"project_id": pid, "url": url, "rights_confirmed": True})
    assert r.status_code == 400 and "plataformas" in r.json()["detail"]
    with session_scope() as db:
        assert db.scalars(select(Video)).first() is None


@pytest.mark.parametrize("facecam", [{"x": "a", "y": 0, "w": 0.5, "h": 0.5}, {"x": None}, {"x": [1]}])
def test_video_facecam_must_be_numeric(logged, facecam):
    pid = _project(logged)
    with session_scope() as db:
        v = Video(project_id=pid, title="v")
        db.add(v)
        db.flush()
        vid = v.id
    assert logged.patch(f"/api/videos/{vid}", json={"facecam": facecam}).status_code == 400


def test_local_import_of_a_non_video_file_says_the_format_is_wrong(logged, tmp_path):
    ini = tmp_path / "win.ini"
    ini.write_text("[fonts]\n")
    r = logged.post("/api/videos/import", json={"project_id": _project(logged), "local_path": str(ini),
                                                "rights_confirmed": True})
    assert r.status_code == 400 and "Formato não suportado" in r.json()["detail"]


# ============================================================================ api-geral:F12 (valores nao finitos)
def test_non_finite_numbers_in_the_recording_are_422_not_500(logged):
    pid = _project(logged)
    sid = logged.post("/api/lives", json={"project_id": pid, "title": "Live", "rights_confirmed": True}).json()["id"]
    h = {"content-type": "application/json"}
    for path, body in ((f"/api/lives/{sid}/heartbeat", '{"elapsed": NaN}'),
                       (f"/api/lives/{sid}/stop", '{"elapsed": Infinity}'),
                       (f"/api/lives/{sid}/segments",
                        '{"index": 0, "file": "seg-0000.webm", "start": 1e308, "state": "open"}')):
        r = logged.post(path, content=body, headers=h)
        assert r.status_code == 422, (path, r.status_code, r.text)
    live = logged.get(f"/api/lives/{sid}").json()
    assert live["status"] == "recording" and math.isfinite(live["elapsed"] or 0)


# ============================================================================ api-geral:F13 (musica)
def test_music_upload_must_be_real_audio(logged, tiny_video):
    form = {"licensed": "true", "license_note": "licença própria"}
    r = logged.post("/api/music", data=form, files={"file": ("lixo.mp3", b"isto nao e audio" * 50)})
    assert r.status_code == 400 and logged.get("/api/music").json() == []
    ok = logged.post("/api/music", data=form, files={"file": ("trilha.m4a", tiny_video.read_bytes())})
    assert ok.status_code == 200, ok.text


# ============================================================================ api-geral:F14 (mensagens)
def test_missing_publication_is_404_on_every_action(logged):
    for action in ("approve", "retry", "to-manual", "cancel"):
        assert logged.post(f"/api/publications/999999/{action}").status_code == 404
    assert logged.post("/api/publications/999999/mark-posted", json={}).status_code == 404


def test_adjusting_a_cancelled_mark_says_it_was_undone(logged):
    pid = _project(logged)
    sid = logged.post("/api/lives", json={"project_id": pid, "title": "Live", "rights_confirmed": True}).json()["id"]
    n = logged.post(f"/api/lives/{sid}/marks", json={"t": 30}).json()["mark"]["n"]
    logged.delete(f"/api/lives/{sid}/marks/{n}")
    r = logged.patch(f"/api/lives/{sid}/marks/{n}", json={"before": 10})
    assert r.status_code == 409 and "desfeito" in r.json()["detail"]


def test_pasted_instagram_token_rejected_by_meta_blames_the_token(logged, monkeypatch):
    from clipador.publish import instagram
    from clipador.publish.base import PublishError

    def refuse(token, http):
        raise PublishError("O acesso ao Instagram expirou ou foi revogado. Reconecte a conta.", auth=True)

    monkeypatch.setattr(instagram, "extend_token", refuse)
    r = logged.post("/api/accounts/instagram/token", json={"token": "x" * 40})
    assert r.status_code == 400 and "token colado" in r.json()["detail"] and "Reconecte" not in r.json()["detail"]


def test_reference_refresh_without_key_points_to_the_settings_screen(logged):
    r = logged.post("/api/references/refresh", json={"game": "Valorant"})
    assert r.status_code == 400 and "Configurações" in r.json()["detail"]
    assert "CLIPADOR_" not in r.json()["detail"]


# ============================================================================ api-geral:F15 (nomes das tarefas)
def test_live_jobs_have_readable_labels(logged):
    from clipador.api.system import JOB_LABELS
    from clipador.jobs.queue import HANDLERS

    real = [t for t, spec in HANDLERS.items() if spec.func.__module__.startswith("clipador.")]  # sem os de teste
    assert {"live.segment", "live.mark", "live.orphan_check", "live.raw_cleanup"} <= set(real)
    assert [t for t in real if t not in JOB_LABELS] == []


# ============================================================================ api-geral:F16, F17 (publicacoes)
def test_publication_fields_are_validated(logged, tiny_video):
    pid = _project(logged)
    cid = _clip_row(pid, output=tiny_video)
    far = logged.post("/api/publications", json={"clip_id": cid, "platform": "tiktok", "mode": "manual",
                                                 "scheduled_at": "9999-12-31T23:59:00Z"})
    assert far.status_code == 400
    r = logged.post("/api/publications", json={"clip_id": cid, "platform": "tiktok", "mode": "manual",
                                               "options": {"privacy_level": "SELF_ONLY", "qualquer": [1, 2, 3]}})
    assert r.status_code == 200, r.text
    pub = r.json()
    assert pub["options"] == {"privacy_level": "SELF_ONLY"}
    bad = logged.patch(f"/api/publications/{pub['id']}", json={"options": {"privacy_level": [1]}})
    assert bad.status_code == 400
    js = logged.post(f"/api/publications/{pub['id']}/mark-posted", json={"url": "javascript:alert(1)"})
    assert js.status_code == 400
    ok = logged.post(f"/api/publications/{pub['id']}/mark-posted", json={"url": "https://tiktok.com/@a/video/1"})
    assert ok.status_code == 200


def test_notifications_and_music_ids_are_checked(logged):
    with session_scope() as db:
        for i in range(3):
            db.add(Notification(level="info", title=f"n{i}"))
    assert len(logged.get("/api/notifications", params={"limit": -1}).json()) == 1
    assert logged.post("/api/notifications/999999/read").status_code == 404
    assert logged.delete("/api/music/999999").status_code == 404


def test_cancelling_a_queued_publication_also_cancels_its_job(logged, tiny_video):
    from clipador.jobs.queue import enqueue

    cid = _clip_row(_project(logged), output=tiny_video)
    with session_scope() as db:
        pub = Publication(clip_id=cid, platform="youtube", mode="api", status="queued", dedupe_key="q")
        db.add(pub)
        db.flush()
        pub_id = pub.id
        job_id = enqueue(db, "publication.publish", {"publication_id": pub_id}, dedupe_key=f"publish:{pub_id}").id
    assert logged.post(f"/api/publications/{pub_id}/cancel").status_code == 200
    with session_scope() as db:
        assert db.get(Job, job_id).status == "cancelled"
        assert db.get(Publication, pub_id).status == "cancelled"
    again = logged.post(f"/api/publications/{pub_id}/cancel")
    assert again.status_code == 409
    with session_scope() as db:
        assert db.get(Publication, pub_id).dedupe_key.count(":cancelled:") == 1


# ============================================================================ api-geral:F18 (senha)
def test_password_change_logs_out_other_sessions_and_is_throttled(client):
    from fastapi.testclient import TestClient

    from clipador.main import app

    assert client.post("/api/auth/setup", json={"username": "admin", "password": "senha-forte-123"}).status_code == 200
    with TestClient(app) as other:
        assert other.post("/api/auth/login", json={"username": "admin", "password": "senha-forte-123"}).status_code == 200
        assert other.get("/api/projects").status_code == 200
        r = client.post("/api/auth/password", json={"current": "senha-forte-123", "new": "outra-senha-456"})
        assert r.status_code == 200
        assert client.get("/api/projects").status_code == 200  # a sessao que trocou continua
        assert other.get("/api/projects").status_code == 401  # a outra caiu
    codes = [client.post("/api/auth/password", json={"current": "errada-000", "new": "x" * 10}).status_code
             for _ in range(8)]
    assert codes[0] == 400 and codes[-1] == 429


# ============================================================================ api-geral:F19 (tarefa orfa)
def test_deleting_a_video_does_not_wait_for_a_job_whose_worker_is_gone(logged):
    import subprocess
    import sys

    pid = _project(logged)
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                          text=True).stdout.strip()
    with session_scope() as db:
        v = Video(project_id=pid, title="v")
        db.add(v)
        db.flush()
        vid = v.id
        job = Job(type="video.analyze", payload={"video_id": vid}, status="running", video_id=vid,
                  locked_by=f"{socket.gethostname()}:{dead}:heavy", heartbeat_at=utcnow(), started_at=utcnow())
        db.add(job)
        db.flush()
        job_id = job.id
    t = time.monotonic()
    assert logged.delete(f"/api/videos/{vid}").status_code == 200
    assert time.monotonic() - t < 5  # antes: 15 s esperando um processo que nao existe
    with session_scope() as db:
        assert db.get(Job, job_id).status == "cancelled"


def test_worker_alive_detection():
    from clipador.jobs.queue import worker_alive

    assert worker_alive(f"{socket.gethostname()}:{os.getpid()}:heavy") is True
    assert worker_alive("worker-sem-formato") is None
    assert worker_alive(f"outra-maquina:{os.getpid()}:heavy") is None


# ============================================================================ biblioteca:F6, F8 (camera)
def test_camera_plus_game_keeps_the_game_window_off_the_webcam(tiny_video):
    from clipador.media.ffmpeg import probe
    from clipador.media.reframe import OUT_H, OUT_W, analyze_framing, outside_rect, window_fraction

    info = probe(tiny_video)
    cam = {"x": 0.74, "y": 0.593, "w": 0.24, "h": 0.37, "project": True}
    for cam_h in (520, 730, 960):
        framing = analyze_framing(tiny_video, info, 0.0, 14.0, facecam=cam, split_cam_h=cam_h)
        assert framing.layout == "facecam_split"
        assert framing.reason.startswith("Câmera marcada no projeto")  # antes: "Facecam detectada"
        win = window_fraction(OUT_W / (OUT_H - cam_h), info)
        lo, hi = outside_rect(win, cam)
        assert all(x + win / 2 <= cam["x"] + 1e-6 for _, x in framing.keyframes), (cam_h, framing.keyframes)
        assert hi == pytest.approx(cam["x"] - win / 2)
    # camera no meio do quadro: nao ha lado livre e o motivo avisa
    assert outside_rect(0.6, {"x": 0.35, "w": 0.3}) is None


def test_long_cut_description_ends_at_a_sentence():
    from clipador.ai.metadata import heuristic_metadata, whole_sentences

    text = ("Boa noite chat, bora pra mais uma live. Hoje é ranqueada até subir. Deixa eu ajeitar aqui o volume do "
            "jogo que tá muito alto. Primeira partida, vamos com calma, pegando os itens do lado esquerdo. Chat, "
            "alguém sabe se esse mapa novo vale a pena? Olha esse cara parado ali.")
    assert whole_sentences(text, 240).endswith("lado esquerdo.")
    meta = heuristic_metadata(title="Live", transcript=text, game="CS2", kind_label="Jogada", language="pt",
                              fmt="horizontal")
    assert meta["youtube"]["description"].split("\n")[0].endswith(".")


def test_layout_reason_warns_when_the_camera_was_not_found(tiny_video):
    from clipador.editing import no_camera_note
    from clipador.media.ffmpeg import probe

    info = probe(tiny_video)
    assert "Câmera do streamer não encontrada" in no_camera_note(None, "fill", info)
    assert no_camera_note({"x": 0.7, "y": 0.6, "w": 0.2, "h": 0.3}, "facecam_split", info) == ""


# ============================================================================ achado no reteste (biblioteca:F1)
def test_a_finished_render_does_not_mark_the_video_ready_while_a_new_selection_waits(logged):
    from clipador import pipeline
    from clipador.jobs.queue import enqueue

    pid = _project(logged)
    cid = _clip_row(pid)
    with session_scope() as db:
        clip = db.get(Clip, cid)
        v = db.get(Video, clip.video_id)
        v.status, v.stage = "processing", "select"
        enqueue(db, "video.select", {"video_id": v.id}, video_id=v.id)
        vid = v.id
    pipeline._after_render(vid, "Live", cid, "review")  # o corte longo terminou de renderizar
    with session_scope() as db:
        assert db.get(Video, vid).status == "processing"  # antes: "ready" com a selecao ainda na fila
