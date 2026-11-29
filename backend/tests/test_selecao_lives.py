"""Selecao de momentos como um editor de cortes de lives: pedido falado do streamer ("clipa isso"), trechos
mutados pela plataforma, saudacao na abertura, fim na reacao ao desfecho e regras do texto de gancho."""

from __future__ import annotations

import re

import numpy as np

from clipador.ai import selection
from clipador.ai.selection import Candidate, SelectionPrefs, find_clip_commands, select_clips, sentence_bounds
from clipador.ai.transcribe import Transcript
from clipador.media.analysis import Signals, muted_spans, reaction_end

RATE = 4


def _signals(total: float, rms: float = -40.0, motion: float = 2.0, noise: float = 0.0, seed: int = 7) -> Signals:
    n = int(total * RATE)
    rng = np.random.default_rng(seed)
    return Signals(rate=RATE, rms_db=(rms + rng.normal(0, noise, n)).astype(np.float32) if noise else
                   np.full(n, rms, np.float32),
                   motion=(motion + rng.normal(0, noise * 0.5, n)).astype(np.float32) if noise else
                   np.full(n, motion, np.float32),
                   cols=np.zeros((n, 32), np.float32), brightness=np.full(n, 90, np.float32),
                   cuts=np.zeros(0, np.float32))


def _event(sig: Signals, a: float, b: float, *, rms: float | None = -8.0, motion: float | None = 12.0) -> None:
    i, j = int(a * RATE), int(b * RATE)
    if rms is not None:
        sig.rms_db[i:j] = rms
    if motion is not None:
        sig.motion[i:j] = motion


def _transcript(lines: list[tuple[float, str]], total: float, step: float = 0.35) -> Transcript:
    segs = []
    for i, (start, text) in enumerate(lines):
        words, t = [], start
        for w in text.split():
            words.append({"t0": round(t, 2), "t1": round(t + 0.3, 2), "text": w, "p": 1.0})
            t += step
        segs.append({"id": i, "start": words[0]["t0"], "end": words[-1]["t1"], "text": text, "words": words})
    return Transcript(language="pt", duration=total, segments=segs)


def _chatter(total: float, every: float = 5.0, skip: tuple[float, ...] = ()) -> list[tuple[float, str]]:
    return [(round(t, 2), "a gente tá conversando aqui.") for t in np.arange(1.0, total - 5, every)
            if not any(abs(t - s) < 0.01 for s in skip)]


# ----------------------------------------------------------------------------- 1) pedido de corte falado
def test_spoken_clip_commands_are_found_ignoring_accents_case_and_punctuation():
    tr = _transcript([
        (10.0, "Caramba, que jogada! CLIPA AÍ!"),
        (30.0, "Não clipa isso não, pelo amor."),  # pedido negado
        (50.0, "Não, não! Clipa, isso!"),  # "nao" com pausa e reacao, nao negacao
        (70.0, "alguém clipa isso aí"),
        (100.0, "Clip that."),
        (130.0, "isso vai pro corte com certeza"),
        (160.0, "don't clip that please"),
        (190.0, "a clipagem ficou boa, clipe"),  # parecido, mas nao e pedido
        (200.0, "clipa isso, clipa isso!"),  # repeticao vira um pedido so
        (230.0, "Clipem isso agora"),
        (260.0, "corta isso e isso vai para o corte"),
    ], 300.0)
    cmds = find_clip_commands(tr)
    assert [c["t"] for c in cmds] == [11.05, 50.7, 70.0, 100.0, 130.0, 200.0, 230.0, 260.0]
    assert [c["said"] for c in cmds[:4]] == ["clipa aí", "clipa, isso", "alguém clipa", "clip that"]
    assert cmds[5]["end"] == 201.35  # o fim do pedido repetido
    assert cmds[7]["end"] == 262.75  # "corta isso" e "isso vai para o corte" juntos, em seguida


