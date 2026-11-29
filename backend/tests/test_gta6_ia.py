"""GTA 6 (playbook docs/playbook-gta6.md, 5B itens 1, 2 e 5): reconhecer o jogo, briefing e vetos do Claude na
selecao e na revisao, e os metadados (titulo, hashtags, descricao). Tudo com cliente falso do Claude, sem rede."""

from __future__ import annotations

import re

import numpy as np

from clipador.ai import games, metadata, selection
from clipador.ai.llm import LLMInfo
from clipador.ai.selection import Candidate, SelectionPrefs, select_clips
from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals

RATE = 4


def _signals(total: float, rms: float = -40.0, motion: float = 2.0) -> Signals:
    n = int(total * RATE)
    rng = np.random.default_rng(3)
    return Signals(rate=RATE, rms_db=(rms + rng.normal(0, 0.3, n)).astype(np.float32),
                   motion=(motion + rng.normal(0, 0.15, n)).astype(np.float32),
                   cols=np.zeros((n, 32), np.float32), brightness=np.full(n, 90, np.float32),
                   cuts=np.zeros(0, np.float32))


def _event(sig: Signals, a: float, b: float, rms: float = -6.0, motion: float = 13.0) -> None:
    sig.rms_db[int(a * RATE):int(b * RATE)] = rms
    sig.motion[int(a * RATE):int(b * RATE)] = motion


def _transcript(lines: list[tuple[float, str]], total: float, step: float = 0.35) -> Transcript:
    segs = []
    for i, (start, text) in enumerate(lines):
        words, t = [], start
        for w in text.split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += step
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


# ----------------------------------------------------------------------------- 1) reconhecer o jogo
def test_gta6_live_titles_are_gta_vi_with_high_confidence_and_gta5_stays_gta_v():
    for title in ("GTA 6 O INICIO ao vivo", "GTA 6 O INÍCIO", "JOGANDO GTA VI PELA PRIMEIRA VEZ", "gta6 day one",
                  "Grand Theft Auto VI no PS5", "gtavi", "GTA-6 lançamento"):
        game, conf = games.match_known(title)
        assert game == "GTA VI", title
        assert conf >= 0.85, title
    assert games.match_known("GTA 5 RP")[0] == "GTA V"
    assert games.match_known("GTA RP na cidade alta")[0] == "GTA V"
    assert games.match_known("gta v online com os amigos")[0] == "GTA V"
    assert games.match_known("Valorant ranked")[0] == "Valorant"


def test_gta_vi_typed_by_hand_is_canonical_open_world_and_identified_from_the_title():
    for typed in ("GTA VI", "gta 6", "GTA6", "gtavi", "Grand Theft Auto VI"):
        assert games.canonical(typed) == "GTA VI", typed
    assert games.canonical("gta") == "GTA V"
    assert games.genre_of("GTA VI") == "open_world"
    assert "GTA V" in games.similar_games("GTA VI")
    for title in ("GTA 6 O INICIO ao vivo", "GTA VI ao vivo"):
        got = games.identify_game(filename="live.mp4", title=title, transcript_text="")
        assert got["game"] == "GTA VI" and got["confidence"] >= 0.85 and got["source"] == "heuristic", title
    # o sujeito de "X ao vivo" continua nao sendo jogo quando nao e um jogo conhecido
    got = games.identify_game(filename="live.mp4", title="Cellbit ao vivo na Twitch", transcript_text="")
    assert got["game"] == ""


