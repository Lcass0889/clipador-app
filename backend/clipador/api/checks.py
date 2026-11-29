"""Conferencia dos campos livres (JSON) que chegam do painel.

Preferencias do projeto, marca, plano de edicao do corte e ajustes de perfil sao dicionarios abertos: sem conferir o
tipo de cada valor, um texto no lugar de um numero era gravado e quebrava outra tela depois (render, lista de cortes,
publicacao). Aqui cada valor e convertido para o tipo esperado ou a requisicao volta com 400 e uma mensagem clara.
"""

from __future__ import annotations

import math
import re
from typing import Any

from fastapi import HTTPException

HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def bad(message: str) -> HTTPException:
    return HTTPException(400, message)


def number(value: Any, what: str, lo: float | None = None, hi: float | None = None, *,
           integer: bool = False) -> float | int:
    """Numero finito (aceita texto numerico, como vem de um campo), limitado a [lo, hi]."""
    if isinstance(value, bool) or value is None:
        raise bad(f"“{what}” precisa ser um número.")
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise bad(f"“{what}” precisa ser um número.") from exc
    if not math.isfinite(f):
        raise bad(f"“{what}” precisa ser um número finito.")
    if lo is not None:
        f = max(lo, f)
    if hi is not None:
        f = min(hi, f)
    return int(round(f)) if integer else f