def _command_live(total: float = 300.0):
    lines = _chatter(total, skip=(201.0,)) + [(201.0, "caramba que absurdo, clipa isso!")]
    tr = _transcript(sorted(lines), total, step=0.5)
    sig = _signals(total, rms=-30.0, motion=5.0, noise=0.3, seed=3)
    _event(sig, 100.0, 103.0, rms=-6.0, motion=14.0)  # um pico forte em outro lugar da live
    return sig, tr


def test_clip_command_is_a_forced_candidate_that_ends_before_the_command():
    sig, tr = _command_live()
    prefs = SelectionPrefs(min_duration=15, max_duration=59, max_clips=2)
    chosen, info = select_clips(tr, sig, prefs)
    assert info["comandos"] == 1
    cmd = next(c for c in chosen if c.source == "comando")
    # o pedido comeca em 202,5 s: o corte termina 0,2 s antes e comeca no inicio de uma frase ~45 s antes
    assert cmd.end == 202.3 and cmd.start == 160.65, (cmd.start, cmd.end)
    assert "clipa" not in tr.text_between(cmd.start, cmd.end).lower()
    assert tr.text_between(cmd.start, cmd.end).endswith("absurdo,")
    assert "pediu este corte" in cmd.reason and "clipa isso" in cmd.reason
    assert any(c.start <= 101 <= c.end for c in chosen)  # e o pico forte continua tendo o seu corte

    # vaga unica: o pedido do streamer fica com ela, mesmo com um pico mais forte em outro lugar
    only, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=1))
    assert [c.source for c in only] == ["comando"]

    # com muitas vagas, nenhum corte (nem os de sinais em volta do pedido) mostra o pedido
    many, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=8))
    for c in many:
        assert "clipa" not in tr.text_between(c.start, c.end).lower(), (c.source, c.start, c.end)


def test_two_close_clip_commands_each_keep_their_own_moment():
    # dois pedidos 20 s um do outro: o 45 s antes do segundo passa pelo primeiro; o corte do segundo fica com o que
    # veio entre os dois (o pedaco antes do primeiro e o momento do primeiro, ja coberto pelo corte dele)
    total = 300.0
    lines = _chatter(total, skip=(176.0, 196.0)) + [(176.0, "nossa que coisa, clipa isso!"),
                                                    (196.0, "e agora outra loucura, clipa essa!")]
    tr = _transcript(sorted(lines), total, step=0.5)
    sig = _signals(total, rms=-30.0, motion=5.0, noise=0.3, seed=3)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=2))
    assert info["comandos"] == 2
    cmds = sorted((c.start, c.end) for c in chosen if c.source == "comando")
    assert len(cmds) == 2, cmds
    (a0, a1), (b0, b1) = cmds
    assert a1 == 177.3 and b1 == 197.8  # cada um termina 0,2 s antes do proprio pedido
    assert b0 >= 178.3 and b1 - b0 >= 15 - 0.05  # o segundo comeca depois do primeiro pedido
    for c in chosen:
        assert "clipa" not in tr.text_between(c.start, c.end).lower(), (c.start, c.end)


def test_clip_command_span_respects_short_max_duration_and_video_start():
    sig, tr = _command_live()
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=10, max_duration=25, max_clips=1))
    c = chosen[0]
    assert c.source == "comando" and c.end == 202.3 and 10 <= c.duration <= 25
    assert selection._inside(c.start + 0.35, sentence_bounds(tr)) is None  # comeca no inicio de uma frase

    early = _transcript([(1.0, "olha que coisa."), (4.0, "clipa isso")], 60.0)
    s = selection._command_span(find_clip_commands(early)[0], sentence_bounds(early),
                                SelectionPrefs(min_duration=15, max_duration=59))
    assert s == (0.0, 3.8)  # perto do comeco do video nao ha 45 s antes: vai do inicio ate antes do pedido


