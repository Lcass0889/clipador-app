"""Perfis de edicao.

Cada perfil parte de uma base editorial (ponto de partida) e recebe ajustes derivados das referencias
pesquisadas. Os ajustes guardam a evidencia que os sustenta e sao tratados como hipoteses a testar,
nunca como garantia de desempenho.
"""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import EditingProfile

MOMENT_KINDS = {
    "jogada": "Jogada impressionante",
    "vitoria": "Vitória",
    "derrota": "Derrota inesperada",
    "fail": "Fail",
    "engracado": "Momento engraçado",
    "reacao": "Reação",
    "susto": "Susto ou tensão",
    "dica": "Dica ou tutorial",
    "historia": "História ou acontecimento inesperado",
}

KIND_TO_PROFILE = {
    "jogada": "competitive", "vitoria": "competitive",
    "fail": "funny", "engracado": "funny", "reacao": "funny",
    "susto": "horror",
    "dica": "tutorial",
    "historia": "story", "derrota": "story",
}

PROFILE_NAMES = {
    "competitive": "Gameplay competitivo e highlights",
    "funny": "Momentos engraçados e fails",
    "horror": "Terror, suspense e sustos",
    "tutorial": "Tutoriais e dicas rápidas",
    "story": "Histórias e acontecimentos inesperados",
}

BASE_PROFILES: dict[str, dict[str, Any]] = {
    "competitive": {
        "duration": {"min": 14, "target": 26, "max": 45},
        "pre_roll": 5.0, "post_roll": 3.0,
        "captions": {"style": "bold_pop", "font": "Anton", "size": 112, "primary": "#FFFFFF",
                     "highlight": "#FFE45E", "outline": "#000000", "position": 0.68, "uppercase": True,
                     "max_words": 3},
        "zoom": {"style": "punch", "scale": 1.2, "max": 3},
        "sfx": {"hook": "whoosh", "peak": "impact", "gain_db": -9, "max": 3},
        "silence": {"enabled": True, "max_pause": 0.6},
        "hook": {"enabled": True, "duration": 2.6},
        "transitions": {"intro": "zoom_in", "outro": "none"},
        "notes": "Começa perto da ação, mantém a preparação mínima da jogada e termina logo após o desfecho.",
    },
    "funny": {
        "duration": {"min": 10, "target": 22, "max": 40},
        "pre_roll": 4.5, "post_roll": 3.5,
        "captions": {"style": "bold_pop", "font": "Luckiest Guy", "size": 96, "primary": "#FFFFFF",
                     "highlight": "#7CFF6B", "outline": "#000000", "position": 0.68, "uppercase": True,
                     "max_words": 3},
        "zoom": {"style": "punch", "scale": 1.26, "max": 2},
        "sfx": {"hook": "pop", "peak": "ding", "gain_db": -11, "max": 2},
        "silence": {"enabled": True, "max_pause": 0.9},
        "hook": {"enabled": True, "duration": 2.4},
        "transitions": {"intro": "none", "outro": "none"},
        "notes": "Preserva o tempo de comédia: pausas antes da piada não são encurtadas e a reação fica no final.",
    },
    "horror": {
        "duration": {"min": 15, "target": 30, "max": 50},
        "pre_roll": 9.0, "post_roll": 3.5,
        "captions": {"style": "clean", "font": "Poppins ExtraBold", "size": 104, "primary": "#F5F5F5",
                     "highlight": "#FF4D4D", "outline": "#000000", "position": 0.72, "uppercase": False,
                     "max_words": 5},
        "zoom": {"style": "smooth", "scale": 1.14, "max": 1},
        "sfx": {"hook": "", "peak": "", "gain_db": -12, "max": 0},
        "silence": {"enabled": False, "max_pause": 1.6},
        "hook": {"enabled": True, "duration": 3.0, "font": "Creepster"},
        "transitions": {"intro": "none", "outro": "fade"},
        "notes": "O silêncio faz parte do suspense: nada é cortado antes do susto e o som original é preservado.",
    },
    "tutorial": {
        "duration": {"min": 15, "target": 32, "max": 58},
        "pre_roll": 1.0, "post_roll": 1.0,
        "captions": {"style": "clean", "font": "Poppins ExtraBold", "size": 104, "primary": "#FFFFFF",
                     "highlight": "#4FC3F7", "outline": "#000000", "position": 0.72, "uppercase": False,
                     "max_words": 5},
        "zoom": {"style": "smooth", "scale": 1.1, "max": 1},
        "sfx": {"hook": "pop", "peak": "", "gain_db": -13, "max": 1},
        "silence": {"enabled": True, "max_pause": 0.45},
        "hook": {"enabled": True, "duration": 3.2},
        "transitions": {"intro": "none", "outro": "none"},
        "notes": "A dica aparece completa e clara; interface e HUD relevantes ficam visíveis.",
    },
    "story": {
        "duration": {"min": 20, "target": 38, "max": 58},
        "pre_roll": 6.0, "post_roll": 3.0,
        "captions": {"style": "karaoke", "font": "Archivo Black", "size": 84, "primary": "#FFFFFF",
                     "highlight": "#FFB703", "outline": "#000000", "position": 0.68, "uppercase": True,
                     "max_words": 3},
        "zoom": {"style": "punch", "scale": 1.15, "max": 2},
        "sfx": {"hook": "whoosh", "peak": "impact", "gain_db": -12, "max": 1},
        "silence": {"enabled": True, "max_pause": 0.7},
        "hook": {"enabled": True, "duration": 3.0},
        "transitions": {"intro": "none", "outro": "none"},
        "notes": "Mantém começo, desenvolvimento e conclusão para a história fazer sentido sozinha.",
    },
}


