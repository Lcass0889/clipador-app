"""Elementos trazidos do OpenShorts e do AutoClip (ambos MIT):

- clipes que os espectadores fizeram da VOD na Twitch como sinal de seleção (OpenShorts, twitch_signals.py);
- a IA cita linhas numeradas da transcrição em vez de calcular segundos (AutoClip, highlights.py);
- o caminho da câmera nunca desliza atravessando uma troca de cena (AutoClip, reframe/scenes.py).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import numpy as np
import pytest

from clipador import twitch
from clipador.ai import selection
from clipador.ai.selection import SelectionPrefs, resolve_span, select_clips
from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals
from clipador.media.ffmpeg import probe
from clipador.media.reframe import _camera_path, analyze_framing, detect_shot_starts, shot_keyframes

RATE = 4


# ----------------------------------------------------------------------------- Twitch: funcoes puras
def test_vod_links_are_recognised_and_clip_or_channel_links_are_not():
    assert twitch.parse_vod_id("https://www.twitch.tv/videos/2299123456") == "2299123456"
    assert twitch.parse_vod_id("twitch.tv/videos/2299123456?t=1h2m3s") == "2299123456"
    assert twitch.parse_vod_id("https://m.twitch.tv/gaules/v/2299123456") == "2299123456"
    assert twitch.parse_vod_id("v2299123456") == "2299123456"
    assert twitch.parse_vod_id("2299123456") == "2299123456"
    for bad in ("https://clips.twitch.tv/FunnyClipSlug", "https://www.twitch.tv/gaules/clip/AbcDef",
                "https://www.twitch.tv/gaules", "https://youtube.com/videos/2299123456", "", None, "12"):
        assert twitch.parse_vod_id(bad) is None, bad
    assert twitch.parse_helix_duration("3h2m1s") == 3 * 3600 + 2 * 60 + 1
    assert twitch.parse_helix_duration("45m") == 2700 and twitch.parse_helix_duration("") == 0


def test_clips_move_into_the_time_of_the_imported_piece_of_the_vod():
    clips = [{"start": 3600.0, "duration": 30, "views": 10},  # 1 h na VOD = 0 s no arquivo que comeca em 1 h
             {"start": 3590.0, "duration": 30, "views": 5},  # meio dentro do arquivo: fica, preso ao inicio
             {"start": 3500.0, "duration": 30, "views": 99},  # antes do arquivo
             {"start": 3600.0 + 1790.0, "duration": 30, "views": 3}]  # meio depois do fim (arquivo de 30 min)
    out = twitch.shift_clips(clips, 3600.0, 1800.0)
    assert out == [{"start": 0.0, "end": 20.0, "views": 5}, {"start": 0.0, "end": 30.0, "views": 10}]


def test_overlapping_viewer_clips_become_one_moment():
    clips = [{"start": 100.0, "end": 130.0, "views": 50}, {"start": 104.0, "end": 134.0, "views": 400},
             {"start": 132.0, "end": 160.0, "views": 1},  # encosta no anterior (ate 3 s): mesmo momento
             {"start": 600.0, "end": 630.0, "views": 80}]
    spans = twitch.hot_spans(clips)
    assert [(s["start"], s["end"], s["clips"], s["views"]) for s in spans] == [(100.0, 160.0, 3, 451),
                                                                              (600.0, 630.0, 1, 80)]
    assert spans[0]["top"] == (104.0, 134.0)  # o trecho do clipe mais visto
    assert twitch.heat_score(451, 3) > twitch.heat_score(80, 1) > twitch.heat_score(0, 1) == 45.0
    assert twitch.heat_score(10 ** 9, 50) <= 100


# ----------------------------------------------------------------------------- Twitch: API Helix (simulada)
def _configure(monkeypatch):
    from clipador import settings_store

    monkeypatch.setenv("CLIPADOR_TWITCH_CLIENT_ID", "cid-teste")
    monkeypatch.setenv("CLIPADOR_TWITCH_CLIENT_SECRET", "segredo-teste")
    settings_store.reload_settings()


def _helix(seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "id.twitch.tv":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert request.headers["Client-Id"] == "cid-teste" and request.headers["Authorization"] == "Bearer tok"
        if request.url.path == "/helix/videos":
            if request.url.params["id"] != "777000111":
                return httpx.Response(200, json={"data": []})
            return httpx.Response(200, json={"data": [{
                "id": "777000111", "user_id": "42", "user_name": "Gaules", "title": "VALORANT com o chat",
                "created_at": "2026-11-10T20:00:00Z", "duration": "5h10m0s"}]})
        if request.url.path == "/helix/clips":
            assert request.url.params["broadcaster_id"] == "42"
            if "after" not in request.url.params:
                return httpx.Response(200, json={"data": [
                    {"video_id": "777000111", "vod_offset": 4000, "duration": 30.0, "view_count": 900},
                    {"video_id": "999", "vod_offset": 10, "duration": 30.0, "view_count": 5000},  # outra live
                    {"video_id": "777000111", "vod_offset": None, "duration": 30.0, "view_count": 70},  # sem VOD
                ], "pagination": {"cursor": "pagina2"}})
            return httpx.Response(200, json={"data": [
                {"video_id": "777000111", "vod_offset": 12000, "duration": 25.5, "view_count": 12}],
                "pagination": {}})
        return httpx.Response(404)
    return handler


def test_viewer_clips_are_read_from_helix_with_an_app_token(monkeypatch):
    _configure(monkeypatch)
    seen: list[httpx.Request] = []
    with httpx.Client(transport=httpx.MockTransport(_helix(seen))) as client:
        got = twitch.fetch_viewer_clips("777000111", client=client)
    assert got["vod"]["channel"] == "Gaules" and got["vod"]["duration"] == 5 * 3600 + 600
    assert got["clips"] == [{"start": 4000.0, "duration": 30.0, "views": 900},
                            {"start": 12000.0, "duration": 25.5, "views": 12}]
    token = seen[0]
    assert token.method == "POST" and b"grant_type=client_credentials" in token.content
    clips_calls = [r for r in seen if r.url.path == "/helix/clips"]
    assert clips_calls[0].url.params["started_at"] == "2026-11-10T20:00:00Z" and len(clips_calls) == 2

    with httpx.Client(transport=httpx.MockTransport(_helix([]))) as client:
        with pytest.raises(twitch.TwitchError, match="não encontrou essa VOD"):
            twitch.fetch_viewer_clips("123456789", client=client)

    refused = httpx.MockTransport(lambda r: httpx.Response(400, json={"message": "invalid client"}))
    with httpx.Client(transport=refused) as client:
        with pytest.raises(twitch.TwitchError, match="recusou o ID ou a chave"):
            twitch.fetch_viewer_clips("777000111", client=client)


def test_without_twitch_keys_nothing_is_called():
    assert not twitch.configured()
    with pytest.raises(twitch.TwitchError, match="Configure o ID e a chave"):
        twitch.fetch_viewer_clips("777000111")


def test_api_attaches_and_removes_the_viewer_clips_of_a_video(logged, monkeypatch):
    from clipador.db import session_scope
    from clipador.models import Video

    pid = logged.post("/api/projects", json={"name": "Gaules"}).json()["id"]
    with session_scope() as db:
        v = Video(project_id=pid, title="Live", status="ready", duration=1800.0)
        db.add(v)
        db.flush()
        vid = v.id

    r = logged.post(f"/api/videos/{vid}/twitch-clips", json={"url": "https://www.twitch.tv/videos/777000111"})
    assert r.status_code == 400 and "Configure o ID" in r.json()["detail"]
    r = logged.post(f"/api/videos/{vid}/twitch-clips", json={"url": "https://clips.twitch.tv/Slug"})
    assert r.status_code == 400 and "link da VOD" in r.json()["detail"]

    def fake(vod_id, **kw):
        assert vod_id == "777000111"
        return {"vod": {"id": vod_id, "title": "Live", "channel": "Gaules", "duration": 5 * 3600.0},
                "clips": [{"start": 3700.0, "duration": 30, "views": 300}, {"start": 3710.0, "duration": 30, "views": 20},
                          {"start": 100.0, "duration": 30, "views": 999}]}

    monkeypatch.setattr(twitch, "fetch_viewer_clips", fake)
    r = logged.post(f"/api/videos/{vid}/twitch-clips",
                    json={"url": "twitch.tv/videos/777000111", "offset": 3600})
    assert r.status_code == 200, r.text
    tw = r.json()["twitch"]
    assert (tw["clipes"], tw["clipes_na_vod"], tw["momentos"], tw["visualizacoes"]) == (2, 3, 1, 320)
    assert r.json()["video"]["summary"]["twitch"]["canal"] == "Gaules"
    from clipador.config import get_settings

    vdir = get_settings().videos_dir / str(vid)
    assert twitch.load(vdir) == [{"start": 100.0, "end": 130.0, "views": 300},
                                 {"start": 110.0, "end": 140.0, "views": 20}]
    r = logged.post(f"/api/videos/{vid}/twitch-clips", json={"url": "777000111", "offset": 6 * 3600})
    assert r.status_code == 400 and "passa do fim da VOD" in r.json()["detail"]

    assert "twitch" not in logged.delete(f"/api/videos/{vid}/twitch-clips").json()["video"]["summary"]
    assert twitch.load(vdir) == [] and not (vdir / twitch.FILE_NAME).exists()


# ----------------------------------------------------------------------------- Twitch: na selecao
def _quiet_signals(total: float) -> Signals:
    n = int(total * RATE)
    return Signals(rate=RATE, rms_db=np.full(n, -40.0, np.float32), motion=np.full(n, 2.0, np.float32),
                   cols=np.zeros((n, 32), np.float32), brightness=np.full(n, 90, np.float32),
                   cuts=np.zeros(0, np.float32))


def _chatter(total: float, every: float = 5.0) -> Transcript:
    segs = []
    for i, start in enumerate(np.arange(1.0, total - 5, every)):
        words, t = [], float(start)
        for w in "a gente tá conversando aqui.".split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += 0.35
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": "a gente tá conversando aqui.",
                     "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


def test_moment_clipped_by_viewers_is_chosen_even_without_any_peak(monkeypatch):
    """Um lance silencioso (sem grito, sem movimento a mais) que o publico clipou entra no corte."""
    from clipador.ai.llm import LLMInfo

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("none", "", False))
    total = 900.0
    tr, sig = _chatter(total), _quiet_signals(total)
    viewer = [{"start": 400.0, "end": 430.0, "views": 1200}, {"start": 404.0, "end": 434.0, "views": 80},
              {"start": 700.0, "end": 730.0, "views": 3}]
    prefs = SelectionPrefs(min_duration=15, max_duration=45, max_clips=3)
    chosen, info = select_clips(tr, sig, prefs, viewer_clips=viewer)
    assert info["clipes_espectadores"] == 3 and info["momentos_espectadores"] == 2
    hot = [c for c in chosen if c.source == "espectadores"]
    assert hot, [(c.source, c.start, c.end) for c in chosen]
    best = next(c for c in hot if c.start <= 415 <= c.end)
    assert "2 espectadores cliparam este momento na Twitch (1280 visualizações)" in best.reason
    assert best.signals["espectadores"] == 2 and best.signals["visualizacoes"] == 1280
    assert 15 <= best.duration <= 45

    alone, _ = select_clips(tr, sig, prefs)  # sem os clipes do publico, nada aponta para esse trecho
    assert not any(c.source == "espectadores" for c in alone)


def test_viewer_clip_on_a_streamer_request_is_noted_not_duplicated(monkeypatch):
    from clipador.ai.llm import LLMInfo

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("none", "", False))
    total = 300.0
    tr = _chatter(total)
    words = [{"t0": 150.0, "t1": 150.3, "text": "clipa", "p": 1.0}, {"t0": 150.35, "t1": 150.7, "text": "isso!", "p": 1.0}]
    tr.segments.append({"id": 999, "start": 150.0, "end": 150.7, "text": "clipa isso!", "words": words})
    tr.segments.sort(key=lambda s: s["start"])
    chosen, _ = select_clips(tr, _quiet_signals(total), SelectionPrefs(min_duration=15, max_duration=45, max_clips=3),
                             viewer_clips=[{"start": 120.0, "end": 150.0, "views": 40}])
    cmd = [c for c in chosen if c.source == "comando"]
    assert len(cmd) == 1 and "1 espectador clipou este momento na Twitch" in cmd[0].reason
    assert not any(c.source == "espectadores" and c.start < 150 and c.end > 120 for c in chosen)


def test_llm_sees_numbered_lines_and_the_viewer_moments(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"], seen["schema"] = user, schema
        return {"clips": []}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _chatter(120.0)
    selection._llm_candidates(tr, [], SelectionPrefs(), "Valorant", 120.0, 3,
                              viewer=[{"start": 30.0, "end": 60.0, "views": 50, "clips": 2}])
    assert "L0 [0:01.0 → " in seen["user"] and "L3 [0:16.0 → " in seen["user"]
    assert "first_line e last_line" in seen["user"]
    assert "0:30.0 a 1:00.0: 2 espectadores cliparam este momento na Twitch (50 visualizações)" in seen["user"]
    item = seen["schema"]["properties"]["clips"]["items"]
    assert {"first_line", "last_line"} <= set(item["required"])


# ----------------------------------------------------------------------------- linhas numeradas
def test_cited_lines_override_seconds_that_do_not_match():
    segs = [{"start": 10.0 * i, "end": 10.0 * i + 4.0, "text": f"fala {i}"} for i in range(20)]
    shown = set(range(20))
    # a IA citou as linhas 5 a 7 (50 s a 74 s) mas errou a conta dos segundos
    assert resolve_span({"first_line": 5, "last_line": 7, "start": 150, "end": 170}, segs, shown, 300) == \
        ((50.0, 74.0), True)
    # segundos que concordam e so alargam (lance sem fala antes da primeira linha) ficam
    assert resolve_span({"first_line": 5, "last_line": 7, "start": 44, "end": 76}, segs, shown, 300) == \
        ((44.0, 76.0), False)
    # alargar demais (mais de 20 s alem das falas) nao vale: ficam as linhas
    assert resolve_span({"first_line": 5, "last_line": 7, "start": 20, "end": 80}, segs, shown, 300)[0] == (50.0, 74.0)
    # linha fora da janela mostrada, invertida ou ausente: ficam os segundos
    assert resolve_span({"first_line": 5, "last_line": 7, "start": 150, "end": 170}, segs, {1, 2}, 300) == \
        ((150.0, 170.0), False)
    assert resolve_span({"first_line": 7, "last_line": 5, "start": 150, "end": 170}, segs, shown, 300)[0] == (150, 170)
    assert resolve_span({"start": 150, "end": 170}, segs, shown, 300) == ((150.0, 170.0), False)
    # sem segundos validos, as linhas bastam
    assert resolve_span({"first_line": 2, "last_line": 3, "start": "x"}, segs, shown, 300) == ((20.0, 34.0), True)
    assert resolve_span({"first_line": 2, "last_line": 3}, segs, shown, 300) == ((20.0, 34.0), False)
    assert resolve_span({}, segs, shown, 300) == (None, False)


def test_llm_candidate_uses_the_cited_lines(monkeypatch):
    def fake(system, user, schema, **kw):
        return {"clips": [{"first_line": 4, "last_line": 7, "start": 500.0, "end": 520.0, "kind": "jogada",
                           "title": "t", "hook_text": "", "reason": "r", "score": 70}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _chatter(120.0)
    stats: dict = {}
    out = selection._llm_candidates(tr, [], SelectionPrefs(), "", 120.0, 3, stats=stats)
    assert [(c.start, c.end) for c in out] == [(tr.segments[4]["start"], tr.segments[7]["end"])]
    assert stats["tempos_pela_linha"] == 1


# ----------------------------------------------------------------------------- camera por tomada
def test_shot_starts_are_isolated_jumps_in_frame_difference():
    change = np.full(60, 2.0)
    change[20] = 60.0  # troca de cena
    change[40] = 15.0  # movimento forte, mas abaixo do minimo
    change[1] = 80.0  # cedo demais (tomada de menos de 0,6 s)
    assert detect_shot_starts(change) == [20]


def test_camera_jumps_at_a_scene_change_instead_of_sliding():
    n = 50
    target = np.where(np.arange(n) < 25, 0.15, 0.85)
    conf = np.ones(n)
    win = 0.316
    sliding = _camera_path(target, conf, win)
    assert any(0.3 < x < 0.7 for x in sliding[25:45])  # sem a troca de cena, a camera atravessa o meio da tela
    path = _camera_path(target, conf, win, [25])
    assert path[24] < 0.2 and path[25] > 0.8
    times = (np.arange(n) + 1) / 5
    keys = shot_keyframes(times, path, [(0, 25), (25, n)])
    hold = [k for k in keys if 0.2 < k[1] < 0.8]
    assert hold == []
    t_before = max(t for t, x in keys if x < 0.5)
    t_after = min(t for t, x in keys if x > 0.5)
    assert 0 < t_after - t_before <= 0.06 and t_after == pytest.approx(times[25])


@pytest.fixture(scope="module")
def scene_cut_video(tmp_path_factory) -> Path:
    """10 s: ate 4 s a acao fica a esquerda; em 4 s troca a cena (outra cor de fundo) e a acao vai para a direita."""
    out = tmp_path_factory.mktemp("cena") / "cena.mp4"
    vf = ("color=c=0x203040:s=640x360:r=30:d=10,"
          "drawbox=x=0:y=0:w=640:h=360:color=0x806040:t=fill:enable='gte(t,4)'[bg];"
          "color=c=yellow:s=60x60:r=30:d=10[box];"
          "[bg][box]overlay=x='if(lt(t,4),60,520)+30*sin(t*5)':y=150:eval=frame,format=yuv420p[v]")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", vf, "-map", "[v]",
                    "-c:v", "libx264", "-preset", "ultrafast", "-t", "10", str(out)], check=True)
    return out


def test_framing_on_real_video_cuts_with_the_scene(scene_cut_video):
    info = probe(scene_cut_video)
    framing = analyze_framing(scene_cut_video, info, 0.0, 10.0, preferred="fill")
    keys = framing.keyframes
    assert "troca de cena" in framing.reason, framing.reason
    left = [(t, x) for t, x in keys if t < 3.8]
    right = [(t, x) for t, x in keys if t > 4.4]
    assert left and right and max(x for _, x in left) < 0.3 and min(x for _, x in right) > 0.7, keys
    # entre o ultimo ponto da esquerda e o primeiro da direita a camera nao passeia pelo meio da tela
    crossing = [(a, b) for a, b in zip(keys, keys[1:]) if a[1] < 0.5 < b[1]]
    assert len(crossing) == 1 and crossing[0][1][0] - crossing[0][0][0] <= 0.06, keys