def test_clip_command_keeps_its_slot_unless_something_clearly_better_overlaps():
    def cmd():
        return Candidate(start=100, end=140, kind="jogada", score=70, source="comando", peaks=[120.0],
                         reason="O streamer pediu este corte.")

    far = Candidate(start=300, end=330, kind="jogada", score=95, source="sinais", peaks=[310.0])
    close = Candidate(start=110, end=135, kind="jogada", score=79, source="sinais", peaks=[120.0])
    assert [c.source for c in selection._pick([cmd(), close, far], 1)] == ["comando"]
    assert [c.score for c in selection._pick([cmd(), close, far], 2)] == [70, 95]
    much = Candidate(start=110, end=135, kind="jogada", score=80, source="sinais", peaks=[120.0])
    assert sorted(c.score for c in selection._pick([cmd(), much, far], 2)) == [80, 95]  # 10 pontos acima: perde

    # a IA escreveu titulo e gancho para o mesmo momento: o corte do pedido fica com eles e com o motivo
    ai = Candidate(start=104, end=139, kind="engracado", title="Caiu do prédio", hook_text="3 andares de queda",
                   reason="Reação forte.", score=75, source="ia", proposed=(104, 139))
    won = selection._pick([cmd(), ai], 2)
    assert len(won) == 1 and won[0].source == "comando"
    assert (won[0].title, won[0].hook_text, won[0].kind) == ("Caiu do prédio", "3 andares de queda", "engracado")
    assert won[0].reason.startswith("O streamer pediu") and "Reação forte." in won[0].reason


# ----------------------------------------------------------------------------- 2) trechos mutados
def test_muted_spans_need_digital_silence_for_five_seconds_with_a_moving_picture():
    sig = _signals(120.0, rms=-30.0, motion=6.0, noise=0.4)
    _event(sig, 20.0, 32.0, rms=-120.0, motion=None)  # musica mutada: jogo seguindo, som zerado
    _event(sig, 50.0, 60.0, rms=-120.0, motion=0.05)  # tela parada em silencio: pausa, nao mute
    _event(sig, 80.0, 83.0, rms=-120.0, motion=None)  # curto demais
    _event(sig, 90.0, 97.0, rms=-72.0, motion=None)  # quase zero tambem conta
    _event(sig, 105.0, 112.0, rms=-60.0, motion=None)  # baixo, mas com som
    assert muted_spans(sig) == [(20.0, 32.0), (90.0, 97.0)]
    assert muted_spans(_signals(60.0, rms=-90.0, motion=8.0)) == []  # video sem faixa de audio


def test_selection_never_uses_or_crosses_a_muted_span():
    total = 200.0
    sig = _signals(total, rms=-40.0, motion=2.0)
    _event(sig, 52.0, 70.0, rms=-120.0, motion=None)
    _event(sig, 60.0, 63.0, rms=None, motion=25.0)  # pico so de imagem dentro do trecho mutado
    _event(sig, 120.0, 123.0)  # pico logo antes de um trecho mutado
    _event(sig, 125.0, 140.0, rms=-120.0, motion=None)
    _event(sig, 150.0, 162.0, rms=-120.0, motion=None)  # pico espremido entre dois trechos mutados
    _event(sig, 165.0, 168.0)
    _event(sig, 170.0, 185.0, rms=-120.0, motion=None)
    tr = Transcript(language="pt", duration=total)
    muted = muted_spans(sig)
    assert muted == [(52.0, 70.0), (125.0, 140.0), (150.0, 162.0), (170.0, 185.0)]
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=40, max_clips=6))
    assert info["trechos_mutados"] == 4 and info["segundos_mutados"] == 60.0
    assert info["picos_mutados"] >= 1 and info["aparados_por_mudo"] >= 1 and info["descartados_por_mudo"] >= 1
    for c in chosen:
        assert not any(a < c.end - 0.01 and b > c.start + 0.01 for a, b in muted), (c.start, c.end)
        assert c.duration >= 15 - 0.05
    assert not any(c.start <= 61.5 <= c.end for c in chosen)
    assert not any(c.start <= 166.5 <= c.end for c in chosen)
    near = next(c for c in chosen if c.start <= 121.5 <= c.end)
    assert near.end <= 125.0 and near.duration >= 14.95  # aparado e crescido para tras ate a duracao minima


