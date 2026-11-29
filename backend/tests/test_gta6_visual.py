"""Perfil visual GTA 6 (docs/playbook-gta6.md 5A/5B): so vale para o jogo GTA VI e nao muda os outros."""

from __future__ import annotations

import re

from clipador.editing import CORTES_CAPTIONS
from clipador.media.captions import HOOK_MAIN_MAX, HOOK_PAREN_MAX, PLAY_W, Word, build_ass, split_hook, two_lines
from clipador.profiles import (
    BASE_PROFILES,
    GAME_PROFILES,
    canonical_game,
    effective_values,
    features_used,
    game_profile,
)


def test_aliases_point_to_the_gta6_profile_and_other_games_stay():
    for name in ("GTA VI", "gta 6", "GTA6", "Grand Theft Auto VI", "grand theft auto 6"):
        assert canonical_game(name) == "GTA VI"
    assert canonical_game("GTA V") == "GTA V"
    assert canonical_game("Valorant") == "Valorant"
    assert canonical_game("") == ""


def test_gta6_profile_values():
    for key in BASE_PROFILES:
        v = effective_values(game_profile(key, "GTA VI"), key)
        assert v["duration"] == {"min": 12, "target": 28, "max": 55}
        assert v["pre_roll"] == 2.0 and v["post_roll"] == 2.5
        assert v["layout"] == "facecam_split" and v["cam_height"] == 0.40
        for cap in (v["captions"], v["cortes_captions"]):
            assert cap["style"] == "bold_pop" and cap["uppercase"] is True
            assert cap["highlight"] == "#FFE45E" and cap["max_words"] == 3 and cap["font"] == "Anton"
        assert v["hook"]["color"] == "#FFE45E" and v["hook"]["sub_line"] is True
    assert any("GTA VI" in f["feature"] for f in features_used(game_profile("funny", "GTA VI"), "funny"))


def test_other_profiles_are_untouched():
    for key, base in BASE_PROFILES.items():
        v = effective_values(None, key)
        assert v == base
        assert "cortes_captions" not in v and "sub_line" not in (v.get("hook") or {})
    assert CORTES_CAPTIONS["max_words"] == 5 and CORTES_CAPTIONS["style"] == "frase"
    assert "GTA V" not in GAME_PROFILES


