"""Expressoes do FFmpeg com muitas parcelas (enquadramento que segue o rosto, janelas de tela cheia, bipes).

O avaliador do FFmpeg recusa uma soma com mais de ~96 parcelas seguidas: o filtro falhava com "Invalid argument"
(-22) e o corte nao renderizava. Aconteceu de verdade com cortes de ~50 s de lives gravadas pelo link (layout
"interview", um ponto de enquadramento a cada 0,5 s)."""

from __future__ import annotations

import subprocess

from clipador.config import get_settings
from clipador.media.render import _piecewise, _x_expr
from clipador.media.timeline import MAX_SUM_TERMS, TimeMap, sum_expr


def _eval_ok(expr: str) -> tuple[int, str]:
    """Roda um crop com a expressao em x sobre um quadro sintetico: 0 = o FFmpeg aceitou."""
    r = subprocess.run(
        [get_settings().ffmpeg(), "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "color=s=3414x1920:d=0.2",
         "-vf", f"crop=1080:1920:x='{expr}':y=0", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    return r.returncode, r.stderr[-300:]


def test_sum_expr_agrupa_em_niveis():
    assert sum_expr([]) == "0"
    assert sum_expr(["1", "", "2"]) == "1+2"
    terms = [f"between(t,{i},{i + 0.5})" for i in range(1000)]
    out = sum_expr(terms)
    # nenhuma soma "solta" passa do limite: no nivel de fora ha no maximo MAX_SUM_TERMS parcelas
    depth, top = 0, 1
    for ch in out:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "+" and depth == 0:
            top += 1
    assert top <= MAX_SUM_TERMS
    assert out.count("between(") == 1000


def test_enquadramento_de_corte_longo_passa_no_ffmpeg():
    # 120 pontos (60 s, um a cada 0,5 s), cada um mexendo o recorte: antes eram 119 parcelas e o FFmpeg recusava
    keyframes = [(i * 0.5, 0.45 + 0.05 * ((i % 4) - 1.5)) for i in range(120)]
    expr = _x_expr(keyframes, TimeMap.full(60.0), 3414, 1080)
    assert expr.count("clip(") > 96
    code, err = _eval_ok(expr)
    assert code == 0, err


def test_piecewise_continua_com_o_mesmo_valor():
    pts = [(0.0, 100.0), (1.0, 50.0), (2.0, 250.0)]
    expr = _piecewise(pts)
    assert expr.startswith("100.00+")
    # parcela negativa continua valida ("+-50.00*clip(...)") e o FFmpeg aceita
    assert "+-50.00*clip(" in expr
    code, err = _eval_ok(expr)
    assert code == 0, err


def test_titulo_juntado_sem_pontuacao_dupla():
    # titulo real de uma live pelo link: "Mas amanhã é o da Nova Zelândia, né?. É a versão"
    from clipador.ai.selection import _joined

    a = (1.0, 10.0, 11.2, "Hoje é o dia, né?")
    b = (0.5, 11.4, 12.4, "É a versão")
    out = _joined(a, [a, b])
    assert "?." not in out
    assert out == "Hoje é o dia, né? É a versão"
    c = (1.0, 10.0, 11.0, "Ganhamos.")
    d = (0.5, 11.2, 12.0, "Subimos de patente.")
    assert _joined(c, [c, d]) == "Ganhamos. Subimos de patente"