def test_growing_back_after_a_muted_trim_never_crosses_a_clip_command():
    prefs = SelectionPrefs(min_duration=15, max_duration=59)
    muted, command = [(110.0, 130.0)], [(99.8, 101.2)]
    # so com o trecho mutado como limite, o corte cresceria para tras por cima do pedido de corte
    alone = selection._fit_outside(101.3, 115.0, muted, [], prefs, [104.0], 200.0)
    assert alone is not None and alone[0] < 99.8
    # com o pedido tambem como limite, nao cabe a duracao minima entre os dois: o corte sai
    assert selection._fit_outside(101.3, 115.0, muted + command, [], prefs, [104.0], 200.0) is None

    total = 200.0
    lines = _chatter(total, skip=(96.0, 101.0)) + [(100.0, "clipa isso!")]
    tr = _transcript(sorted(lines), total, step=0.5)
    sig = _signals(total, rms=-30.0, motion=5.0, noise=0.3, seed=5)
    _event(sig, 103.0, 105.0, rms=-6.0, motion=14.0)  # pico logo depois do pedido
    _event(sig, 114.0, 140.0, rms=-120.0, motion=None)  # e o som mutado 13 s depois do pedido
    for n in (2, 4, 8):
        chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=59, max_clips=n))
        assert info["comandos"] == 1 and info["trechos_mutados"] == 1
        for c in chosen:
            text = tr.text_between(c.start, c.end).lower()
            assert "clipa" not in text, (n, c.source, c.start, c.end)
            assert not (c.start < 140.0 and c.end > 114.0), (n, c.start, c.end)


def test_llm_is_told_about_the_muted_spans(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"], seen["system"] = user, system
        return {"clips": []}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(10.0, "uma fala qualquer.")], 120.0)
    selection._llm_candidates(tr, [], SelectionPrefs(), "Valorant", 120.0, 3, muted=[(30.0, 45.0)])
    assert "mutados pela plataforma" in seen["user"] and "0:30.0 a 0:45.0" in seen["user"]


# ----------------------------------------------------------------------------- 3) saudacao na abertura
def test_greeting_or_channel_boilerplate_at_the_start_is_skipped():
    tr = _transcript([(10.0, "Fala galera, tudo certo?"), (12.5, "Boa noite chat."),
                      (14.0, "Olha o que aconteceu ontem no jogo."), (17.0, "Eu entrei no servidor errado."),
                      (40.0, "salve o jogo antes de sair."), (44.0, "e foi assim."),
                      (60.0, "Salve! O chat tá on?"), (63.0, "Bora jogar."),
                      (80.0, "Olha isso aqui."), (83.0, "Se inscreve no canal.")], 120.0)
    sentences = sentence_bounds(tr)
    prefs = SelectionPrefs(min_duration=15, max_duration=59)
    assert selection._skip_greeting(9.65, 40.0, tr, sentences, prefs, []) == 13.65  # pula as duas saudacoes
    assert selection._skip_greeting(9.65, 25.0, tr, sentences, prefs, []) == 9.65  # ficaria curto demais
    assert selection._skip_greeting(9.65, 40.0, tr, sentences, prefs, [13.0]) == 9.65  # passaria do pico
    assert selection._skip_greeting(39.65, 70.0, tr, sentences, prefs, []) == 39.65  # "salve o jogo" e verbo
    assert selection._skip_greeting(59.65, 90.0, tr, sentences, prefs, []) == 60.3  # "Salve!" sozinho, e saudacao
    assert selection._skip_greeting(79.65, 110.0, tr, sentences, prefs, []) == 79.65  # aviso depois de 3 s