# Perfis por jogo, escritos a mao a partir dos cortes conferidos (docs/playbook-gta6.md, secoes 3 e 5). Valem para
# todos os tipos de momento daquele jogo e so para ele; os outros jogos seguem a base acima.
# "cortes_captions": legenda usada no estilo "cortes de live" (sem isso o estilo cortes impoe a legenda em frases).
# "hook.sub_line": o gancho aceita uma 2a linha menor e branca com o complemento entre parenteses.
GTA6_CAPTIONS = {"style": "bold_pop", "font": "Anton", "size": 112, "primary": "#FFFFFF", "highlight": "#FFE45E",
                 "outline": "#000000", "uppercase": True, "max_words": 3}
GAME_PROFILES: dict[str, dict[str, Any]] = {
    "GTA VI": {
        # playbook: o lance de GTA 6 rende em 20 a 35 s (o motor mira 28); o teto de 55 s e para o desabafo ou a
        # opiniao com conclusao (o Short BR mais visto da 1a semana, 1,4 mi, e um desabafo de 59 s), longe dos 60 s
        "duration": {"min": 12, "target": 28, "max": 55},
        "pre_roll": 2.0, "post_roll": 2.5,
        "layout": "facecam_split", "cam_height": 0.40,
        "captions": dict(GTA6_CAPTIONS),
        "cortes_captions": dict(GTA6_CAPTIONS),
        # texto grande como nos cortes virais de GTA 6 (no 1080x1920): legenda com maiusculas de ~85 px no meio da
        # area do jogo (abaixo da camera, longe do minimapa e da faixa de baixo do Shorts) e gancho de ~85 px com o
        # complemento de ~58 px, no topo da area do jogo (nunca em cima do rosto)
        "split_text": {"caption_cap_px": 85, "caption_game_y": 0.5, "hook_cap_px": 85, "hook_sub_cap_px": 58},
        "hook": {"enabled": True, "color": "#FFE45E", "sub_line": True},
        "notes": "GTA 6: cortes de 20 a 35 s que começam no meio do momento, câmera em cima (~40%), legenda grande em "
                 "MAIÚSCULAS de 2 a 3 palavras com a palavra falada em amarelo e o gancho amarelo grande com o "
                 "complemento entre parênteses embaixo.",
    },
}
GAME_ALIASES = {"gtavi": "GTA VI", "gta6": "GTA VI", "grandtheftautovi": "GTA VI", "grandtheftauto6": "GTA VI"}


def canonical_game(game: str | None) -> str:
    """Nome do jogo com perfil proprio ("gta 6", "GTA6", "Grand Theft Auto VI" -> "GTA VI"); outros ficam iguais."""
    raw = str(game or "").strip()
    return GAME_ALIASES.get("".join(ch for ch in raw.lower() if ch.isalnum()), raw)