# ----------------------------------------------------------------------------- 2) briefing e vetos na selecao
def test_brief_goes_with_the_live_line_only_for_gta_vi():
    line = selection._live_line("GTA 6")
    for part in ("primeira vez", "trailer", "bug", "polícia", "gráfico", "fail", "comentário engraçado",
                 "cutscene", "spoiler", "TV ou rádio", "10 s", "nudez", "matança de NPC", "primeiros 7 s",
                 "20 a 35 s", "desabafar", "easter egg", "perdeu o save", "último segundo",
                 "Desabafo ou opinião pode passar de 35 s"):
        assert part in line, part
    # a ordem dos momentos e a do playbook (secao 0: o que mais viralizou na 1a semana)
    order = [line.index(k) for k in ("1. o streamer PARA a gameplay", "2. acidente", "3. aparição", "4. fail no último",
                                     "5. perrengue fora do jogo", "6. primeira vez", "7. expectativa",
                                     "8. reação forte", "9. fail ou comentário")]
    assert order == sorted(order)
    assert selection._live_line("Valorant") == "Jogo da live: Valorant"
    assert "VETOS" not in selection._live_line("GTA V")


def test_vetoed_proposal_never_becomes_a_clip_and_the_prompt_asks_for_the_ideal_duration(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen.update(user=user, schema=schema)
        return {"clips": [
            {"first_line": 0, "last_line": 1, "context_line": 0, "payoff_line": 1, "start": 10.0, "end": 35.0,
             "kind": "reacao", "title": "Revelação do final", "hook_text": "", "reason": "Cutscene.", "score": 90,
             "veto": "spoiler"},
            {"first_line": 2, "last_line": 3, "context_line": 2, "payoff_line": 3, "start": 60.0, "end": 85.0,
             "kind": "engracado", "title": "Primeiro carro roubado", "hook_text": "", "reason": "Rouba e foge.",
             "score": 80, "veto": ""},
        ]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(10.0, "olha a cena da história aqui."), (30.0, "então ele era o traidor."),
                      (60.0, "vou roubar esse carro agora."), (80.0, "kkkk a polícia veio.")], 120.0)
    stats: dict = {}
    out = selection._llm_candidates(tr, [], SelectionPrefs(min_duration=12, max_duration=45), "GTA VI", 120.0, 3,
                                    stats=stats)
    assert [c.title for c in out] == ["Primeiro carro roubado"]
    assert stats["vetos_do_jogo"][0]["veto"] == "spoiler"
    assert stats["propostas_ia"][0]["destino"].startswith("vetado pelas regras do jogo")
    item = seen["schema"]["properties"]["clips"]["items"]
    assert "veto" in item["required"] and "spoiler" in item["properties"]["veto"]["enum"]
    assert "Duração ideal neste jogo: de 20 a 35 segundos" in seen["user"]
    assert "Briefing do GTA 6" in seen["user"]
    # o schema compartilhado nao foi alterado (outros jogos seguem sem o campo)
    assert "veto" not in selection.SCHEMA["properties"]["clips"]["items"]["required"]