def test_selection_does_not_open_on_a_greeting():
    total = 120.0
    sig = _signals(total)
    _event(sig, 60.0, 62.0)
    tr = _transcript([(40.0, "Primeiro eu pego a arma do chão."), (45.0, "Depois eu subo naquela caixa."),
                      (55.5, "Fala galera, beleza?"), (57.0, "Espera, tem dois ali."),
                      (60.2, "Meu Deus que tiro!")], total)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=5, max_duration=40, max_clips=2))
    c = next(c for c in chosen if c.start <= 61 <= c.end)
    assert info["saudacoes_puladas"] == 1
    assert "galera" not in tr.text_between(c.start, c.end).lower()
    assert c.start == 56.65 and c.duration >= 5  # a frase seguinte a saudacao, com a folga de antes da fala
    # sem folga para a duracao minima, o corte fica como estava (melhor uma saudacao que um corte curto demais)
    kept, info = select_clips(tr, sig, SelectionPrefs(min_duration=7.5, max_duration=40, max_clips=2))
    assert info["saudacoes_puladas"] == 0 and any(k.duration >= 7.5 for k in kept)


# ----------------------------------------------------------------------------- 4) fim na reacao
def test_reaction_end_is_the_first_return_to_the_pre_peak_level():
    sig = _signals(120.0)
    _event(sig, 50.0, 53.0)
    assert reaction_end(sig, 51.0) == 53.0
    short = _signals(120.0)
    _event(short, 50.0, 51.0)
    assert reaction_end(short, 50.5) == 51.25  # volta logo: ainda assim nunca antes do pico + 0,6 s
    long = _signals(120.0)
    _event(long, 50.0, 75.0)
    assert reaction_end(long, 51.0) == 61.0  # reacao que nao acaba: no maximo 10 s depois do pico
    assert reaction_end(_signals(120.0), 51.0) is None  # pico so de imagem: sem reacao sonora para medir
    noisy = _signals(120.0, rms=-35.0, noise=1.0)
    _event(noisy, 50.0, 54.0, rms=-5.0)
    assert 54.0 <= reaction_end(noisy, 51.0) <= 56.0
    breath = _signals(120.0)  # respiro de 0,5 s no meio do grito nao encerra a reacao
    _event(breath, 50.0, 53.0)
    _event(breath, 53.5, 56.0)
    assert reaction_end(breath, 51.0) == 56.0


def test_clip_ends_on_the_reaction_before_the_streamer_moves_on():
    total = 120.0
    sig = _signals(total)
    _event(sig, 60.0, 62.0)
    tr = _transcript([(48.0, "Tem um cara escondido ali atrás."), (52.0, "Vou esperar ele sair."),
                      (55.0, "Vou entrar agora no bomb."), (60.2, "Meu Deus que tiro!"),
                      (63.5, "Bom, agora vamos ler o chat."), (66.0, "Fulano mandou um oi aqui."),
                      (70.0, "Valeu pelo sub!")], total)
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=10, max_duration=30, max_clips=2))
    c = next(c for c in chosen if c.start <= 61 <= c.end)
    peak = max(c.peaks)
    assert peak + 0.6 <= c.end < 63.5, (c.start, c.end, peak)  # termina antes de ir ler o chat
    assert "tiro!" in tr.text_between(c.start, c.end) and "chat" not in tr.text_between(c.start, c.end)
    assert 10 <= c.duration <= 30


def test_horror_keeps_the_tension_before_the_scare_and_the_duration_limits():
    total = 120.0
    sig = _signals(total, rms=-45.0, motion=1.5)
    _event(sig, 60.0, 63.0, rms=-6.0, motion=10.0)
    tr = _transcript([(50.0, "Que lugar estranho."), (54.0, "Tem alguma coisa aqui."),
                      (60.1, "Socorro! Que medo!"), (64.0, "Nossa, meu coração."), (70.0, "Bom, vamos continuar.")],
                     total)
    chosen, _ = select_clips(tr, sig, SelectionPrefs(min_duration=15, max_duration=50, max_clips=2))
    c = next(c for c in chosen if c.start <= 61 <= c.end)
    assert c.kind == "susto" and c.profile_key == "horror"
    assert c.start <= max(c.peaks) - 8  # o silencio antes do susto fica
    assert 15 <= c.duration <= 50 and c.end < 70.0


