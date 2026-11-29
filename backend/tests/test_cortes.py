"""Cortes de lives: chat como sinal, glossario, quantidade por hora, camera fixa do projeto e creditos."""

from __future__ import annotations

import json

import numpy as np
import pytest

from clipador import chat
from clipador.ai.transcribe import Transcript
from tests.conftest import run_queue


# ----------------------------------------------------------------------------- leitura do chat
def test_chat_files_from_the_common_exporters_are_read():
    twitch = json.dumps({"video": {"id": "1"}, "comments": [
        {"content_offset_seconds": 12.5, "message": {"body": "KEKW"}},
        {"content_offset_seconds": 3.0, "message": {"body": "oi chat"}},
        {"content_offset_seconds": "x", "message": {"body": "sem tempo"}}]}).encode()
    msgs, fmt = chat.parse_chat(twitch)
    assert fmt == "TwitchDownloader" and msgs == [(3.0, "oi chat"), (12.5, "KEKW")]

    downloader = json.dumps([{"time_in_seconds": -4, "message": "antes da live"},
                             {"time_in_seconds": 61.2, "message": "kkkkkk"}]).encode()
    assert chat.parse_chat(downloader) == ([(61.2, "kkkkkk")], "chat-downloader")

    line = {"replayChatItemAction": {"videoOffsetTimeMsec": "90500", "actions": [{"addChatItemAction": {"item": {
        "liveChatTextMessageRenderer": {"message": {"runs": [{"text": "que isso "}, {"emoji": {
            "shortcuts": [":joy:"]}}]}}}}}]}}
    ytdlp = (json.dumps(line) + "\n" + json.dumps({"x": 1}) + "\n").encode()
    assert chat.parse_chat(ytdlp) == ([(90.5, "que isso :joy:")], "yt-dlp live_chat")

    text = "[0:01:05] fulano: KKKKKKKK\n[1:00:00] ciclano: GG\nlinha sem horario\n".encode()
    assert chat.parse_chat(text) == ([(65.0, "fulano: KKKKKKKK"), (3600.0, "ciclano: GG")], "texto")

    for bad in (b"", b"   ", b"nada aqui", json.dumps({"comments": []}).encode()):
        with pytest.raises(chat.ChatError):
            chat.parse_chat(bad)


def test_clock_time_logs_are_shifted_to_the_start_of_the_video():
    msgs = [(21 * 3600 + 5, "a"), (21 * 3600 + 65, "b")]  # [21:00:05] ... hora do relogio
    assert chat.align_to_video(msgs, 3600.0) == [(0.0, "a"), (60.0, "b")]
    assert chat.align_to_video([(10.0, "a")], 3600.0) == [(10.0, "a")]  # ja e tempo da live


def test_chat_burst_with_laughter_becomes_a_signal_ahead_of_the_messages():
    rate, duration = 4, 900.0
    rng = np.random.default_rng(1)
    msgs = [(float(t), "msg normal") for t in np.sort(rng.uniform(0, duration, 900))]
    msgs += [(408.0 + i * 0.1, "KKKKKKKKK") for i in range(80)]  # o chat explode alguns segundos depois do lance
    sig = chat.chat_signal(sorted(msgs), duration, rate)
    peak_t = int(np.argmax(sig.activity)) / rate
    assert 385 <= peak_t <= 402, peak_t  # deslocado pelo atraso do chat (o lance foi antes das mensagens)
    info = sig.at(peak_t)
    assert info["chat_msgs_10s"] >= 60 and info["chat_risadas"] >= 0.7
    calm = sig.at(100.0)
    assert calm["chat_excesso"] < 1.0  # flutuacao normal nao conta como reacao (limite da selecao)


def _calm_inputs(duration: float = 900.0):
    from clipador.media.analysis import Signals

    rate = 4
    n = int(duration * rate)
    rng = np.random.default_rng(3)
    sig = Signals(rate=rate, rms_db=(-30 + rng.normal(0, 0.3, n)).astype(np.float32),
                  motion=(5 + rng.normal(0, 0.2, n)).astype(np.float32), cols=np.zeros((n, 32), np.float32),
                  brightness=np.full(n, 90, np.float32), cuts=np.zeros(0, np.float32))
    segs = []
    for i, t in enumerate(np.arange(1.0, duration - 5, 5.0)):
        words = [{"t0": round(t + j * 0.5, 2), "t1": round(t + j * 0.5 + 0.4, 2), "text": w, "p": 1}
                 for j, w in enumerate(["a", "gente", "tá", "conversando", "aqui."])]
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": "a gente tá conversando aqui.",
                     "words": words})
    return sig, Transcript(language="pt", duration=duration, segments=segs)