def boolean(value: Any, what: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise bad(f"“{what}” precisa ser verdadeiro ou falso.")


def text(value: Any, what: str, max_len: int, *, strip: bool = True) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise bad(f"“{what}” precisa ser um texto.")
    out = value.strip() if strip else value
    return out[:max_len]


def choice(value: Any, what: str, options, default: str) -> str:
    """Texto de uma lista fechada; um texto desconhecido vira o padrao, outro tipo e erro."""
    if value is None:
        return default
    if not isinstance(value, str):
        raise bad(f"“{what}” precisa ser um texto.")
    return value if value in options else default


def color(value: Any, what: str) -> str:
    if not isinstance(value, str) or not HEX_COLOR.match(value.strip()):
        raise bad(f"“{what}” precisa ser uma cor no formato #RRGGBB.")
    return value.strip()


def text_list(value: Any, what: str, max_items: int, max_len: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise bad(f"“{what}” precisa ser uma lista.")
    out = []
    for item in value:
        if isinstance(item, (dict, list)) or item is None:
            raise bad(f"“{what}” só aceita textos.")
        s = str(item).strip()[:max_len]
        if s:
            out.append(s)
    return out[:max_items]


def mapping(value: Any, what: str, *, optional: bool = False) -> dict | None:
    if value is None and optional:
        return None
    if not isinstance(value, dict):
        raise bad(f"“{what}” está em formato inválido.")
    return value


def items(value: Any, what: str, max_items: int = 500) -> list[dict]:
    """Lista de objetos (legendas, textos, zooms, efeitos)."""
    if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
        raise bad(f"“{what}” está em formato inválido.")
    return value[:max_items]


# ----------------------------------------------------------------------------- plano de edicao do corte
def _numbers(obj: dict, what: str, keys: dict[str, tuple[float | None, float | None]], *,
             required: tuple[str, ...] = ()) -> dict:
    out = dict(obj)
    for key in required:
        if key not in out:
            raise bad(f"“{what}” está incompleto (falta {key}).")
    for key, (lo, hi) in keys.items():
        if key in out and out[key] is not None:
            out[key] = float(number(out[key], f"{what} ({key})", lo, hi))
    return out


def _texts(obj: dict, what: str, keys: tuple[str, ...], max_len: int = 200) -> dict:
    out = dict(obj)
    for key in keys:
        if key in out and out[key] is not None:
            out[key] = text(out[key], f"{what} ({key})", max_len, strip=False)
    return out


def _bools(obj: dict, what: str, keys: tuple[str, ...]) -> dict:
    out = dict(obj)
    for key in keys:
        if key in out and out[key] is not None:
            out[key] = boolean(out[key], f"{what} ({key})")
    return out


def clean_plan_patch(incoming: dict, *, layouts, fonts, caption_styles) -> dict:
    """Confere o tipo de cada parte do plano enviada pelo editor. A logica de cada parte (layout, legenda, abertura...)
    continua em patch_clip; aqui so entra o que o renderizador consegue ler."""
    out = dict(incoming)
    if "layout" in out:
        if not isinstance(out["layout"], str) or out["layout"] not in layouts:
            raise bad("Layout inválido.")
    for key in ("layout_manual", "crop_manual"):
        if key in out:
            out[key] = boolean(out[key], "Ajuste manual")
    if "fps" in out:
        out["fps"] = 60 if number(out["fps"], "Quadros por segundo") >= 50 else 30
    if "cover_t" in out:
        out["cover_t"] = float(number(out["cover_t"], "Momento da capa", 0.0, 4 * 3600))
    if "crop" in out:
        crop = mapping(out["crop"], "Enquadramento")
        frames = crop.get("keyframes", [])
        if not isinstance(frames, list):
            raise bad("“Enquadramento” está em formato inválido.")
        keyframes = []
        for item in frames[:2000]:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise bad("“Enquadramento” está em formato inválido.")
            keyframes.append([float(number(item[0], "Enquadramento (tempo)", 0.0)),
                              float(number(item[1], "Enquadramento (posição)", 0.0, 1.0))])
        out["crop"] = {**crop, "keyframes": keyframes or [[0.0, 0.5]]}
    if "facecam" in out and out["facecam"] is not None:
        cam = mapping(out["facecam"], "Área da câmera")
        rect = {k: float(number(cam.get(k), f"Área da câmera ({k})", 0.0, 1.0)) for k in ("x", "y", "w", "h")}
        rect["w"], rect["h"] = min(rect["w"], 1.0 - rect["x"]), min(rect["h"], 1.0 - rect["y"])
        if rect["w"] < 0.03 or rect["h"] < 0.03:
            raise bad("A área da câmera é pequena demais.")
        out["facecam"] = {**cam, **rect}
    if "captions" in out:
        cap = mapping(out["captions"], "Legendas")
        cap = _numbers(cap, "Legendas", {"size": (20, 260), "position": (0.0, 1.0), "max_words": (1, 12)})
        cap = _bools(cap, "Legendas", ("uppercase", "enabled"))
        if cap.get("font") is not None and (not isinstance(cap["font"], str) or cap["font"] not in fonts):
            raise bad("Legendas: fonte desconhecida.")
        if cap.get("style") is not None and (not isinstance(cap["style"], str) or cap["style"] not in caption_styles):
            raise bad("Legendas: estilo desconhecido.")
        for key in ("primary", "highlight", "outline"):
            if key in cap and cap[key] is not None:
                cap[key] = color(cap[key], "Cor da legenda")
        for key in ("max_words", "size"):
            if cap.get(key) is not None:
                cap[key] = int(cap[key])
        out["captions"] = cap
    if "words" in out:
        words = []
        for w in items(out["words"], "Legenda (palavras)", 20000):
            w = _numbers(w, "Legenda (palavra)", {"t0": (0.0, None), "t1": (0.0, None)}, required=("t0", "t1"))
            words.append({"t0": w["t0"], "t1": w["t1"], "text": text(w.get("text"), "Legenda (texto)", 80)})
        out["words"] = words
    if "hook" in out and out["hook"] is not None:
        hook = mapping(out["hook"], "Gancho")
        hook = _numbers(hook, "Gancho", {"start": (0.0, None), "end": (0.0, None), "position": (0.0, 1.0)})
        hook = _texts(_bools(hook, "Gancho", ("uppercase", "persistent", "enabled")), "Gancho",
                      ("text", "style", "font"))
        for key in ("background", "color"):
            if key in hook and hook[key] is not None:
                hook[key] = color(hook[key], "Cor do gancho")
        out["hook"] = hook
    if "texts" in out:
        out["texts"] = [_texts(_numbers(t, "Texto na tela", {"start": (0.0, None), "end": (0.0, None),
                                                              "position": (0.0, 1.0)}, required=("start", "end")),
                               "Texto na tela", ("text",))
                        for t in items(out["texts"], "Textos na tela", 50)]
    if "zooms" in out:
        out["zooms"] = [_texts(_numbers(z, "Zoom", {"t": (0.0, None), "duration": (0.1, 30.0), "scale": (1.0, 3.0)},
                                        required=("t",)), "Zoom", ("ease",))
                        for z in items(out["zooms"], "Zooms", 50)]
    if "sfx" in out:
        out["sfx"] = [_texts(_numbers(x, "Efeito sonoro", {"t": (0.0, None), "gain_db": (-40.0, 12.0)},
                                      required=("t",)), "Efeito sonoro", ("name",), 60)
                      for x in items(out["sfx"], "Efeitos sonoros", 50)]
    if "transitions" in out:
        out["transitions"] = _texts(mapping(out["transitions"], "Transições"), "Transições", ("intro", "outro"), 30)
    if "silence" in out:
        sil = _numbers(mapping(out["silence"], "Pausas"), "Pausas", {"max_pause": (0.1, 10.0),
                                                                     "min_dead_s": (0.1, 60.0)})
        out["silence"] = _bools(sil, "Pausas", ("enabled",))
    if "audio" in out:
        audio = _numbers(mapping(out["audio"], "Áudio"), "Áudio", {"gain_db": (-30.0, 30.0),
                                                                  "music_gain_db": (-60.0, 6.0)})
        audio = _bools(audio, "Áudio", ("normalize", "denoise", "tame_peaks"))
        if audio.get("music_id") is not None:
            audio["music_id"] = number(audio["music_id"], "Música", 1, None, integer=True)
        if audio.get("bleep") is not None:
            bleep = _numbers(mapping(audio["bleep"], "Bipe"), "Bipe", {"until": (0.0, None)})
            audio["bleep"] = _texts(bleep, "Bipe", ("mode",), 20)
        out["audio"] = audio
    if "brand" in out:
        out["brand"] = _bools(mapping(out["brand"], "Marca"), "Marca", ("logo", "cta"))
    if "split" in out:
        split = mapping(out["split"], "Divisão da tela")
        if "cam_h" in split:
            split = {**split, "cam_h": number(split["cam_h"], "Altura da câmera", integer=True)}
        out["split"] = split
    if out.get("nametag") is not None:
        out["nametag"] = _bools(_texts(mapping(out["nametag"], "Canal na tela"), "Canal na tela",
                                       ("text", "position"), 60), "Canal na tela", ("enabled",))
    if out.get("cam_focus") is not None:
        items(out["cam_focus"], "Foco na reação", 20)
    if out.get("teaser") is not None:
        mapping(out["teaser"], "Abertura")
    return out


COVER_TEXT_MAX = 40  # o mesmo limite do painel e da IA
COVER_TEXT_WORDS = 6  # o que cabe grande na capa (media/thumbnail.MAX_WORDS)


def cover_text(value: Any) -> str:
    """Texto escrito na capa: no maximo 6 palavras e 40 caracteres, cortado entre palavras (nunca "FIL")."""
    from ..media.thumbnail import cut_cover_words

    words = cut_cover_words(text(value, "Texto da capa", 200).split(), COVER_TEXT_WORDS)
    out: list[str] = []
    for w in words:
        if len(" ".join([*out, w])) > COVER_TEXT_MAX:
            break
        out.append(w)
    if not out and words:
        out = [words[0][:COVER_TEXT_MAX]]
    return " ".join(out)


def clean_meta_patch(meta: dict) -> dict:
    """Textos de publicacao editados a mao: cada plataforma e um objeto de textos e listas de hashtags."""
    out = dict(meta)
    for platform, fields in (("youtube", ("title", "description")), ("instagram", ("caption",)),
                             ("tiktok", ("caption",))):
        if out.get(platform) is None:
            continue
        what = f"Textos do {platform}"
        block = _texts(mapping(out[platform], what), what, fields, 6000)
        if block.get("hashtags") is not None:
            block["hashtags"] = text_list(block["hashtags"], f"Hashtags do {platform}", 60, 100)
        if platform == "youtube" and block.get("tags") is not None:
            block["tags"] = text_list(block["tags"], "Tags de busca do YouTube", 30, 100)
        out[platform] = block
    if "cover_text" in out:
        out["cover_text"] = cover_text(out["cover_text"])
    if "title_patterns" in out:
        out["title_patterns"] = text_list(out["title_patterns"], "Padrões de título", 20, 200)
    if "source" in out:
        out["source"] = text(out["source"], "Origem", 200)
    return out