def deep_merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        elif v is not None:
            out[k] = copy.deepcopy(v)
    return out


def ensure_base_profiles(db: Session) -> None:
    """Garante que os cinco perfis genericos existam."""
    for key, base in BASE_PROFILES.items():
        row = db.scalars(select(EditingProfile).where(
            EditingProfile.key == key, EditingProfile.game == "", EditingProfile.language == "")).first()
        if row is None:
            db.add(EditingProfile(key=key, name=PROFILE_NAMES[key], game="", language="", base=base))
        elif row.base != base:
            row.base = base
    db.commit()


def find_profile(db: Session, key: str, game: str = "", language: str = "") -> EditingProfile | None:
    """Procura do mais especifico (jogo + idioma) para o generico."""
    if key not in BASE_PROFILES:
        key = "competitive"
    game_key = canonical_game(game)
    for g, lang in ((game, language), (game, ""), ("", language), ("", "")):
        row = db.scalars(select(EditingProfile).where(
            EditingProfile.key == key, EditingProfile.game == g, EditingProfile.language == lang)).first()
        if row is not None and (row.sample_size > 0 or (g == "" and lang == "")):
            if g == "" and game_key in GAME_PROFILES:
                return game_profile(key, game_key)
            return row
    if game_key in GAME_PROFILES:
        return game_profile(key, game_key)
    return None


def game_profile(key: str, game: str) -> EditingProfile:
    """Perfil escrito a mao para um jogo (GAME_PROFILES), sem linha no banco: nao conta como referencia analisada."""
    base = deep_merge(BASE_PROFILES.get(key, BASE_PROFILES["competitive"]), GAME_PROFILES[game])
    return EditingProfile(key=key, name=f"{PROFILE_NAMES.get(key, key)} · {game}", game=game, language="",
                          base=base, derived={}, overrides={}, reference_ids=[], sample_size=0, analyzed_at=None)


def effective_values(profile: EditingProfile | None, key: str) -> dict:
    base = BASE_PROFILES.get(key, BASE_PROFILES["competitive"])
    if profile is None:
        return copy.deepcopy(base)
    start = profile.base or base
    game_key = canonical_game(profile.game)
    if game_key in GAME_PROFILES:
        # o perfil escrito para o jogo vale como base; o que as referencias analisadas do jogo mediram vem por cima
        start = deep_merge(start, GAME_PROFILES[game_key])
    derived_values = {k: v.get("value") for k, v in (profile.derived or {}).items()
                      if isinstance(v, dict) and "value" in v and v.get("apply", True)}
    merged = deep_merge(start, _expand(derived_values))
    return deep_merge(merged, profile.overrides or {})


def _expand(flat: dict[str, Any]) -> dict:
    """{'duration.target': 24} -> {'duration': {'target': 24}}"""
    out: dict[str, Any] = {}
    for path, value in flat.items():
        cur = out
        parts = path.split(".")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = value
    return out


def features_used(profile: EditingProfile | None, key: str) -> list[dict]:
    """Lista legivel do que veio das referencias e do que e a base editorial (para mostrar ao usuario)."""
    out: list[dict] = []
    base = BASE_PROFILES.get(key, BASE_PROFILES["competitive"])
    derived = (profile.derived or {}) if profile else {}
    for path, item in derived.items():
        if not isinstance(item, dict) or "value" not in item:
            continue
        out.append({"feature": item.get("label", path), "value": item.get("display", str(item["value"])),
                    "source": "referências", "evidence": item.get("evidence", ""),
                    "sample": item.get("n", 0), "applied": bool(item.get("apply", True)),
                    "confidence": item.get("confidence", "hipótese")})
    game_key = canonical_game(profile.game) if profile else ""
    if game_key in GAME_PROFILES:
        out.append({"feature": f"Perfil do jogo {game_key}", "value": GAME_PROFILES[game_key].get("notes", ""),
                    "source": "cortes conferidos", "evidence": "Cortes de live do lançamento mais vistos no Brasil.",
                    "sample": 0, "applied": True, "confidence": "hipótese"})
    out.append({"feature": "Diretriz do perfil", "value": base.get("notes", ""), "source": "base editorial",
                "evidence": "Ponto de partida do Clipador, ajustável.", "sample": 0, "applied": True,
                "confidence": "padrão"})
    return out