# ----------------------------------------------------------------------------- 5) regras do gancho
def test_hook_text_rules():
    ok = selection.hook_problem
    assert ok("Sozinho contra 4 com 1 de HP") == ""
    assert ok("Olha isso!") == "rotulo" and ok("MOMENTO ÉPICO no Valorant") == "rotulo"
    assert ok("Você não vai acreditar") == "rotulo" and ok("Que jogada, mano") == "rotulo"
    assert ok("Ele fez um 1v4 sem colete e sem kit nenhum") == "longo"
    assert ok("um dois três quatro cinco seis sete oito") == "palavras"
    assert ok("Que porra foi essa") == "palavrao"
    first = "Ele pegou a AWP e fez um ace no último round."
    assert ok("Ace no último round", first) == "repete"  # repete a fala de abertura
    assert ok("1v4 com 1 de HP", first) == ""
    # fala de abertura curta: repetir uma palavra so e repeticao quando o gancho nao diz mais nada
    assert ok("Três deles", "Tem três deles ali.") == "repete"
    assert ok("1v3 com três inimigos", "Tem três deles ali.") == ""
    assert ok("Caramba", "Caramba!") == "repete"
    assert ok("Esperou 10 min pelo 1v1", "Espera.") == ""
    assert selection.clean_hook("🔥 “Clutch 1v4” 🔥") == "Clutch 1v4"


def _material(total: float = 120.0):
    sig = _signals(total)
    for t in (30, 80):
        _event(sig, t, t + 3, rms=-8.0, motion=9.0)
    tr = _transcript([(20.0, "Vou entrar devagar por aqui para ninguém me ouvir chegando."),
                      (27.0, "Espera, tem três deles ali."), (30.5, "Meu Deus, olha isso, que jogada absurda!"),
                      (36.0, "Não acredito que deu certo."), (74.0, "Agora é só pular essa ponte."),
                      (80.5, "Não, não, não, caí do mapa de novo!")], total)
    return sig, tr


def test_bad_hooks_are_cleared_and_rewritten_with_the_new_prompt_rules(monkeypatch):
    from clipador.ai.llm import LLMInfo

    sig, tr = _material()
    calls: dict[str, dict] = {}

    def fake(system, user, schema, **kw):
        calls[kw.get("purpose")] = {"system": system, "user": user}
        if kw.get("purpose") == "selecao_cortes":
            return {"clips": [{"start": 26.0, "end": 38.0, "kind": "jogada", "title": "Jogada absurda com três",
                               "hook_text": "Olha isso!", "reason": "Jogada clara.", "score": 80}]}
        items = []
        for idx, block in re.findall(r"\[(\d+)\] (.*?)(?=\n\n\[|\Z)", user, flags=re.S):
            hook = "1v3 com a faca" if "jogada absurda" in block else "Você não vai acreditar no que aconteceu 🔥"
            items.append({"index": int(idx), "title": "Título reescrito", "hook_text": hook, "kind": "jogada"})
        return {"items": items}

    monkeypatch.setattr(selection.llm, "resolve", lambda vision=False: LLMInfo("fake", "m", False))
    monkeypatch.setattr(selection.llm, "complete_json", fake)
    chosen, info = select_clips(tr, sig, SelectionPrefs(min_duration=8, max_duration=25, max_clips=4))
    play = next(c for c in chosen if c.start <= 31 <= c.end)
    fail = next(c for c in chosen if c.start <= 81 <= c.end)
    assert info["ganchos_recusados"] == 1  # "Olha isso!" e rotulo de cena
    assert play.hook_text == "1v3 com a faca" and fail.hook_text == ""  # a reescrita ruim tambem nao entra

    system = calls["selecao_cortes"]["system"]
    for rule in ("40 caracteres", "7 palavras", "o que está em jogo", "“1v4”", "sem emoji", "primeira fala",
                 "xingamento", "olha isso", "clipa isso", "fala galera"):
        assert rule in system, rule
    assert "40 caracteres" in calls["selecao_cortes"]["user"]
    text_prompt = calls["titulos_cortes"]["user"]
    assert "primeira fala:" in text_prompt and "40 caracteres" in text_prompt and "“1v4”" in text_prompt
    assert "sem emoji" in text_prompt and "xingamento" in text_prompt