def test_selection_finds_the_moment_only_the_chat_noticed():
    """Fala calma, audio e imagem sem pico: so o chat mostra que o momento foi engracado."""
    from clipador.ai.selection import SelectionPrefs, select_clips

    sig, tr = _calm_inputs()
    prefs = SelectionPrefs(min_duration=15, max_duration=45, max_clips=3)
    rng = np.random.default_rng(5)
    msgs = [(float(t), "conversa") for t in np.sort(rng.uniform(0, 900, 1200))]
    msgs += [(508.0 + i * 0.08, "KEKW KEKW") for i in range(120)]
    signal = chat.chat_signal(sorted(msgs), 900.0, sig.rate)
    with_chat, info = select_clips(tr, sig, prefs, chat=signal)
    assert info["chat"] is True
    best = max(with_chat, key=lambda c: c.score)
    # o lance aconteceu antes das mensagens (atraso de 5 a 15 s): o corte comeca antes e cobre a explosao do chat
    assert best.start <= 480 and 498 <= best.end <= 512, (best.start, best.end)  # termina perto das mensagens
    assert best.kind == "engracado" and best.signals["chat_risadas"] >= 0.7
    without, _ = select_clips(tr, sig, prefs)
    assert not any(c.start <= 500 <= c.end and c.score >= best.score for c in without)


