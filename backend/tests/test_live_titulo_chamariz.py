"""Live real (Jogatividade05, 18/11/2026): titulo "LIVE 24 JOGANDO GTA 6" com Resident Evil 4 e Mario Kart na tela."""
from __future__ import annotations

from clipador.ai import games
from clipador.ai.selection import _joined


def test_jogo_so_do_titulo_da_live_nao_vale_sem_aparecer_na_fala():
    found = games.identify_game(filename="", title="LIVE 24 JOGANDO GTA 6 · parte 1",
                                transcript_text="ó o meme aí, meu deus do ifood, que bagulho", title_trusted=False)
    assert found["game"] == ""


def test_jogo_do_titulo_da_live_vale_quando_o_streamer_fala_dele():
    found = games.identify_game(filename="", title="LIVE 24 JOGANDO GTA 6 · parte 1",
                                transcript_text="bora pro GTA 6 agora, olha esse mapa", title_trusted=False)
    assert found["game"]


def test_video_enviado_continua_confiando_no_titulo():
    found = games.identify_game(filename="gameplay.mp4", title="GTA 6 gameplay", transcript_text="")
    assert found["game"] and found["source"] == "heuristic"


def test_frases_juntas_sem_virgula_e_ponto():
    lines = [(1.0, 0.0, 1.0, "Meu Deus do iFood,"), (0.5, 1.1, 2.0, "que bagulho.")]
    assert _joined(lines[0], lines) == "Meu Deus do iFood, que bagulho"