def test_other_games_get_no_veto_field_and_no_brief(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen.update(user=user, schema=schema)
        return {"clips": [{"first_line": 0, "last_line": 0, "context_line": 0, "payoff_line": 0, "start": 10.0,
                           "end": 30.0, "kind": "jogada", "title": "Clutch", "hook_text": "", "reason": "x",
                           "score": 70}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(10.0, "que clutch absurdo nessa rodada.")], 60.0)
    out = selection._llm_candidates(tr, [], SelectionPrefs(), "Valorant", 60.0, 2, stats={})
    assert len(out) == 1
    assert "veto" not in seen["schema"]["properties"]["clips"]["items"]["properties"]
    assert "Briefing" not in seen["user"] and "Duração ideal" not in seen["user"]


def test_vetoed_moment_does_not_come_back_through_signals_or_a_mark(monkeypatch):
    """O veto vale de verdade: o pico de audio e a marca F8 no mesmo trecho vetado tambem nao viram corte."""
    total = 240.0
    sig = _signals(total)
    _event(sig, 40.0, 44.0)  # lance forte dentro do trecho vetado (cutscene com spoiler)
    _event(sig, 160.0, 164.0)  # lance bom: primeira perseguicao
    tr = _transcript([(30.0, "olha a cena da história começando agora."), (45.0, "nossa então o final é esse."),
                      (150.0, "primeira vez que a polícia vem atrás de mim."), (165.0, "kkkk fugi da polícia mano.")],
                     total)
    calls: list[str] = []

    def fake(system, user, schema, **kw):
        calls.append(kw.get("purpose"))
        if kw.get("purpose") == "selecao_cortes":
            return {"clips": [
                {"first_line": 0, "last_line": 1, "context_line": 0, "payoff_line": 1, "start": 28.0, "end": 52.0,
                 "kind": "reacao", "title": "Final da história", "hook_text": "", "reason": "Spoiler.",
                 "score": 95, "veto": "spoiler"},
                {"first_line": 2, "last_line": 3, "context_line": 2, "payoff_line": 3, "start": 148.0, "end": 172.0,
                 "kind": "engracado", "title": "Primeira perseguição", "hook_text": "", "reason": "Foge rindo.",
                 "score": 80, "veto": ""},
            ]}
        if kw.get("purpose") == "avaliar_cortes":
            return {"items": []}
        return {"items": []}

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    monkeypatch.setattr(selection.llm, "complete_json", fake)
    prefs = SelectionPrefs(min_duration=12, max_duration=45, max_clips=4)
    chosen, info = select_clips(tr, sig, prefs, game="GTA VI", marks=[47.0], mark_labels=["história"])
    assert chosen, info
    assert not any(c.start < 52.0 and c.end > 28.0 for c in chosen), [(c.start, c.end, c.source) for c in chosen]
    assert any(c.start <= 160.0 <= c.end for c in chosen)
    assert info["descartados_por_veto_do_jogo"] >= 1

    # o mesmo material num outro jogo (sem vetos) segue como antes: o trecho pode sair
    def fake_plain(system, user, schema, **kw):
        if kw.get("purpose") == "selecao_cortes":
            assert "veto" not in schema["properties"]["clips"]["items"]["properties"]
        return fake(system, user, schema, **kw)

    monkeypatch.setattr(selection.llm, "complete_json", fake_plain)
    chosen2, _ = select_clips(tr, sig, prefs, game="Cyberpunk 2077", marks=[47.0], mark_labels=["história"])
    assert any(c.start < 52.0 and c.end > 28.0 for c in chosen2)


def test_review_of_signal_cuts_vetoes_by_the_game_rules(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen.update(user=user, schema=schema)
        return {"items": [{"index": 0, "keep": True, "self_contained": True, "missing": "", "context_line": -1,
                           "end_line": -1, "score": 90, "title": "Strip club", "hook_text": "", "kind": "reacao",
                           "reason": "Ele entra no clube.", "veto": "nudez"},
                          {"index": 1, "keep": True, "self_contained": True, "missing": "", "context_line": -1,
                           "end_line": -1, "score": 80, "title": "Bug do carro voando", "hook_text": "",
                           "kind": "engracado", "reason": "O carro voa e ele ri.", "veto": ""}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(10.0, "vamos entrar nesse clube aqui agora mesmo galera olha só isso"),
                      (100.0, "o carro saiu voando do nada kkkk que bug é esse mano")], 200.0)
    a = Candidate(start=8.0, end=30.0, kind="reacao", score=70, source="sinais", signals={"palavras": 12})
    b = Candidate(start=98.0, end=120.0, kind="engracado", score=60, source="sinais", signals={"palavras": 12})
    stats: dict = {}
    out, judged, vetoed = selection._judge_signal_cuts([a, b], tr, "GTA VI", SelectionPrefs(), stats=stats)
    assert out == [b] and vetoed == 1
    assert "regras do jogo" in a.fate and "nudez" in a.fate
    item = seen["schema"]["properties"]["items"]["items"]
    assert "veto" in item["required"]
    assert "veto" not in selection.JUDGE_SCHEMA["properties"]["items"]["items"]["required"]
    assert "Briefing do GTA 6" in seen["user"] and "keep: false" in seen["user"]


# ----------------------------------------------------------------------------- 3) metadados
STREAMER = {"name": "Paulinho", "platform": "youtube", "handle": "paulinho", "official": False}


def _gta_pos(title: str) -> int:
    m = re.search(r"GTA 6", title)
    return m.end() if m else 10 ** 6


def test_heuristic_metadata_for_gta6_title_tags_and_description():
    out = metadata.heuristic_metadata(title="Roubou um carro da polícia", transcript="ele roubou o carro e fugiu",
                                      game="GTA VI", kind_label="Momento engraçado", language="pt",
                                      streamer=STREAMER, title_style="cortes")
    yt = out["youtube"]
    assert "PAULINHO" in yt["title"][:20] and _gta_pos(yt["title"]) <= 60
    assert " NO GTA 6" not in yt["title"]  # o momento pode nao ser do jogo: o titulo nao afirma
    assert yt["hashtags"] == ["paulinho", "gta6", "gtavi"]
    for plat in ("instagram", "tiktok"):
        assert out[plat]["hashtags"][:3] == ["paulinho", "gta6", "gtavi"]
        assert all(t == t.lower() for t in out[plat]["hashtags"])
    assert "GTA VI é da Rockstar Games/Take-Two." in yt["description"] and "?" in yt["description"]


def test_ai_metadata_for_gta6_keeps_gta6_early_drops_wrong_tags_and_spoilers(monkeypatch):
    def fake(system, user, schema, **kw):
        assert "Regras do GTA 6" in user and "de 35 a 60 caracteres" in user and "spoiler" in user
        return {"youtube": {"title": "PAULINHO ROUBOU UM CARRO DA POLÍCIA E FUGIU PELA PRAIA DE VICE CITY NO GTA VI 😂",
                            "description": "O Paulinho rouba um carro e foge rindo da polícia.",
                            "hashtags": ["gta5", "GTA6", "Paulinho", "vicecity"]},
                "instagram": {"caption": "Primeiro roubo no gta vi kkkk", "hashtags": ["gtav", "gta6", "vicecity"]},
                "tiktok": {"caption": "kkkk", "hashtags": ["gta6"]},
                "cover_text": "O FINAL DO JOGO", "display_name": "Paulinho", "is_person": True}

    monkeypatch.setattr(metadata.llm, "available", lambda vision=False: True)
    monkeypatch.setattr(metadata.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    monkeypatch.setattr(metadata.llm, "complete_json", fake)
    out = metadata.generate_metadata(title="Primeiro carro roubado", hook_text="", reason="",
                                     transcript="vou roubar esse carro da polícia kkkk", game="GTA VI",
                                     kind_label="Momento engraçado", language="pt", streamer=STREAMER,
                                     rights="authorized", title_style="cortes")
    yt = out["youtube"]
    assert _gta_pos(yt["title"]) <= 60, yt["title"]
    assert yt["title"] == "GTA 6 | PAULINHO ROUBOU UM CARRO DA POLÍCIA E FUGIU PELA PRAIA DE VICE CITY 😂"
    assert yt["hashtags"] == ["paulinho", "gta6", "gtavi"]
    assert "gtav" not in out["instagram"]["hashtags"] and out["instagram"]["hashtags"][:3] == ["paulinho", "gta6",
                                                                                                 "gtavi"]
    assert "GTA VI é da Rockstar Games/Take-Two." in yt["description"]
    assert "?" in yt["description"]
    assert "Créditos: Paulinho" in yt["description"]  # creditos do canal continuam
    assert "FINAL" not in out["cover_text"]


def test_spoiler_title_falls_back_to_a_safe_one():
    out = metadata.heuristic_metadata(title="Lucia morre no final do jogo", transcript="nossa", game="GTA 6",
                                      kind_label="Reação", language="pt", streamer=STREAMER, title_style="cortes")
    assert "MORRE" not in out["youtube"]["title"] and "FINAL" not in out["youtube"]["title"]
    assert _gta_pos(out["youtube"]["title"]) <= 60


def test_other_games_metadata_is_unchanged():
    out = metadata.heuristic_metadata(title="Roubou um carro", transcript="x", game="GTA V",
                                      kind_label="Momento engraçado", language="pt", streamer=STREAMER,
                                      title_style="cortes")
    assert "GTA 6" not in out["youtube"]["title"]
    assert "Rockstar" not in out["youtube"]["description"]
    assert "gta6" not in out["youtube"]["hashtags"]


def test_gancho_com_complemento_so_no_gta6():
    from clipador.ai import selection as sel

    hook = "Nem tudo é como na propaganda (caiu no bait do trailer)"
    assert sel.hook_sub("GTA VI") and sel.hook_sub("gta 6") and not sel.hook_sub("GTA V") and not sel.hook_sub("")
    assert sel.hook_problem(hook, "", sub=True) == ""
    assert sel.hook_problem(hook, "") == "longo"  # outros jogos: regra de 40 caracteres de sempre
    assert sel.hook_problem("Frase curta (" + "x" * 40 + ")", "", sub=True) == "longo"
    assert sel._hook_cap(hook + " extra" * 10, True) == (hook + " extra" * 10)[:71]
    assert len(sel._hook_cap(hook, False)) <= 60
    assert "FRASE (complemento)" in sel._live_line("GTA VI") and "complemento" not in sel._live_line("GTA V")


# ----------------------------------------------------------------------------- 4) duracao, rotulo no juiz, titulo
def test_ideal_duration_reads_the_profile_and_is_only_for_gta_vi():
    prefs = SelectionPrefs(min_duration=12, max_duration=59)
    assert selection.ideal_duration("GTA 6", prefs) == (20.0, 35.0)
    assert selection.ideal_duration("Valorant", prefs) is None
    assert selection.ideal_duration("GTA V", prefs) is None
    # perfil do jogo (min 12, ideal 28, max 40): a faixa ideal nunca passa da maxima do perfil nem do projeto
    hints = {"competitive": {"duration": {"min": 12, "target": 28, "max": 30}}}
    assert selection.ideal_duration("GTA VI", prefs, hints) == (20.0, 30.0)
    hints = {"competitive": {"duration": {"min": 12, "target": 28, "max": 40, "ideal_min": 18, "ideal_max": 32}}}
    assert selection.ideal_duration("GTA VI", prefs, hints) == (18.0, 32.0)
    assert selection.ideal_duration("GTA VI", SelectionPrefs(min_duration=12, max_duration=25)) == (20.0, 25.0)


def test_selection_prompt_asks_to_start_near_the_lance_and_end_after_the_reaction(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"] = user
        return {"clips": []}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(10.0, "vou roubar esse carro agora.")], 60.0)
    selection._llm_candidates(tr, [], SelectionPrefs(min_duration=12, max_duration=40), "GTA VI", 60.0, 2, stats={})
    assert "Duração ideal neste jogo: de 20 a 35 segundos" in seen["user"]
    assert "no máximo 1 a 2 s antes do lance" in seen["user"] and "fecho da reação" in seen["user"]
    assert "na live de GTA 6" in seen["user"]
    selection._llm_candidates(tr, [], SelectionPrefs(min_duration=12, max_duration=40), "Valorant", 60.0, 2,
                              stats={})
    assert "Duração ideal" not in seen["user"] and "fecho da reação" not in seen["user"]


def test_select_clips_trims_a_long_gta_cut_to_the_ideal_and_leaves_other_games_alone(monkeypatch):
    """A IA propoe 44 s (o que saiu no teste real); no GTA VI o corte fica em ate 35 s com o nucleo dentro."""
    lines = [(float(t), "Frase de teste com fim.") for t in np.arange(90.0, 170.0, 4.4)]
    tr = _transcript(lines, 240.0, step=0.7)
    ctx = next(i for i, s in enumerate(tr.segments) if s["start"] >= 112.0)
    pay = next(i for i, s in enumerate(tr.segments) if s["start"] >= 125.0)

    def fake(system, user, schema, **kw):
        if "clips" not in schema.get("properties", {}):
            return {"items": []}
        return {"clips": [{"first_line": 2, "last_line": 12, "context_line": ctx, "payoff_line": pay,
                           "start": float(tr.segments[2]["start"]), "end": float(tr.segments[12]["end"]),
                           "kind": "engracado", "title": "Carro voando", "hook_text": "", "reason": "x",
                           "score": 90, "veto": ""}]}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    sig = _signals(240.0)
    prefs = SelectionPrefs(min_duration=12, max_duration=45, max_clips=1)
    got = {}
    for game in ("GTA VI", "Valorant"):
        out, _ = select_clips(tr, sig, prefs, game=game)
        assert out, game
        got[game] = out[0]
    gta, other = got["GTA VI"], got["Valorant"]
    assert other.duration > 38.0, (other.start, other.end, other.trail)  # outros jogos: como antes
    assert gta.duration <= 35.0 + 0.5, (gta.start, gta.end, gta.trail)
    assert gta.start <= tr.segments[ctx]["start"] and gta.end >= tr.segments[pay]["end"] - 0.05


def test_judge_block_carries_the_mark_label(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"] = user
        return {"items": []}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(100.0, "o carro saiu voando do nada kkkk que bug é esse mano")], 200.0)
    b = Candidate(start=98.0, end=120.0, kind="engracado", score=60, source="sinais", signals={"palavras": 12})
    selection._judge_signal_cuts([b], tr, "GTA VI", SelectionPrefs(), stats={},
                                 labels=[(110.0, "Bug"), (190.0, "Polícia")])
    assert "rótulo de quem marcou na live: “Bug” (pista do assunto; só use se a fala confirmar)" in seen["user"]
    assert "Polícia" not in seen["user"].split("[0] corte")[1]
    c = Candidate(start=98.0, end=120.0, kind="engracado", score=60, source="sinais", signals={"palavras": 12})
    selection._judge_signal_cuts([c], tr, "GTA VI", SelectionPrefs(), stats={})
    assert "rótulo de quem marcou" not in seen["user"]


def test_fallback_title_does_not_claim_the_moment_was_in_the_game():
    up = dict(upper=True, fallback="Paulinho jogando GTA 6")
    t = metadata._gta6_title("Paulinho fala do efeito Streisand com o chat", "Paulinho", **up)
    assert t == "PAULINHO FALA DO EFEITO STREISAND COM O CHAT | GTA 6" and " NO GTA 6" not in t
    t = metadata._gta6_title("Paulinho: roubou um carro 😂", "Paulinho", **up)
    assert t == "PAULINHO: ROUBOU UM CARRO | GTA 6 😂" and _gta_pos(t) <= 60
    assert metadata._gta6_title(t, "Paulinho", **up) == t  # idempotente
    long = metadata._gta6_title("Paulinho conversou com o chat sobre a vida e os planos do fim de semana no GTA VI", "Paulinho", **up)
    assert long.startswith("GTA 6 | PAULINHO") and long.count("GTA 6") == 1 and " NO GTA" not in long
    out = metadata.heuristic_metadata(title="Efeito Streisand", transcript="ela tinha uma casa", game="GTA VI",
                                      kind_label="Reação", language="pt", streamer=STREAMER, title_style="cortes")
    assert "no GTA 6?" not in out["youtube"]["description"] and "live de GTA 6" in out["youtube"]["description"]


def test_metadata_request_tells_the_ai_to_say_live_of_gta6_when_it_is_not_the_game(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"] = user
        return {"youtube": {"title": "PAULINHO FALOU DO EFEITO STREISAND NA LIVE DE GTA 6", "description": "x",
                            "hashtags": []},
                "instagram": {"caption": "x", "hashtags": []}, "tiktok": {"caption": "x", "hashtags": []},
                "cover_text": "", "display_name": "Paulinho", "is_person": True}

    monkeypatch.setattr(metadata.llm, "available", lambda vision=False: True)
    monkeypatch.setattr(metadata.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    monkeypatch.setattr(metadata.llm, "complete_json", fake)
    out = metadata.generate_metadata(title="Efeito Streisand", hook_text="", reason="", transcript="ela tinha uma casa",
                                     game="GTA VI", kind_label="Reação", language="pt", streamer=STREAMER,
                                     rights="authorized", title_style="cortes")
    assert "na live de GTA 6" in seen["user"] and "mapa ou no jogo" in seen["user"]
    assert "NO GTA 6" not in out["youtube"]["title"].replace("LIVE DE GTA 6", "")


# ----------------------------------------------------------------------------- 4) formatos da 1a semana (secao 0)
def test_title_keeps_gta6_where_the_viral_cuts_put_it():
    # os cortes mais vistos da 1a semana poem "... NO GTA 6 💀" perto do caractere 50: o titulo fica como esta
    up = dict(upper=True, fallback="Paulinho jogando GTA 6")
    t = metadata._gta6_title("Paulinho perdeu a missão no último segundo no GTA 6! 💀", "Paulinho", **up)
    assert t == "PAULINHO PERDEU A MISSÃO NO ÚLTIMO SEGUNDO NO GTA 6! 💀"
    t = metadata._gta6_title("PAULINHO SOFRE O ACIDENTE MAIS ABSURDO DO GTA 6?! 💀", "Paulinho", **up)
    assert t == "PAULINHO SOFRE O ACIDENTE MAIS ABSURDO DO GTA 6?! 💀"
    # passou de 60: "GTA 6" vai para a frente, sem sobrar "NO" pendurado
    t = metadata._gta6_title("Paulinho tentou fugir da polícia pela ponte e caiu de moto no rio no GTA 6", "Paulinho",
                             **up)
    assert t.startswith("GTA 6 | PAULINHO TENTOU") and t.count("GTA 6") == 1 and not t.endswith(" NO")


def test_fallback_question_is_about_the_kind_of_moment():
    assert metadata.gta6_question("Fail") == "Foi barbeiragem ou culpa do GTA 6? Comenta aí!"
    assert metadata.gta6_question("Derrota inesperada").startswith("Foi barbeiragem")
    assert metadata.gta6_question("Susto ou tensão").startswith("Você também teria se assustado")
    assert metadata.gta6_question("Vitória").startswith("Você conseguiria")
    assert metadata.gta6_question("Reação") == metadata.GTA6_QUESTION
    out = metadata.heuristic_metadata(title="Caiu da ponte", transcript="não acredito que caí", game="GTA VI",
                                      kind_label="Fail", language="pt", streamer=STREAMER, title_style="cortes")
    assert "Foi barbeiragem ou culpa do GTA 6? Comenta aí!" in out["youtube"]["description"]


def test_metadata_request_carries_the_week_one_formats(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"] = user
        return {"youtube": {"title": "PAULINHO PERDEU A MISSÃO NO ÚLTIMO SEGUNDO NO GTA 6 💀",
                            "description": "Ele só precisava chegar na oficina, mas o carro explodiu na porta. "
                                           "Foi barbeiragem ou a física exagerou?", "hashtags": []},
                "instagram": {"caption": "x", "hashtags": []}, "tiktok": {"caption": "x", "hashtags": []},
                "cover_text": "", "display_name": "Paulinho", "is_person": True}

    monkeypatch.setattr(metadata.llm, "available", lambda vision=False: True)
    monkeypatch.setattr(metadata.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    monkeypatch.setattr(metadata.llm, "complete_json", fake)
    out = metadata.generate_metadata(title="Missão perdida", hook_text="", reason="", transcript="não acredito",
                                     game="GTA VI", kind_label="Fail", language="pt", streamer=STREAMER,
                                     rights="authorized", title_style="cortes")
    for part in ("NO ÚLTIMO SEGUNDO", "MAIS ABSURDO", "100% SINCERO", "PAROU A GAMEPLAY", "título vago",
                 "pergunta sobre ESTE momento", "💀 fail ou absurdo"):
        assert part in seen["user"], part
    yt = out["youtube"]
    assert yt["title"] == "PAULINHO PERDEU A MISSÃO NO ÚLTIMO SEGUNDO NO GTA 6 💀"
    # a IA ja fez a pergunta do momento: a de reserva nao entra
    assert "Foi barbeiragem ou a física exagerou?" in yt["description"]
    assert "culpa do GTA 6" not in yt["description"]


def test_official_suffix_does_not_push_gta6_to_the_front():
    up = dict(upper=True, fallback="Paulinho jogando GTA 6")
    t = metadata._gta6_title("PAULINHO: MISSÃO PERDIDA NO FIM 💀 | CORTES DO PAULINHO", "Paulinho", **up)
    assert t == "PAULINHO: MISSÃO PERDIDA NO FIM | GTA 6 💀 | CORTES DO PAULINHO"
    assert metadata._gta6_title(t, "Paulinho", **up) == t  # idempotente
    official = {**STREAMER, "official": True}
    out = metadata.heuristic_metadata(title="Missão perdida no fim", transcript="faltava um metro", game="GTA VI",
                                      kind_label="Fail", language="pt", streamer=official, title_style="cortes")
    title = out["youtube"]["title"]
    assert title.startswith("PAULINHO: MISSÃO PERDIDA NO FIM | GTA 6") and title.endswith("| CORTES DO PAULINHO")


def test_youtube_search_tags_like_the_gta6_clip_channels():
    tags = metadata.gta6_search_tags("Paulinho", "Fail")
    assert tags[:3] == ["paulinho", "paulinho gta 6", "cortes paulinho"]
    assert {"gta 6", "gta vi", "cortes gta 6", "fail gta 6"} <= set(tags)
    assert len(", ".join(tags)) <= 450
    out = metadata.heuristic_metadata(title="Caiu da ponte", transcript="caí", game="GTA VI", kind_label="Fail",
                                      language="pt", streamer=STREAMER, title_style="cortes")
    assert out["youtube"]["tags"] == tags
    other = metadata.heuristic_metadata(title="Clutch", transcript="ganhei", game="Valorant", kind_label="Fail",
                                        language="pt", streamer=STREAMER, title_style="cortes")
    assert "tags" not in other["youtube"]  # so no GTA 6


def test_youtube_upload_tags_merge_search_and_hashtags():
    from clipador.publish.youtube import youtube_tags
    got = youtube_tags(["paulinho", "paulinho gta 6", "gta 6", "bad <tag>"], ["paulinho", "gta6", "gtavi"])
    assert got == ["paulinho", "paulinho gta 6", "gta 6", "gtavi"]  # "gta6" = "gta 6"; com < ou > sai
    assert youtube_tags(None, ["a", "b"]) == ["a", "b"]
    many = youtube_tags([f"tag numero {i}" for i in range(100)], [])
    assert len(", ".join(many)) <= 450


def test_kind_matching_uses_the_whole_label():
    assert "momentos engraçados gta 6" in metadata.gta6_search_tags("x", "Momento engraçado")
    assert metadata.gta6_question("Momento engraçado").startswith("Qual foi a melhor parte")
    assert metadata.gta6_question("Jogada impressionante").startswith("Você conseguiria")