def test_ai_text_that_does_not_match_the_final_clip_is_rewritten(monkeypatch):
    """Modelo local errando o tempo: o titulo de uma jogada veio para o trecho de uma historia. O texto e
    reescrito a partir da fala do trecho (com o chat dizendo que foi engracado) e o corte perde prioridade."""
    from clipador.ai import selection
    from clipador.ai.selection import Candidate

    sig, tr = _calm_inputs(300.0)
    seg = tr.segments[20]  # um trecho qualquer: "a gente tá conversando aqui."
    seg["text"] = "ontem eu fui no mercado de pijama e a moça do caixa nem riu."
    for w, text in zip(seg["words"], ["ontem", "mercado", "pijama", "caixa", "riu."]):
        w["text"] = text
    wrong = Candidate(start=seg["start"] - 3, end=seg["end"] + 10, kind="jogada", title="Jogada absurda no time inteiro",
                      hook_text="Time inteiro caiu", score=80, source="ia", proposed=(seg["start"] - 3, seg["end"] + 10),
                      signals={"palavras": 30, "chat_risadas": 0.9})
    right = Candidate(start=10, end=30, kind="historia", title="A gente conversando aqui", hook_text="Conversa",
                      score=70, source="ia", proposed=(10, 30), signals={"palavras": 30})
    moved = Candidate(start=200, end=230, kind="fail", title="A gente tá conversando", hook_text="Conversando aqui",
                      score=60, source="ia", proposed=(150, 175), signals={"palavras": 30})
    for c in (wrong, right, moved):
        selection._check_text_fits(c, tr)
    assert wrong.retext and wrong.title == "" and wrong.score == 65 and "reescrito" in wrong.reason
    assert not right.retext and right.title == "A gente conversando aqui" and right.score == 70
    assert moved.retext and moved.score == 60  # mudou de lugar: reescreve, sem punir

    seen = {}

    def fake_llm(system, user, schema, **kw):
        seen["user"] = user
        return {"items": [{"index": 0, "title": "Fui no mercado de pijama", "hook_text": "De pijama no mercado",
                           "kind": "historia"}, {"index": 2, "title": "Conversa", "hook_text": "", "kind": "fail"}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake_llm)
    selection._fill_missing_text([wrong, right, moved], tr, "Valorant")
    assert "muita risada" in seen["user"] and "[1]" not in seen["user"]  # so os que precisam
    assert (wrong.title, wrong.hook_text, wrong.kind) == ("Fui no mercado de pijama", "De pijama no mercado", "historia")
    assert moved.kind == "fail" and right.kind == "historia"


# ----------------------------------------------------------------------------- glossario e quantidade
def test_glossary_fixes_names_and_phrases_keeping_the_timing():
    tr = Transcript(segments=[{"id": 0, "start": 0, "end": 3, "text": "o gaulês falou de clics cloud.", "words": [
        {"t0": 0.0, "t1": 0.2, "text": "o"}, {"t0": 0.2, "t1": 0.7, "text": "gaulês"},
        {"t0": 0.7, "t1": 1.0, "text": "falou"}, {"t0": 1.0, "t1": 1.2, "text": "de"},
        {"t0": 1.2, "t1": 1.6, "text": "clics"}, {"t0": 1.6, "t1": 2.1, "text": "cloud."}]}])
    n = tr.apply_glossary([["Gaulês", "Gaules"], ["clics cloud", "skills Claude"], ["", "x"], ["só um"]])
    words = tr.segments[0]["words"]
    assert n == 2 and [w["text"] for w in words] == ["o", "Gaules", "falou", "de", "skills Claude."]
    assert (words[-1]["t0"], words[-1]["t1"]) == (1.2, 2.1)
    assert tr.segments[0]["text"] == "o Gaules falou de skills Claude."
    assert tr.apply_glossary([]) == 0


def test_long_lives_get_clips_in_proportion_to_their_length():
    from clipador.pipeline import clips_wanted

    assert clips_wanted({"clips_per_video": 6, "clips_per_hour": 6}, 600) == 6  # video curto: por video
    assert clips_wanted({"clips_per_video": 6, "clips_per_hour": 6}, 3 * 3600) == 18
    assert clips_wanted({"clips_per_video": 6, "clips_per_hour": 10}, 12 * 3600) == 60  # teto
    assert clips_wanted({"clips_per_video": 8, "clips_per_hour": 2}, 2 * 3600) == 8  # nunca menos que o base
    assert clips_wanted({"clips_per_video": 6, "clips_per_hour": 0}, 5 * 3600) == 6  # desligado


# ----------------------------------------------------------------------------- creditos
def test_credit_line_names_the_streamer_and_never_claims_to_be_official():
    from clipador.ai.metadata import credit_line, generate_metadata, streamer_url, with_credit

    gaules = {"name": "Gaules", "handle": "@gaules", "platform": "twitch", "official": False}
    assert streamer_url(gaules) == "https://twitch.tv/gaules"
    assert credit_line(gaules, "own") == "🎥 Live completa: Gaules — https://twitch.tv/gaules"
    assert credit_line(gaules, "third_party") == ("Créditos: Gaules — https://twitch.tv/gaules · canal de cortes "
                                                  "não oficial")
    assert credit_line({**gaules, "official": True}, "authorized").endswith("https://twitch.tv/gaules")
    assert credit_line({}, "authorized") == "" and credit_line({"name": "Só nome"}, "own") == ""
    meta = with_credit({"youtube": {"description": "x" * 4490}, "instagram": {"caption": ""}, "tiktok": {}}, "Créditos: A")
    assert meta["youtube"]["description"].endswith("\n\nCréditos: A") and len(meta["youtube"]["description"]) <= 4500
    assert meta["instagram"]["caption"] == "Créditos: A" and meta["tiktok"]["caption"] == "Créditos: A"
    assert with_credit(meta, "Créditos: A") == meta  # nao repete

    out = generate_metadata(title="Ace no último round", hook_text="", reason="", transcript="que isso",
                            game="Valorant", kind_label="Jogada impressionante", language="pt", streamer=gaules,
                            rights="third_party")
    assert out["youtube"]["title"].startswith("Gaules")
    assert out["youtube"]["hashtags"][0] == "gaules" and "Créditos: Gaules" in out["tiktok"]["caption"]


# ----------------------------------------------------------------------------- render
def _pcm(path, sr: int = 16000) -> np.ndarray:
    import subprocess

    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(sr),
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _rms(x: np.ndarray, sr: int, a: float, b: float) -> float:
    seg = x[int(a * sr):int(b * sr)]
    return float(np.sqrt((seg ** 2).mean() + 1e-12))


def _tone(x: np.ndarray, sr: int, a: float, b: float, freq: float) -> float:
    seg = x[int(a * sr):int(b * sr)]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    bins = np.fft.rfftfreq(len(seg), 1 / sr)
    return float(spec[np.argmin(np.abs(bins - freq))] / (spec.mean() + 1e-9))


def test_render_opening_teaser_name_tag_title_bar_and_bleep(tiny_video, tmp_path):
    """Abertura com o pico (o video comeca no evento sonoro de 5 s e depois volta ao inicio), canal do streamer
    na tela o tempo todo, gancho como barra de titulo fixa e bipe no palavrao, com a legenda mascarada."""
    from clipador.editing import bleep_config, nametag_config
    from clipador.media.ffmpeg import probe
    from clipador.media.render import render_clip

    plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]},
            "words": [{"t0": 2.0, "t1": 2.4, "text": "porra"}, {"t0": 2.5, "t1": 3.0, "text": "olha"},
                      {"t0": 5.1, "t1": 5.6, "text": "isso!"}],
            "hook": {"text": "Olha o que aconteceu", "start": 0, "end": 2.6, "persistent": True},
            "teaser": {"enabled": True, "start": 5.0, "end": 7.5, "sfx": "whoosh"},
            "nametag": nametag_config({"streamer": {"handle": "teste", "platform": "twitch"}, "nametag": {"enabled": True}}),
            "audio": {"normalize": True, "bleep": bleep_config("all")}, "cover_t": 3.0}
    result = render_clip(tiny_video, 0.0, 12.0, plan, tmp_path / "t", basename="t")
    out = probe(result.output)
    assert (out.width, out.height) == (1080, 1920) and abs(out.duration - 14.5) < 0.3  # 2,5 s de abertura + 12 s

    sr = 16000
    pcm = _pcm(result.output, sr)
    loud, quiet = _rms(pcm, sr, 0.2, 0.8), _rms(pcm, sr, 1.4, 2.2)
    assert loud > quiet * 4, (loud, quiet)  # a abertura mostra o evento de 5 s logo no inicio
    assert _rms(pcm, sr, 7.7, 8.3) > quiet * 4  # e o corte volta ao comeco: o mesmo evento em 2,5 + 5 s
    assert _tone(pcm, sr, 4.56, 4.86, 1000) > 20 * max(1.0, _tone(pcm, sr, 3.6, 3.9, 1000))  # bipe sobre o palavrao

    ass = (tmp_path / "t" / "t.ass").read_text(encoding="utf-8")
    assert "Style: Tag" in ass and "twitch.tv/teste" in ass and "0:00:14.5" in ass.split("twitch.tv/teste")[0][-80:]
    assert "P***A" in ass and "PORRA" not in ass  # legenda mascarada (em caixa alta pelo estilo padrao)
    hook_line = next(line for line in ass.splitlines() if ",Hook," in line)
    assert hook_line.split(",")[1] == "0:00:00.00" and hook_line.split(",")[2].startswith("0:00:14.")
    assert "isso!".upper() in ass  # palavras da abertura tambem ganham legenda
    srt = result.srt.read_text(encoding="utf-8")
    assert srt.count("ISSO") + srt.lower().count("isso") >= 2  # na abertura e no corte


