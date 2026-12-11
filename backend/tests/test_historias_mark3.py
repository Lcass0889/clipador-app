"""Recursos trazidos do Clipador Pro Mark 3: Fabrica de Historias, marca d'agua, IA local e desligar ao fim da fila."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_queue


# ----------------------------------------------------------------------------- marca d'agua
def test_watermark_static_and_moving_events():
    from clipador.media.watermark import Watermark, events

    assert events(Watermark("", "static"), 30, 1080, 1920) == []
    assert events(Watermark("@canal", "off"), 30, 1080, 1920) == []
    static = events(Watermark("@canal", "static", "top_right"), 30, 1080, 1920)
    assert len(static) == 1 and "\\pos(864,384)" in static[0] and static[0].endswith("@canal")
    moving = events(Watermark("@ca{n}al\\x", "moving"), 30, 1080, 1920)
    assert len(moving) == 4  # 0-8, 8-16, 16-24, 24-30
    assert all("\\move(" in e for e in moving)
    assert all(e.endswith("@canalx") for e in moving)  # chaves e barra invertida nao entram no ASS


def test_clip_captions_get_the_configured_watermark(monkeypatch):
    from clipador import settings_store
    from clipador.media.captions import Word, build_ass
    from clipador.media.watermark import from_settings

    words = [Word(0.0, 0.4, "olha"), Word(0.4, 0.9, "isso")]
    plain = build_ass(words, {}, duration=5.0, watermark=from_settings())
    assert "Watermark" not in plain  # desligada por padrao: o arquivo dos cortes fica igual ao de antes

    monkeypatch.setenv("CLIPADOR_WATERMARK_TEXT", "@meucanal")
    monkeypatch.setenv("CLIPADOR_WATERMARK_MODE", "static")
    settings_store.reload_settings()
    marked = build_ass(words, {}, duration=5.0, watermark=from_settings())
    assert "Style: Watermark" in marked
    assert ",Watermark,," in marked and "@meucanal" in marked


def test_watermark_fields_are_editable_in_settings(logged):
    groups = logged.get("/api/settings/integrations").json()["groups"]
    wm = next(g for g in groups if g["key"] == "watermark")
    keys = {f["key"] for f in wm["fields"]}
    assert keys == {"CLIPADOR_WATERMARK_TEXT", "CLIPADOR_WATERMARK_MODE", "CLIPADOR_WATERMARK_POSITION"}


# ----------------------------------------------------------------------------- roteiro e vozes
def test_plan_targets_and_sentence_split():
    from clipador.stories import voices, writer

    total, chapters, per = writer.plan_targets(20, 160)
    assert total == 3200 and 4 <= chapters <= 18 and 380 <= per <= 580
    total, chapters, per = writer.plan_targets(3, 150)  # curta: 3 capitulos e nada de passar da duracao
    assert total == 450 and chapters == 3 and chapters * per <= 460
    assert writer._seconds("[56,4s]") == 56.4 and writer._seconds(12) == 12.0
    assert writer._short_hook("descobrindo o segredo da casa do avô de novo", 30) == "DESCOBRINDO O SEGREDO DA CASA"
    parts = voices.split_sentences("Primeira frase. Segunda?   Terceira!  " + "palavra, " * 60 + "fim.")
    assert parts[:3] == ["Primeira frase.", "Segunda?", "Terceira!"]
    assert all(len(p) <= 280 for p in parts)
    words = voices.words_from_sentences([("Eu vi tudo.", 1.0, 2.0)])
    assert [w["word"] for w in words] == ["Eu", "vi", "tudo."]
    assert words[0]["start"] == 1.0 and abs(words[-1]["end"] - 2.0) < 0.01


def test_cuts_snap_to_whole_sentences_without_ai():
    from clipador.stories import writer

    text = ("Era noite. " + "Eu ouvi passos no corredor e fiquei parado esperando. " * 40).split()
    words = [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.35} for i, w in enumerate(text)]
    total = words[-1]["end"]
    a, b = writer.snap_to_sentences(words, 30.3, 60.1)
    i = next(k for k, w in enumerate(words) if abs(w["start"] - (a + 0.05)) < 1e-6)
    assert i == 0 or words[i - 1]["word"].endswith(".")
    j = next(k for k, w in enumerate(words) if abs(w["end"] - (b - 0.25)) < 1e-6)
    assert words[j]["word"].endswith(".")
    cuts = writer.pick_cliffhangers(words, total, 3, "A CASA")  # sem IA: espalhados pela historia
    assert len(cuts) == 3
    assert all(15 <= c["end"] - c["start"] <= 75 for c in cuts)
    assert all(cuts[k]["end"] <= cuts[k + 1]["start"] + 8 for k in range(2))


def test_story_ass_karaoke_and_watermark():
    from clipador.media.watermark import Watermark
    from clipador.stories.render import build_ass

    words = [{"word": w, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, w in enumerate("um dois tres quatro".split())]
    ass = build_ass(words, 0.0, 2.0, vertical=True, style="karaoke", highlight="#ff0000", headline="O FIM",
                    footer="História completa no canal", watermark=Watermark("@x", "moving"))
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass
    assert "&H000000FF&" in ass  # vermelho em BGR
    assert "UM DOIS TRES" in ass.replace("{\\c&H000000FF&\\fscx108\\fscy108}", "").replace(
        "{\\c&H00FFFFFF&\\fscx100\\fscy100}", "")
    assert "HISTÓRIA COMPLETA NO CANAL" in ass and ",Watermark,," in ass


# ----------------------------------------------------------------------------- historia de ponta a ponta
def _fake_llm(monkeypatch):
    from clipador.ai import llm

    calls: list[str] = []

    def complete_json(system, user, schema, **kw):
        purpose = kw.get("purpose", "")
        calls.append(purpose)
        if purpose == "historia_plano" and "capitulos" in schema["properties"]:
            return {"titulo": "a fita com a minha voz", "descricao": "Uma herança estranha. Obra de ficção.",
                    "hashtags": "#historias #ficcao", "sinopse": "Herdei a casa do meu avô.",
                    "personagens": [{"nome": "Marina", "papel": "narradora"}],
                    "capitulos": ["Chego à casa", "Acho as fitas", "Ouço a minha voz", "A verdade"]}
        if purpose == "historia_capitulo":
            return {"texto": "Eu entrei na casa e senti o cheiro de mofo. " * 50}
        if purpose == "historia_memoria":
            return {"evento": "Marina achou algo.", "personagens": [], "pistas": ["Quem gravou?"], "estado": "porta"}
        if purpose == "historia_cortes":
            return {"cortes": [{"inicio": 12.0, "fim": 40.0, "gancho": "ERA A MINHA VOZ", "categoria": "Revelação",
                                "nota": 9, "motivo": "virada"}]}
        return {"foco": "Mais tensão."}

    monkeypatch.setattr(llm, "complete_json", complete_json)
    monkeypatch.setattr(llm, "resolve", lambda vision=False: llm.LLMInfo("ollama", "teste:1b", vision))
    monkeypatch.setattr(llm, "available", lambda vision=False: True)
    return calls


def _fake_voice(monkeypatch, seconds: float = 20.0):
    from clipador.stories import voices

    def synthesize(text, voice_id, out_wav: Path, *, speed=1.1, allow_online_fallback=True):
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=f=330:d={seconds}", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(out_wav)],
                       check=True)
        toks = text.split()
        step = seconds / len(toks)
        return ([{"word": t, "start": i * step, "end": (i + 1) * step - 0.01} for i, t in enumerate(toks)],
                seconds, "Voz de teste (offline)")

    monkeypatch.setattr(voices, "synthesize", synthesize)
    monkeypatch.setattr(voices, "installed", lambda v: True)


def test_story_needs_ai(logged):
    r = logged.post("/api/stories", json={"genre": "drama"})
    assert r.status_code == 409 and "IA" in r.json()["detail"]


def test_story_end_to_end(logged, monkeypatch, tmp_path):
    calls = _fake_llm(monkeypatch)
    _fake_voice(monkeypatch, seconds=50.0)
    opts = logged.get("/api/stories/options").json()
    assert {v["engine"] for v in opts["voices"]} == {"kokoro", "piper", "edge"}
    assert opts["ai"]["provider"] == "ollama"

    r = logged.post("/api/stories", json={"genre": "terror", "premise": "fitas antigas", "minutes": 3, "cuts": 1,
                                          "voice": "piper:pt_BR-faber-medium", "highlight": "#22c55e"})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert r.json()["status"] == "queued"
    assert run_queue() == [("story.produce", "succeeded")]

    st = logged.get(f"/api/stories/{sid}").json()
    assert st["status"] == "done", st
    assert st["title"] == "A FITA COM A MINHA VOZ"
    assert 149 <= st["duration"] <= 151  # 3 capitulos de 50 s: 3 min pedidos, sem capitulo extra
    assert st["has_full"] and len(st["cuts"]) == 1
    assert st["cuts"][0]["hook"] == "ERA A MINHA VOZ"
    assert calls.count("historia_capitulo") == 3 and calls.count("historia_memoria") == 2

    full = logged.get(f"/api/stories/{sid}/full")
    assert full.status_code == 200 and len(full.content) > 50_000
    cut = logged.get(f"/api/stories/{sid}/cuts/1")
    assert cut.status_code == 200
    from clipador.media.ffmpeg import probe

    p = tmp_path / "corte.mp4"
    p.write_bytes(cut.content)
    info = probe(p)
    assert (info.width, info.height) == (1080, 1920) and info.has_audio
    assert "CAPÍTULO FINAL" in logged.get(f"/api/stories/{sid}/script").text

    exported = Path(st["export_dir"])
    assert exported.is_dir() and (exported / "Vídeo completo (16x9).mp4").is_file()
    assert (exported / "Corte 01 (9x16).mp4").is_file() and (exported / "Texto para postar.txt").is_file()

    assert logged.get("/api/stories/999/full").status_code == 404
    assert logged.delete(f"/api/stories/{sid}").json() == {"ok": True}
    assert logged.get(f"/api/stories/{sid}").status_code == 404


def test_story_cancel_while_queued(logged, monkeypatch):
    _fake_llm(monkeypatch)
    sid = logged.post("/api/stories", json={"minutes": 3, "cuts": 0}).json()["id"]
    r = logged.post(f"/api/stories/{sid}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert run_queue() == []
    retry = logged.post(f"/api/stories/{sid}/retry")
    assert retry.status_code == 200 and retry.json()["status"] == "queued"


def test_story_backgrounds_upload_and_validation(logged, tiny_video):
    bad = logged.post("/api/stories/backgrounds", files={"file": ("x.mp4", b"nao e video", "video/mp4")})
    assert bad.status_code == 400
    ok = logged.post("/api/stories/backgrounds", files={"file": ("Gameplay 1.mp4", tiny_video.read_bytes(), "video/mp4")})
    assert ok.status_code == 200, ok.text
    names = [b["name"] for b in logged.get("/api/stories/options").json()["backgrounds"]]
    assert names == ["Gameplay 1.mp4"]
    assert logged.delete("/api/stories/backgrounds/Gameplay%201.mp4").json() == {"ok": True}
    assert logged.delete("/api/stories/backgrounds/..%2Fclipador.db").status_code == 404


# ----------------------------------------------------------------------------- IA local
def test_recommendations_follow_the_hardware():
    from clipador.local_ai import recommend

    assert recommend(8, 3, 100, 4, False, 0) == ("qwen2.5:1.5b", "moondream")
    assert recommend(12, 6, 100, 8, False, 0) == ("qwen2.5:3b", "moondream")
    assert recommend(16, 9, 100, 12, False, 0) == ("qwen2.5:7b", "moondream")
    assert recommend(32, 20, 100, 16, True, 12) == ("qwen2.5:14b", "llama3.2-vision")
    assert recommend(64, 40, 5, 16, True, 24)[0] == "qwen2.5:1.5b"  # pouco disco manda


def test_local_ai_status_and_pull_confirmation(logged, monkeypatch):
    from clipador import local_ai

    monkeypatch.setattr(local_ai, "ollama_models", lambda: (False, []))
    st = logged.get("/api/local-ai").json()
    assert st["ollama"]["running"] is False
    assert {c["name"] for c in st["catalog"]} >= {"qwen2.5:7b", "moondream"}
    assert st["hardware"]["ram_total_gb"] > 0
    big = logged.post("/api/local-ai/pull", json={"model": "qwen2.5:14b"})
    assert big.status_code == 409
    assert logged.post("/api/local-ai/pull", json={"model": "x; rm -rf"}).status_code == 422
    ok = logged.post("/api/local-ai/pull", json={"model": "qwen2.5:14b", "confirm_large": True})
    assert ok.status_code == 200
    # Ollama fechado: a tarefa falha com uma mensagem que diz o que fazer
    assert run_queue() == [("ollama.pull", "failed")]


# ----------------------------------------------------------------------------- desligar ao fim da fila
def test_shutdown_when_idle(logged, monkeypatch):
    from clipador import idle_shutdown
    from clipador.db import session_scope
    from clipador.jobs.queue import enqueue

    fired: list[list[str]] = []
    monkeypatch.setattr(idle_shutdown, "_run_shutdown", lambda args: fired.append(args) or True)

    r = logged.put("/api/system/shutdown-when-idle", json={"on": True})
    assert r.status_code == 409  # fila vazia: armar desligaria na hora

    _fake_llm(monkeypatch)
    _fake_voice(monkeypatch, seconds=6.0)
    sid = logged.post("/api/stories", json={"minutes": 3, "cuts": 0}).json()["id"]
    assert logged.put("/api/system/shutdown-when-idle", json={"on": True}).json()["armed"] is True
    assert idle_shutdown.check() == "waiting"
    assert fired == []
    run_queue()
    assert logged.get(f"/api/stories/{sid}").json()["status"] == "done"
    assert idle_shutdown.check() == "fired"
    assert fired and fired[0][:3] == ["/s", "/t", "120"]
    assert idle_shutdown.check() == "idle"  # dispara uma vez so
    assert logged.post("/api/system/shutdown-when-idle/cancel").json()["cancelled"] is True

    # com falha depois de armado, nao desliga
    with session_scope() as db:
        enqueue(db, "ollama.pull", {"model": "qwen2.5:1.5b"})
    from clipador import local_ai

    monkeypatch.setattr(local_ai, "ollama_models", lambda: (False, []))
    logged.put("/api/system/shutdown-when-idle", json={"on": True})
    run_queue()
    fired.clear()
    assert idle_shutdown.check() == "aborted" and fired == []