# ----------------------------------------------------------------------------- 6) gravacao ao vivo (C7, 1.3)
def _part_material(total: float = 300.0):
    sig = _signals(total, rms=-40.0, motion=2.0, noise=0.3, seed=11)
    _event(sig, 20.0, 23.0, rms=-5.0, motion=14.0)  # picos fortes fora da parte deste trecho
    _event(sig, 280.0, 283.0, rms=-5.0, motion=14.0)
    _event(sig, 150.0, 152.0, rms=-16.0, motion=8.0)  # pico mais fraco, dentro da parte
    tr = Transcript(language="pt", duration=total)
    return sig, tr


def test_part_with_a_mark_fills_every_slot_inside_its_own_range():
    sig, tr = _part_material()
    prefs = SelectionPrefs(min_duration=10, max_duration=30, max_clips=2)
    chosen, info = select_clips(tr, sig, prefs, marks=[100.0], own=(50.0, 250.0))
    # o filtro da parte vem antes da escolha: os picos fortes do vizinho nao gastam a vaga (L07)
    assert len(chosen) == 2, [(c.source, c.start, c.end) for c in chosen]
    assert {c.source for c in chosen} >= {"marca"}
    assert all(c.source == "marca" or 50 <= (c.start + c.end) / 2 < 250 for c in chosen)
    assert info["fora_da_parte_do_trecho"] >= 2


def test_ranges_already_cut_elsewhere_do_not_take_a_slot():
    sig, tr = _part_material()
    _event(sig, 100.0, 102.0, rms=-18.0, motion=7.0)
    prefs = SelectionPrefs(min_duration=10, max_duration=30, max_clips=2)
    chosen, info = select_clips(tr, sig, prefs, exclude=[(0.0, 60.0), (240.0, 300.0)])
    assert len(chosen) == 2 and info["ja_cortados_a_parte"] >= 2
    for c in chosen:
        assert not any(min(c.end, b) - max(c.start, a) > 0.5 * c.duration for a, b in [(0, 60), (240, 300)])


def test_mark_label_is_a_title_hint():
    sig, tr = _part_material()
    prefs = SelectionPrefs(min_duration=10, max_duration=30, max_clips=1)
    chosen, _ = select_clips(tr, sig, prefs, marks=[100.0], mark_labels=["1v4 no clutch"])
    # a marca sem lance nao ocupa a vaga do pico (SEL-07): os dois saem, a marca com aviso
    mark = next(c for c in chosen if c.source == "marca")
    assert mark.title == "1v4 no clutch"  # sem IA, o rotulo vira o titulo
    assert "“1v4 no clutch”" in mark.reason


def test_llm_sees_the_mark_labels(monkeypatch):
    seen = {}

    def fake(system, user, schema, **kw):
        seen["user"] = user
        return {"clips": []}

    monkeypatch.setattr(selection.llm, "complete_json", fake)
    tr = _transcript([(50.0, "uma fala qualquer.")], 120.0)
    selection._llm_candidates(tr, [], SelectionPrefs(), "Valorant", 120.0, 3, labels=[(60.0, "rage quit")])
    assert "rótulo" in seen["user"] and "1:00.0: “rage quit”" in seen["user"]


def test_live_chat_suggestion_is_a_strong_but_not_forced_candidate():
    sig, tr = _part_material()
    prefs = SelectionPrefs(min_duration=10, max_duration=30, max_clips=4)
    chosen, info = select_clips(tr, sig, prefs, hints=[{"t": 200.0, "score": 4.0, "label": ""}])
    assert info["sugestoes_do_chat"] == 1
    hint = [c for c in chosen if c.source == selection.HINT_SOURCE]
    assert len(hint) == 1 and hint[0].start <= 200 <= hint[0].end and "chat ao vivo" in hint[0].reason
    # com uma vaga so, um pico forte ganha da sugestao (ela nao forca vaga)
    one, _ = select_clips(tr, sig, SelectionPrefs(min_duration=10, max_duration=30, max_clips=1),
                          hints=[{"t": 200.0, "score": 4.0, "label": ""}])
    assert one[0].source != selection.HINT_SOURCE