def test_teaser_is_planned_only_when_there_is_a_long_setup(tiny_video):
    from clipador.editing import pick_teaser
    from clipador.media.analysis import Signals

    rate = 4
    n = 60 * rate
    rms = np.full(n, -40.0, np.float32)
    rms[30 * rate:32 * rate] = -6.0  # pico aos 30 s
    sig = Signals(rate=rate, rms_db=rms, motion=np.full(n, 3.0, np.float32), cols=np.zeros((n, 32), np.float32),
                  brightness=np.full(n, 80, np.float32), cuts=np.zeros(0, np.float32))
    story = {"teaser": {"enabled": True}}  # desligada por padrao; o perfil liga
    t = pick_teaser(sig, 10.0, 40.0, [20.5], "story", story, 0.6)
    assert t and t["start"] == 20.0 and 22.0 <= t["end"] <= 23.0
    assert pick_teaser(sig, 10.0, 40.0, [20.5], "competitive", {}, 0.6) is None  # entregaria o final
    assert pick_teaser(sig, 10.0, 40.0, [20.5], "story", story, 0.2) is None  # edicao leve
    assert pick_teaser(sig, 18.0, 40.0, [2.5], "funny", {}, 0.6) is None  # pico logo no comeco: nada a antecipar
    assert pick_teaser(sig, 10.0, 25.0, [10.0], "funny", {}, 0.6) is None  # corte curto


