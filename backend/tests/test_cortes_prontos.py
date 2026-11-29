"""Cortes prontos vao sozinhos para a pasta (Videos/Clipador) com capa e texto; rejeitar tira de la."""
from __future__ import annotations

from pathlib import Path

from clipador import exports
from clipador.db import session_scope
from clipador.models import Clip, Project, Video


def _clip(tmp_path: Path, title: str = "CELLBIT SOFREU DANO: NA LIVE?") -> int:
    mp4 = tmp_path / "out.mp4"
    mp4.write_bytes(b"video")
    jpg = tmp_path / "capa.jpg"
    jpg.write_bytes(b"capa")
    with session_scope() as db:
        p = Project(name="P")
        db.add(p)
        db.flush()
        v = Video(project_id=p.id, title="Live do cellbit", status="ready")
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=p.id, start=0, end=30, status="rendered", title="Reação",
                 output_path=str(mp4), cover_path=str(jpg),
                 meta={"youtube": {"title": title, "description": "Corte da live.", "hashtags": ["cellbit", "#cortes"]},
                       "tiktok": {"caption": "olha isso", "hashtags": ["fyp"]}})
        db.add(c)
        db.flush()
        return c.id


def test_corte_renderizado_vai_para_a_pasta_com_capa_e_texto(tmp_path):
    cid = _clip(tmp_path)
    files = [Path(f) for f in exports.export_clip(cid)]
    assert {f.suffix for f in files} == {".mp4", ".jpg", ".txt"}
    folder = files[0].parent
    assert folder.parent == exports.export_root()
    assert folder.name.endswith("Live do cellbit")
    mp4 = next(f for f in files if f.suffix == ".mp4")
    assert mp4.name == f"corte-{cid:03d} - CELLBIT SOFREU DANO NA LIVE.mp4"  # sem caracteres proibidos no Windows
    assert mp4.read_bytes() == b"video"
    text = next(f for f in files if f.suffix == ".txt").read_text(encoding="utf-8-sig")
    assert "CELLBIT SOFREU DANO: NA LIVE?" in text and "#cellbit #cortes" in text and "olha isso" in text


def test_renderizar_de_novo_com_outro_titulo_troca_os_arquivos(tmp_path):
    cid = _clip(tmp_path)
    first = exports.export_clip(cid)
    with session_scope() as db:
        c = db.get(Clip, cid)
        c.meta = {**c.meta, "youtube": {**c.meta["youtube"], "title": "TITULO NOVO"}}
    second = exports.export_clip(cid)
    assert all(not Path(f).exists() for f in first)
    assert all(Path(f).exists() for f in second) and "TITULO NOVO" in second[0]


def test_rejeitar_e_excluir_pelo_editor_tiram_o_corte_da_pasta(client, tmp_path):
    client.post("/api/auth/setup", json={"username": "admin", "password": "senha-forte-123"})
    a, b = _clip(tmp_path), _clip(tmp_path, "OUTRO CORTE")
    fa, fb = exports.export_clip(a), exports.export_clip(b)
    assert client.post(f"/api/clips/{a}/reject").status_code == 200
    assert all(not Path(f).exists() for f in fa)
    assert client.delete(f"/api/clips/{b}").status_code == 200
    assert all(not Path(f).exists() for f in fb)


def test_corte_rejeitado_sai_da_pasta(tmp_path):
    cid = _clip(tmp_path)
    files = exports.export_clip(cid)
    with session_scope() as db:
        c = db.get(Clip, cid)
        c.approval = "rejected"
        exports.unexport(c)
    assert all(not Path(f).exists() for f in files)
    assert exports.export_clip(cid) == []  # rejeitado nao volta sozinho


def test_desligado_nao_salva_nada(tmp_path, monkeypatch):
    from clipador import settings_store

    monkeypatch.setenv("CLIPADOR_AUTO_EXPORT", "0")
    settings_store.reload_settings()
    assert exports.export_clip(_clip(tmp_path)) == []


def test_nunca_apaga_arquivo_fora_da_pasta_de_cortes_prontos(tmp_path):
    cid = _clip(tmp_path)
    alheio = tmp_path / "outro-lugar" / "corte-001 - meu video.mp4"
    alheio.parent.mkdir()
    alheio.write_bytes(b"do usuario")
    with session_scope() as db:
        c = db.get(Clip, cid)
        c.signals = {"exportado": [str(alheio)]}
    exports.export_clip(cid)
    with session_scope() as db:
        exports.unexport(db.get(Clip, cid))
    assert alheio.read_bytes() == b"do usuario"


def test_pasta_videos_bloqueada_usa_cortes_do_clipador(tmp_path, monkeypatch):
    # "Protecao contra ransomware" do Windows: gravar em Videos falha. O corte vai para <usuario>/Cortes do Clipador.
    from clipador import settings_store

    bloqueio = tmp_path / "arquivo"
    bloqueio.write_text("nao e pasta")
    monkeypatch.setenv("CLIPADOR_EXPORT_DIR", str(bloqueio / "Clipador"))
    settings_store.reload_settings()
    monkeypatch.setattr(exports.Path, "home", classmethod(lambda cls: tmp_path / "usuario"))
    files = [Path(f) for f in exports.export_clip(_clip(tmp_path))]
    assert files and all(f.is_relative_to(tmp_path / "usuario" / "Cortes do Clipador") for f in files)


def test_corte_com_a_mesma_fala_de_um_anterior_vai_para_repetidos(tmp_path):
    # live "24 horas" que retransmite trechos (Jogatividade05, 19/11/2026): o mesmo lance virava dois cortes
    fala = [{"text": t} for t in "então assim já fiz isso no caso eu não quero mais com normal tomar aquela tadala".split()]
    a, b = _clip(tmp_path, "PRIMEIRO"), _clip(tmp_path, "SEGUNDO")
    with session_scope() as db:
        for cid in (a, b):
            c = db.get(Clip, cid)
            c.plan = {"words": fala}
        db.get(Clip, b).project_id = db.get(Clip, a).project_id
    fa, fb = exports.export_clip(a), exports.export_clip(b)
    assert Path(fa[0]).parent.name != "repetidos"
    assert Path(fb[0]).parent.name == "repetidos"
    txt = next(f for f in fb if f.endswith(".txt"))
    assert f"repete o corte {a:03d}" in Path(txt).read_text(encoding="utf-8-sig")
