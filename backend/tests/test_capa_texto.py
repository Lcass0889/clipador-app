"""Capa com o texto da capa (defeito 5 da rodada claude-v2): a capa JPG do corte vertical sai do quadro limpo (sem a
legenda pela metade, gancho, CTA nem logo), leva o "texto da capa" grande e legivel fora do rosto, e e montada de
novo, sem renderizar o video, quando esse texto muda (fim do render ou edicao no painel)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from tests.conftest import run_queue


def _fonts():
    from clipador.config import get_settings

    return get_settings().fonts_dir


def _yellow(img: np.ndarray) -> np.ndarray:
    return (img[..., 0] > 220) & (img[..., 1] > 180) & (img[..., 2] < 70)


def _white(img: np.ndarray) -> np.ndarray:
    return (img > 235).all(axis=2)


def _text_rows(img: np.ndarray) -> np.ndarray:
    """Linhas da imagem com letras (branco ou amarelo do texto da capa)."""
    mask = _white(img) | _yellow(img)
    return np.where(mask.sum(axis=1) > 6)[0]


# ----------------------------------------------------------------------------- palavras do texto
@pytest.mark.parametrize("text, expected", [
    ("Não, não dá, mano. Dá pra voltar", ["NÃO,", "NÃO", "DÁ,", "MANO."]),  # para no fim da frase
    ("o tiro saiu pela culatra", ["O", "TIRO", "SAIU", "PELA", "CULATRA"]),
    ("ele foi lá e falou tudo para o chefe dele", ["ELE", "FOI", "LÁ", "E", "FALOU", "TUDO"]),
    ("um dois tres quatro cinco de seis", ["UM", "DOIS", "TRES", "QUATRO", "CINCO"]),  # nunca termina em "DE"
    ("  efeito   streisand  ", ["EFEITO", "STREISAND"]),
    ("", []),
])
def test_texto_da_capa_corta_num_lugar_que_faz_sentido(text, expected):
    from clipador.media.thumbnail import thumb_words

    assert thumb_words(text) == expected


def test_validacao_do_texto_da_capa_segue_o_limite_do_painel():
    from clipador.api import checks

    assert checks.cover_text("Efeito Streisand na prática") == "Efeito Streisand na prática"
    long = checks.cover_text("Pais desistem dos filhos e a escola leva a culpa toda")
    assert len(long) <= 40 and not long.endswith(("dos", "a", "e")) and long.startswith("Pais desistem")
    assert len(checks.cover_text("x" * 90)) == 40


# ----------------------------------------------------------------------------- montagem da capa vertical
def _base(face_box=None, cam_h=None) -> Image.Image:
    img = Image.new("RGB", (1080, 1920), (60, 90, 140))
    d = ImageDraw.Draw(img)
    if cam_h:
        d.rectangle((0, 0, 1080, cam_h), fill=(120, 70, 60))
    if face_box:
        d.rectangle(face_box, fill=(200, 40, 40))
    return img


def test_capa_vertical_escreve_o_texto_grande_fora_do_rosto():
    from clipador.media.thumbnail import COVER_H, COVER_W, compose_vertical_cover

    face_px = (300, 900, 760, 1400)  # rosto no meio da tela
    face = [300 / 1080, 900 / 1920, 460 / 1080, 500 / 1920]
    img = np.asarray(compose_vertical_cover(_base(face_px), "efeito streisand na prática", layout="fill",
                                            faces=[face], fonts_dir=_fonts()))
    assert img.shape == (COVER_H, COVER_W, 3)
    rows = _text_rows(img)
    assert len(rows) > 250  # letras grandes (varias linhas de ~200 px)
    assert _yellow(img).sum() > 5000  # a ultima palavra em amarelo
    x0, y0, x1, y1 = face_px
    over_face = _white(img[y0:y1, x0:x1]) | _yellow(img[y0:y1, x0:x1])
    assert over_face.mean() < 0.01  # nada do texto em cima do rosto
    # o texto inteiro fica dentro do recorte 3:4 do meio (grade do perfil no TikTok/Instagram)
    assert rows.min() >= 240 and rows.max() <= 1680


def test_capa_vertical_no_layout_dividido_nao_cobre_a_camera():
    from clipador.media.thumbnail import compose_vertical_cover

    img = np.asarray(compose_vertical_cover(_base(cam_h=730), "pais desistem dos filhos", layout="facecam_split",
                                            cam_h=730, fonts_dir=_fonts()))
    rows = _text_rows(img)
    assert rows.min() > 730  # o texto comeca abaixo da emenda da camera
    assert rows.min() < 730 + 300  # e logo abaixo dela, onde o olho chega primeiro


def test_capa_vertical_sem_texto_e_o_quadro_limpo():
    from clipador.media.thumbnail import compose_vertical_cover

    base = _base()
    img = np.asarray(compose_vertical_cover(base, "", fonts_dir=_fonts()))
    assert len(_text_rows(img)) == 0
    assert np.abs(img.astype(int) - np.asarray(base).astype(int)).mean() < 12


def test_texto_desejado_por_formato():
    from clipador.media.cover import desired_text

    assert desired_text({"cover_text": "ELE NÃO ACEITOU"}, {}) == "ELE NÃO ACEITOU"
    assert desired_text(None, None) == ""
    horiz = {"format": "horizontal", "thumb_text": "A VIRADA"}
    assert desired_text({"cover_text": "DA IA"}, horiz) == "A VIRADA"  # o pedido na criacao do corte longo
    assert desired_text({"cover_text": "MEU TEXTO", "source": "editado manualmente"}, horiz) == "MEU TEXTO"
    assert desired_text({"cover_text": "DA IA"}, {"format": "horizontal"}) == "DA IA"


# ----------------------------------------------------------------------------- render: quadro limpo da capa
def test_render_tira_a_capa_antes_da_legenda_e_guarda_o_quadro_limpo(tiny_video, tmp_path):
    from clipador.media import cover
    from clipador.media.render import render_clip

    words = [{"t0": 0.2 + 0.3 * i, "t1": 0.45 + 0.3 * i, "text": "LEGENDA"} for i in range(20)]
    plan = {"layout": "fill", "crop": {"keyframes": [[0, 0.5]]}, "words": words, "cover_t": 2.0,
            "captions": {"enabled": True, "style": "karaoke", "font_size": 140, "position": 0.5},
            "hook": {"text": "GANCHO GIGANTE", "start": 0.0, "end": 6.0}, "audio": {"normalize": False}}
    res = render_clip(tiny_video, 0.0, 6.0, plan, tmp_path / "o", basename="clip_1", quality="preview")
    base = cover.base_path(res.cover)
    info = cover.read_info(res.cover)
    assert base.exists() and info["format"] == "vertical" and info["clean"] is True and info["text"] == ""
    assert res.cover.read_bytes() == base.read_bytes()  # sem texto da capa ainda: a capa e o quadro limpo
    with Image.open(base) as im:
        assert im.size == (1080, 1920)
        clean = np.asarray(im.convert("RGB")).astype(int)
    # o mesmo instante tirado do video final tem legenda e gancho queimados; o quadro limpo nao
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", "2.0", "-i", str(res.output), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    final = np.frombuffer(raw, np.uint8).reshape(1920, 1080, 3).astype(int)
    assert _white(final.astype(np.uint8)).sum() > 3 * max(1, _white(clean.astype(np.uint8)).sum())
    assert abs(Path(res.output).stat().st_size) > 0


def test_capa_cai_no_quadro_do_video_quando_o_ffmpeg_nao_entrega_o_quadro_limpo(tmp_path):
    from clipador.media import cover

    out = tmp_path / "clip_2.jpg"
    called = []
    cover.finish_render_cover(out, tmp_path / "nao-existe.png",
                              fallback=lambda: (called.append(1), Image.new("RGB", (8, 8)).save(out)))
    assert called and out.exists() and not cover.base_path(out).exists() and cover.read_info(out) is None


# ----------------------------------------------------------------------------- gancho: texto novo, capa nova
def _clip_with_base(tmp_path, meta=None, plan=None):
    from clipador.db import session_scope
    from clipador.media import cover
    from clipador.models import Clip, Project, Video

    out = tmp_path / "clips"
    out.mkdir()
    cov = out / "clip_9.jpg"
    _base((300, 300, 760, 700)).save(cov)
    cover.save_base(cov, cov, fmt="vertical", layout="fill", text="")
    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        v = Video(project_id=p.id, title="v", path="", status="ready")
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=p.id, start=0.0, end=10.0, title="c", status="rendered",
                 approval="pending", plan=plan or {"layout": "fill"}, meta=meta or {}, cover_path="")
        db.add(c)
        db.flush()
        cid = c.id
    return cid, cov


def test_gravar_o_corte_escreve_o_texto_da_capa_e_refaz_quando_ele_muda(tmp_path):
    from clipador.db import session_scope
    from clipador.media import cover
    from clipador.media import render  # noqa: F401  (liga o gancho, como no motor)
    from clipador.models import Clip

    cid, cov = _clip_with_base(tmp_path)
    # fim do render: o pipeline grava a capa e os textos da IA de uma vez
    with session_scope() as db:
        c = db.get(Clip, cid)
        c.cover_path, c.meta = str(cov), {"cover_text": "CHEGA DE CULPAR"}
    assert cover.read_info(cov)["text"] == "CHEGA DE CULPAR"
    with Image.open(cov) as im:
        first = np.asarray(im.convert("RGB"))
    assert _yellow(first).sum() > 3000
    # outra gravacao sem mudar o texto nao monta de novo
    stamp = cov.stat().st_mtime_ns
    with session_scope() as db:
        db.get(Clip, cid).title = "outro titulo"
    assert cov.stat().st_mtime_ns == stamp
    # texto editado: capa nova
    with session_scope() as db:
        c = db.get(Clip, cid)
        c.meta = {**c.meta, "cover_text": "PAIS ARRUMANDO A SALA"}
    assert cover.read_info(cov)["text"] == "PAIS ARRUMANDO A SALA"
    with Image.open(cov) as im:
        assert np.abs(np.asarray(im.convert("RGB")).astype(int) - first.astype(int)).mean() > 1
    # texto apagado: a capa volta a ser o quadro limpo
    with session_scope() as db:
        c = db.get(Clip, cid)
        c.meta = {**c.meta, "cover_text": ""}
    with Image.open(cov) as im:
        assert len(_text_rows(np.asarray(im.convert("RGB")))) == 0


def test_painel_edita_o_texto_da_capa_e_a_imagem_muda(logged, tiny_video, monkeypatch):
    from clipador.media import cover
    from tests.test_api import _processed_video

    _, clip = _processed_video(logged, tiny_video, monkeypatch)
    cid = clip["id"]
    full = logged.get(f"/api/clips/{cid}").json()
    r = logged.get(f"/api/clips/{cid}/cover")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    before = r.content
    meta = {**(full.get("meta") or {}), "cover_text": "Ele não aceitou isso"}
    assert logged.patch(f"/api/clips/{cid}", json={"meta": meta}).status_code == 200
    after = logged.get(f"/api/clips/{cid}/cover").content
    assert after != before
    from clipador.db import session_scope
    from clipador.models import Clip

    with session_scope() as db:
        cov = Path(db.get(Clip, cid).cover_path)
    assert cover.read_info(cov)["text"] == "Ele não aceitou isso"
    assert logged.get(f"/api/clips/{cid}").json()["dirty"] is False  # o video nao precisa renderizar de novo
    assert run_queue() == []


def test_corte_antigo_sem_quadro_limpo_renderiza_de_novo_para_ganhar_o_texto(logged, tiny_video, monkeypatch):
    from clipador.db import session_scope
    from clipador.media import cover
    from clipador.models import Clip
    from tests.test_api import _processed_video

    _, clip = _processed_video(logged, tiny_video, monkeypatch)
    cid = clip["id"]
    with session_scope() as db:
        cov = Path(db.get(Clip, cid).cover_path)
    cover.remove_cover_files(cov)  # como um corte renderizado antes desta versao
    full = logged.get(f"/api/clips/{cid}").json()
    meta = {**(full.get("meta") or {}), "cover_text": "Confiança leva tempo"}
    assert logged.patch(f"/api/clips/{cid}", json={"meta": meta}).status_code == 200
    assert run_queue() == [("clip.render", "succeeded")]
    info = cover.read_info(cov)
    assert info and info["text"] == "Confiança leva tempo"
    assert json.loads(cover.info_path(cov).read_text(encoding="utf-8"))["clean"] is True