# ----------------------------------------------------------------------------- API
def test_project_streamer_profile_cam_rect_and_chat_upload(logged, tiny_video):
    from clipador.db import session_scope
    from clipador.models import Video

    body = {"name": "Cortes do Teste", "brand": {"streamer": {"name": "Gaules", "handle": "@gau les!",
                                                             "platform": "kick", "official": 1},
                                                "nametag": {"enabled": True, "position": "meio"}},
            "prefs": {"clips_per_hour": 99, "source_rights": "pirata",
                      "glossary": [["gaulês", "Gaules"], ["", "x"], ["a", "A"], "ruim"],
                      "cam_rect": {"x": 0.7, "y": 0.6, "w": 0.5, "h": 0.5}}}
    p = logged.post("/api/projects", json=body).json()
    assert p["brand"]["streamer"] == {"name": "Gaules", "handle": "gaules", "platform": "kick", "official": True}
    assert p["brand"]["nametag"] == {"enabled": True, "position": "auto"}
    assert p["prefs"]["clips_per_hour"] == 20 and p["prefs"]["source_rights"] == "own"
    assert p["prefs"]["glossary"] == [["gaulês", "Gaules"]]
    assert p["prefs"]["cam_rect"] == {"x": 0.7, "y": 0.6, "w": pytest.approx(0.3), "h": pytest.approx(0.4)}
    too_small = logged.put(f"/api/projects/{p['id']}", json={**body, "prefs": {"cam_rect": {"x": 0, "y": 0, "w": 0.01,
                                                                                          "h": 0.5}}})
    assert too_small.status_code == 400

    video = logged.post("/api/videos/upload", content=tiny_video.read_bytes(), params={
        "project_id": p["id"], "filename": "live.mp4", "rights_confirmed": "true"}).json()
    vid = video["id"]
    assert all(status == "succeeded" for _, status in run_queue())
    with session_scope() as db:
        v = db.get(Video, vid)
        assert v.facecam["project"] is True and v.facecam["x"] == 0.7  # camera do projeto, sem deteccao

    log = json.dumps({"comments": [{"content_offset_seconds": t, "message": {"body": "KEKW"}} for t in (1, 5, 9)]})
    r = logged.post(f"/api/videos/{vid}/chat", content=log.encode(), params={"filename": "C:/x/live_chat.json"})
    assert r.status_code == 200, r.text
    assert r.json()["chat"]["mensagens"] == 3 and r.json()["chat"]["arquivo"] == "live_chat.json"
    assert logged.get(f"/api/videos/{vid}").json()["summary"]["chat"]["formato"] == "TwitchDownloader"
    late = json.dumps([{"time_in_seconds": 500, "message": "depois do fim"}]).encode()
    assert logged.post(f"/api/videos/{vid}/chat", content=late).status_code == 400
    assert logged.post(f"/api/videos/{vid}/chat", content=b"lixo").status_code == 400
    assert logged.get(f"/api/videos/{vid}/signals").json()["chat"] is True  # cobre a maior parte dos 14 s
    assert "chat" not in logged.delete(f"/api/videos/{vid}/chat").json()["video"]["summary"]

    # trocar a camera do projeto vale para os videos sem camera marcada a mao; tirar a camera libera a deteccao
    new_rect = {"x": 0.0, "y": 0.0, "w": 0.25, "h": 0.3}
    logged.put(f"/api/projects/{p['id']}", json={**body, "prefs": {"cam_rect": new_rect}})
    assert logged.get(f"/api/videos/{vid}").json()["facecam"]["w"] == 0.25
    logged.patch(f"/api/videos/{vid}", json={"facecam": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}})
    logged.put(f"/api/projects/{p['id']}", json={**body, "prefs": {"cam_rect": None}})
    assert logged.get(f"/api/videos/{vid}").json()["facecam"]["manual"] is True  # a marcada a mao fica