def test_find_profile_uses_the_game_profile_only_for_gta6(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIPADOR_IGNORE_ROOT_ENV", "1")
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from clipador.models import Base
    from clipador.profiles import ensure_base_profiles, find_profile

    engine = create_engine(f"sqlite:///{tmp_path / 'p.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        ensure_base_profiles(db)
        gta = find_profile(db, "funny", "GTA VI", "pt")
        assert gta is not None and gta.game == "GTA VI" and gta.id is None  # sem linha nova no banco
        assert effective_values(gta, "funny")["duration"]["max"] == 55
        other = find_profile(db, "funny", "Valorant", "pt")
        assert other is not None and other.game == ""
        assert effective_values(other, "funny") == BASE_PROFILES["funny"]
        assert find_profile(db, "funny", "gta 6", "pt").game == "GTA VI"


def _words(text: str, t: float = 0.2) -> list[Word]:
    out = []
    for w in text.split():
        out.append(Word(t, t + 0.3, w))
        t += 0.35
    return out


def test_split_hook_limits():
    assert split_hook("NEM TUDO É COMO NA PROPAGANDA KKKK (CAIU NO BAIT DO TRAILER)") == (
        "NEM TUDO É COMO NA PROPAGANDA KKKK", "(CAIU NO BAIT DO TRAILER)")
    main, sub = split_hook("UMA FRASE MUITO MAIS LONGA DO QUE O LIMITE DE QUARENTA LETRAS AQUI "
                           "(E UM COMPLEMENTO QUE TAMBÉM PASSA DO LIMITE DE TRINTA)")
    assert len(main) <= HOOK_MAIN_MAX and len(sub) <= HOOK_PAREN_MAX
    assert sub.startswith("(") and sub.endswith(")")
    assert split_hook("SEM PARENTESES") == ("SEM PARENTESES", "")
    assert len(two_lines("ALAN VIU O MAPA DO GTA 6 PELA PRIMEIRA VEZ E NAO")) == 2


def test_gta6_hook_two_lines_yellow_and_white_inside_the_screen():
    hook = {"text": "NEM TUDO É COMO NA PROPAGANDA KKKK (CAIU NO BAIT DO TRAILER)", "start": 0, "end": 4,
            "position": 0.4, "style": "outline", "color": "#FFE45E", "sub_line": True, "uppercase": True}
    cap = {"style": "bold_pop", "font": "Anton", "size": 109, "uppercase": True, "max_words": 3,
           "highlight": "#FFE45E", "position": 0.499}
    ass = build_ass(_words("caramba mano olha isso aqui o carro voou"), cap, duration=6.0, hook=hook)
    hooks = [line for line in ass.splitlines() if ",HookOutline," in line and line.startswith("Dialogue")]
    assert len(hooks) == 2
    main, sub = hooks
    assert "\\c&H005EE4FF" in main and "NEM TUDO" in main and "PROPAGANDA KKKK" in main
    assert "(CAIU NO BAIT DO TRAILER)" in sub and "\\c&H" not in sub  # complemento branco
    y_main = int(re.search(r"\\pos\(\d+,(\d+)\)", main).group(1))
    y_sub = int(re.search(r"\\pos\(\d+,(\d+)\)", sub).group(1))
    seam = int(0.4 * 1920)
    # bloco centrado na emenda: so a 1a linha entra na camera (no maximo ~1/5 de baixo dela, longe do rosto)
    assert seam - 160 < y_main < seam and seam < y_sub < seam + 160
    caps = [line for line in ass.splitlines() if ",Cap," in line]
    assert caps
    for c in caps:  # MAIUSCULAS, 2 a 3 palavras por vez e a palavra falada em amarelo
        shown = re.sub(r"\{[^}]*\}", "", c.split(",0,0,0,,", 1)[1])
        assert shown == shown.upper() and 1 <= len(shown.split()) <= 3
        assert "\\c&H005EE4FF" in c
    # escala da frase cabe na largura util (nada sai da tela)
    scale = int(re.search(r"\\fscx(\d+)", main).group(1))
    assert scale <= 100 and PLAY_W == 1080


def test_white_hook_without_sub_line_is_unchanged():
    hook = {"text": "OLHA ISSO (SERIO)", "start": 0, "end": 3, "position": 0.4, "style": "outline",
            "color": "#FFFFFF"}
    ass = build_ass([], {"style": "none"}, duration=4.0, hook=hook)
    hooks = [line for line in ass.splitlines() if ",HookOutline," in line and line.startswith("Dialogue")]
    assert len(hooks) == 1 and "\\c&H" not in hooks[0] and "(SERIO)" in hooks[0]


def test_build_plan_cortes_keeps_frase_for_other_games_and_uses_gta6_captions(monkeypatch):
    from types import SimpleNamespace

    import clipador.editing as editing

    seen = {}

    def fake_framing(src, info, start, end, **kw):
        seen["preferred"] = kw.get("preferred")
        return SimpleNamespace(layout="facecam_split", reason="", face_keyframes=None,
                               to_dict=lambda: {"coverage": 1.0, "hud_outside": 0, "keyframes": [[0, 0.5]]},
                               full_frame_plan=lambda: None)

    monkeypatch.setattr(editing, "analyze_framing", fake_framing)
    monkeypatch.setattr(editing, "pick_cover_t", lambda *a, **k: 1.0)
    monkeypatch.setattr(editing, "black_clip", lambda *a, **k: False)
    monkeypatch.setattr(editing, "silent_clip", lambda *a, **k: False)
    info = SimpleNamespace(display_size=(1920, 1080), has_audio=True, width=1920, height=1080, duration=30.0)
    tr = SimpleNamespace(words=lambda a, b: [])
    sig = SimpleNamespace(rate=10, motion=[], duration=30.0)
    common = dict(src=None, info=info, start=0.0, end=10.0, kind="engracado", profile_key="funny", sig=sig, tr=tr,
                  peaks=[], hook_text="NEM TUDO É COMO NA PROPAGANDA KKKK (CAIU NO BAIT DO TRAILER)",
                  facecam={"x": 0.02, "y": 0.5, "w": 0.25, "h": 0.44}, edit_style="cortes", intensity=0.0)
    gta = editing.build_plan(profile=effective_values(game_profile("funny", "GTA VI"), "funny"), **common)
    assert gta["captions"]["style"] == "bold_pop" and gta["captions"]["max_words"] == 3
    assert gta["captions"]["uppercase"] is True and gta["hook"]["color"] == "#FFE45E"
    assert gta["hook"]["sub_line"] is True and gta["hook"]["text"].endswith("(CAIU NO BAIT DO TRAILER)")
    assert seen["preferred"] == "facecam_split"
    other = editing.build_plan(profile=effective_values(None, "funny"), **common)
    assert other["captions"]["style"] == "frase" and other["captions"]["max_words"] == 5
    assert other["hook"]["color"] == "#FFFFFF" and "sub_line" not in other["hook"]
    assert len(other["hook"]["text"]) == 60 and seen["preferred"] == "auto"
    # a identidade visual do projeto tambem pode escolher quantas palavras por vez
    brand = {"captions": {"style": "bold_pop", "max_words": 2}}
    assert editing.build_plan(profile=effective_values(None, "funny"), brand=brand, **common)["captions"]["max_words"] == 2


def test_gta6_big_hook_starts_below_the_face_and_fits_the_screen():
    from clipador.media.captions import size_for_cap_height

    hook = {"text": "TENTOU SUMIR COM A FOTO (DA PRÓPRIA CASA)", "start": 0, "end": 4, "position": 0.388,
            "align": "top", "style": "outline", "color": "#FFE45E", "sub_line": True, "uppercase": True,
            "cap_px": 85, "sub_cap_px": 58}
    ass = build_ass([], {"style": "none"}, duration=5.0, hook=hook)
    assert f"Style: HookOutline,Anton,{size_for_cap_height('Anton', 85)}," in ass
    hooks = [line for line in ass.splitlines() if ",HookOutline," in line and line.startswith("Dialogue")]
    assert len(hooks) == 3  # 2 linhas da frase (quebrada antes de encolher) + complemento
    ys = [int(re.search(r"\\pos\(\d+,(\d+)\)", h).group(1)) for h in hooks]
    assert ys == sorted(ys) and ys[0] >= int(0.388 * 1920) and ys[-1] < 0.6 * 1920
    assert all("\\an8" in h for h in hooks)
    assert "\\bord11" in hooks[0] and "\\shad4" in hooks[0] and "\\c&H005EE4FF" in hooks[0]
    assert "(DA PRÓPRIA CASA)" in hooks[2] and "\\c&H" not in hooks[2]
    for h in hooks:  # nada sai da tela
        assert int(re.search(r"\\fscx(\d+)", h).group(1)) <= 100


def test_build_plan_gta6_big_text_in_the_game_area_and_scene_change_goes_full_frame(monkeypatch):
    from types import SimpleNamespace

    import clipador.editing as editing
    from clipador.media.captions import size_for_cap_height

    def framing(layout):
        return SimpleNamespace(layout=layout, reason="", face_keyframes=None,
                               to_dict=lambda: {"coverage": 1.0, "hud_outside": 0, "keyframes": [[0, 0.5]]},
                               full_frame_plan=lambda: None)

    calls = []
    monkeypatch.setattr(editing, "analyze_framing",
                        lambda *a, **kw: calls.append(kw.get("preferred")) or framing(
                            "fit" if kw.get("preferred") == "fit" else "facecam_split"))
    monkeypatch.setattr(editing, "pick_cover_t", lambda *a, **k: 1.0)
    monkeypatch.setattr(editing, "black_clip", lambda *a, **k: False)
    monkeypatch.setattr(editing, "silent_clip", lambda *a, **k: False)
    info = SimpleNamespace(display_size=(1920, 1080), has_audio=True, width=1920, height=1080, duration=30.0)
    common = dict(src=None, info=info, start=0.0, end=10.0, kind="engracado", profile_key="funny",
                  sig=SimpleNamespace(rate=10, motion=[], duration=30.0), tr=SimpleNamespace(words=lambda a, b: []),
                  peaks=[], hook_text="TENTOU SUMIR COM A FOTO (DA PRÓPRIA CASA)",
                  facecam={"x": 0.02, "y": 0.5, "w": 0.25, "h": 0.44}, edit_style="cortes", intensity=0.0,
                  layout_pref="facecam_split")
    gta_values = effective_values(game_profile("funny", "GTA VI"), "funny")

    # streamer na camera o corte todo: camera + jogo, legenda e gancho grandes
    monkeypatch.setattr(editing, "cam_face_share", lambda *a, **k: {"share": 0.9, "elsewhere": 0, "n": 10})
    gta = editing.build_plan(profile=gta_values, **common)
    assert gta["layout"] == "facecam_split"
    cap, hook = gta["captions"], gta["hook"]
    assert cap["size"] == size_for_cap_height("Anton", 85) and cap["shadow"] == 5
    cam_h = gta["split"]["cam_h"]
    assert cam_h / 1920 < cap["position"] <= (1920 - 280 - 85) / 1920  # area do jogo, fora da faixa do Shorts
    assert hook["align"] == "top" and hook["cap_px"] == 85 and hook["sub_cap_px"] == 58
    assert (cam_h - 40) / 1920 <= hook["position"] <= cam_h / 1920  # comeca na emenda, nao sobe no rosto

    # troca de cena (rosto fora do retangulo na maior parte do corte): quadro inteiro, motivo no plano
    monkeypatch.setattr(editing, "cam_face_share", lambda *a, **k: {"share": 0.1, "elsewhere": 8, "n": 10})
    moved = editing.build_plan(profile=gta_values, **common)
    assert moved["layout"] == "fit" and "Troca de cena" in moved["layout_reason"] and moved["facecam"] is None
    assert moved["captions"]["size"] == size_for_cap_height("Anton", 85) and "align" not in moved["hook"]

    # rosto em parte do corte, ou nenhum rosto reconhecivel em lugar nenhum (avatar): fica camera + jogo
    for stats in ({"share": 0.5, "elsewhere": 5, "n": 10}, {"share": 0.0, "elsewhere": 0, "n": 10}, None):
        monkeypatch.setattr(editing, "cam_face_share", lambda *a, _s=stats, **k: _s)
        assert editing.build_plan(profile=gta_values, **common)["layout"] == "facecam_split"

    # outros jogos: sem conferencia de cena e sem texto grande (legenda da emenda continua com ~60 px)
    monkeypatch.setattr(editing, "cam_face_share", lambda *a, **k: {"share": 0.0, "elsewhere": 8, "n": 10})
    other = editing.build_plan(profile=effective_values(None, "funny"), **common)
    assert other["layout"] == "facecam_split" and "cap_px" not in other["captions"]
    assert other["captions"]["size"] <= size_for_cap_height("Poppins ExtraBold", 60)
    assert "cap_px" not in other["hook"] and "align" not in other["hook"]
