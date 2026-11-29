"""Monta o plano de edicao de um corte a partir do perfil escolhido, dos sinais e da transcricao.

O plano e um JSON editavel (inicio/fim, enquadramento, legendas, efeitos, audio). O renderizador
apenas executa o plano; toda decisao editorial fica aqui e pode ser revista no editor.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np

from .ai.transcribe import Transcript
from .media.analysis import Signals, black_clip, excitement_curve, silence_spans, silent_clip
from .media.captions import DEFAULT_CAPTIONS, HOOK_SUB_MAX, size_for_cap_height
from .media.ffmpeg import MediaInfo
from .media.reframe import (
    OUT_H,
    Framing,
    analyze_framing,
    cam_face_share,
    cam_scene_changed,
    detect_face_path,
    split_cam_h,
)
from .media.render import PLAN_VERSION, caption_position_for, hook_position_for
from .media.timeline import build_keep_segments


def plan_hash(start: float, end: float, plan: dict, brand: dict) -> str:
    blob = json.dumps({"s": round(start, 3), "e": round(end, 3), "p": plan, "b": brand}, sort_keys=True,
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def removable_pauses(sig: Signals, tr: Transcript, start: float, end: float) -> list[tuple[float, float]]:
    """Pausas que podem ser encurtadas: sem fala, com audio baixo e sem acao na imagem."""
    words = tr.words(start, end)
    gaps: list[tuple[float, float]] = []
    cursor = start
    for w in words:
        if w["t0"] - cursor > 0.3:
            gaps.append((cursor, w["t0"]))
        cursor = max(cursor, w["t1"])
    if end - cursor > 0.3:
        gaps.append((cursor, end))
    quiet = silence_spans(sig, start, end, min_len=0.4)
    calm_level = float(np.percentile(sig.motion, 55)) if len(sig.motion) else 0.0
    out: list[tuple[float, float]] = []
    for ga, gb in gaps:
        for qa, qb in quiet:
            a, b = max(ga, qa), min(gb, qb)
            if b - a < 0.4:
                continue
            i0, i1 = int(a * sig.rate), max(int(a * sig.rate) + 1, int(b * sig.rate))
            if float(sig.motion[i0:i1].mean()) > calm_level * 1.6 + 0.8:
                continue  # ha acao visual: nao e tempo morto
            out.append((round(a - start, 3), round(b - start, 3)))
    return out


def build_plan(
    *,
    src: Path,
    info: MediaInfo,
    start: float,
    end: float,
    kind: str,
    profile_key: str,
    profile: dict,
    sig: Signals,
    tr: Transcript,
    peaks: list[float],
    hook_text: str = "",
    facecam: dict | None = None,
    layout_pref: str = "auto",
    intensity: float = 0.6,
    brand: dict | None = None,
    fps: int = 30,
    bleep: str = "off",
    edit_style: str = "cortes",
    cam_height: float = 0.40,
) -> dict:
    brand = brand or {}
    duration = end - start
    intensity = max(0.0, min(1.0, intensity))
    style = edit_style if edit_style in EDIT_STYLES else "cortes"
    cortes = style == "cortes"
    cam_h = cam_band_px(cam_height)
    if layout_pref in ("", "auto") and profile.get("layout") and facecam and "x" in facecam:
        layout_pref = str(profile["layout"])  # perfil de jogo (GTA VI) com a camera do streamer marcada
    framing = analyze_framing(src, info, start, end, facecam=facecam, preferred=layout_pref,
                              profile_key=profile_key, split_cam_h=cam_h)
    # perfil de jogo com camera + jogo (GTA VI, pelo perfil ou pelo modelo do projeto): o retangulo fixo so serve
    # enquanto o streamer esta nele; troca de cena no corte vira quadro inteiro
    if profile.get("layout") == "facecam_split" and framing.layout == "facecam_split" and facecam and "x" in facecam:
        framing = check_cam_scene(src, info, start, end, facecam, framing, profile_key, cam_h)
    keyframes = crop_keyframes(src, framing, framing.layout, start, end)
    split_text = dict(profile.get("split_text") or {})

    cap = {**DEFAULT_CAPTIONS, **copy.deepcopy(profile.get("captions") or {})}
    if cortes:
        cap.update(CORTES_CAPTIONS)
        # perfil de jogo com legenda propria nos cortes (GTA VI: maiusculas, 2 a 3 palavras, destaque amarelo)
        cap.update(copy.deepcopy(profile.get("cortes_captions") or {}))
    for key in ("font", "primary", "highlight", "outline", "style", "uppercase", "size", "max_words"):
        if (brand.get("captions") or {}).get(key) not in (None, ""):
            cap[key] = brand["captions"][key]
    cap["position"] = caption_position_for(framing.layout, info, float(cap.get("position", 0.68)), cam_h)
    if split_text.get("caption_cap_px"):
        # perfil de jogo com legenda grande (GTA VI): tamanho pela altura das maiusculas, contorno e sombra fortes
        cap["cap_px"] = float(split_text["caption_cap_px"])
        cap["game_y"] = float(split_text.get("caption_game_y", 0.5))
        cap["shadow"] = 5
        cap["size"] = size_for_cap_height(str(cap.get("font") or "Anton"), cap["cap_px"])
        place_big_caption(cap, framing.layout, cam_h)
    elif framing.layout == "facecam_split":
        # na emenda a legenda divide espaco com o gancho: maiusculas de no maximo ~60 px, em qualquer fonte
        cap["size"] = min(int(cap["size"]), size_for_cap_height(str(cap.get("font") or "Anton"), 60))

    words = [{"t0": round(max(0.0, w["t0"] - start), 3), "t1": round(min(duration, w["t1"] - start), 3),
              "text": w["text"]} for w in tr.words(start, end) if w["t1"] > start and w["t0"] < end]

    rel_peaks = sorted(p - start for p in peaks if start <= p <= end)
    silence_cfg = profile.get("silence") or {}
    max_pause = float(silence_cfg.get("max_pause", 0.7)) * (1.35 - 0.7 * intensity)
    keep: list[list[float]] = []
    silence_enabled = bool(silence_cfg.get("enabled", True)) and intensity > 0.05
    if silence_enabled:
        pre = 3.5 if profile_key == "horror" else (1.6 if profile_key == "funny" else 0.8)
        protect = [(p - pre, p + 1.2) for p in rel_peaks]
        segs = build_keep_segments(duration, removable_pauses(sig, tr, start, end), max_pause=max_pause,
                                   protect=protect)
        keep = [[a, b] for a, b in segs]
        if len(keep) <= 1 and keep and keep[0][0] < 0.05 and keep[0][1] > duration - 0.05:
            keep = []

    zoom_cfg = profile.get("zoom") or {}
    # cortes de live observados quase nunca dao zoom no jogo (7 de 10 sem nenhum movimento editado)
    n_zoom = 0 if cortes else int(round(float(zoom_cfg.get("max", 2)) * min(1.0, intensity * 1.4)))
    zooms = []
    for p in rel_peaks[:n_zoom]:
        scale = 1 + (float(zoom_cfg.get("scale", 1.18)) - 1) * (0.55 + 0.75 * intensity)
        if zoom_cfg.get("style") == "smooth":
            t0 = max(0.0, p - 3.0)
            zooms.append({"t": round(t0, 2), "duration": round(max(0.8, p - t0), 2), "scale": round(scale, 3),
                          "ease": "smooth"})
        else:
            zooms.append({"t": round(max(0.0, p - 0.15), 2), "duration": 1.3, "scale": round(scale, 3),
                          "ease": "punch"})

    sfx_cfg = profile.get("sfx") or {}
    sfx = []
    n_sfx = 0 if cortes else int(round(float(sfx_cfg.get("max", 2)) * min(1.0, intensity * 1.3)))
    gain = float(sfx_cfg.get("gain_db", -10))
    if n_sfx > 0 and sfx_cfg.get("hook") and hook_text:
        sfx.append({"t": 0.0, "name": sfx_cfg["hook"], "gain_db": gain})
    if sfx_cfg.get("peak"):
        for p in rel_peaks[:max(0, n_sfx - len(sfx))]:
            sfx.append({"t": round(max(0.0, p - 0.05), 2), "name": sfx_cfg["peak"], "gain_db": gain})

    hook_cfg = profile.get("hook") or {}
    hook = None
    if hook_text and hook_cfg.get("enabled", True):
        sub_line = bool(hook_cfg.get("sub_line"))
        hook = {"text": hook_text[:HOOK_SUB_MAX if sub_line else 60], "start": 0.0,
                "end": 4.0 if cortes else float(hook_cfg.get("duration", 2.6)),
                "position": hook_position_for(framing.layout, info, cam_h) if cortes else 0.15,
                "uppercase": True, "background": brand.get("hook_background", "#111111"),
                "color": str(hook_cfg.get("color") or "#FFFFFF"),
                "persistent": bool(hook_cfg.get("persistent", False)),
                "style": "outline" if cortes else "box"}
        if sub_line:
            hook["sub_line"] = True  # "FRASE" + "(complemento)" em duas linhas (perfil GTA VI)
        if hook_cfg.get("font") and not cortes:
            hook["font"] = hook_cfg["font"]
        if cortes and split_text.get("hook_cap_px"):
            hook["cap_px"] = float(split_text["hook_cap_px"])  # gancho grande (GTA VI), complemento menor
            if split_text.get("hook_sub_cap_px"):
                hook["sub_cap_px"] = float(split_text["hook_sub_cap_px"])
            place_big_hook(hook, framing.layout, info, cam_h)

    transitions = dict(profile.get("transitions") or {"intro": "none", "outro": "none"})
    if intensity < 0.3 or cortes:
        transitions["intro"] = "none"  # corte de live comeca direto no momento, sem efeito de entrada
    if cortes:
        transitions["outro"] = "none"  # e termina na reacao, sem escurecer

    teaser = pick_teaser(sig, start, end, rel_peaks, profile_key, profile, intensity)
    if teaser and transitions.get("intro") == "zoom_in":
        transitions["intro"] = "none"  # a abertura ja e o impacto do comeco

    return {
        "version": PLAN_VERSION,
        "profile": profile_key,
        "kind": kind,
        "intensity": round(intensity, 2),
        "layout": framing.layout,
        "layout_reason": framing.reason + no_camera_note(facecam, framing.layout, info),
        "framing_stats": {"coverage": framing.to_dict()["coverage"], "hud_outside": framing.to_dict()["hud_outside"]},
        "crop": {"keyframes": keyframes},
        "full_frame": framing.full_frame_plan(),
        "facecam": facecam if framing.layout == "facecam_split" and facecam and "x" in facecam else None,
        "captions": cap,
        "words": words,
        "hook": hook,
        "texts": [],
        "zooms": zooms,
        "sfx": sfx,
        "transitions": transitions,
        "silence": {"enabled": silence_enabled and bool(keep), "max_pause": round(max_pause, 2), "keep": keep},
        "audio": {"normalize": True, "denoise": False, "gain_db": 0.0, "music_id": None, "music_gain_db": -20.0,
                  "tame_peaks": True, "bleep": bleep_config(bleep),
                  # gravacao sem som no trecho: o render confere o volume e recusa (corte mudo nao e corte)
                  "silent": bool(info.has_audio) and silent_clip(sig, start, end)},
        "brand": {"logo": True, "cta": bool(brand.get("cta_text"))},
        # imagem preta no trecho inteiro (janela minimizada na gravacao): o render confere e recusa
        "black": black_clip(sig, start, end),
        "nametag": nametag_config(brand),
        "teaser": teaser,
        "cam_focus": [],
        "split": {"cam_h": cam_h},
        "edit_style": style,
        "fps": fps,
        "cover_t": pick_cover_t(src, start, end, round(rel_peaks[0], 2) if rel_peaks else round(min(1.5, duration / 2), 2),
                                layout=framing.layout,
                                facecam=facecam if framing.layout == "facecam_split" and facecam and "x" in facecam else None,
                                size=info.display_size, cam_h=cam_h, keep=keep or None, keyframes=keyframes),
    }


SHORTS_BOTTOM_PX = 280  # faixa de baixo do YouTube Shorts (titulo, canal, botoes): texto nunca fica nela


def check_cam_scene(src: Path, info: MediaInfo, start: float, end: float, facecam: dict, framing: Framing,
                    profile_key: str, cam_h: int) -> Framing:
    """Camera + jogo vindo do perfil do jogo: confere com a deteccao de rosto se o streamer esta mesmo no retangulo
    marcado. Se na maior parte do corte o rosto esta em outro lugar (tela de intervalo, mapa em tela cheia, camera
    grande), o corte vai para o quadro inteiro com fundo desfocado em vez de ampliar um pedaco da cena em cima."""
    try:
        stats = cam_face_share(src, start, end, facecam)
    except Exception:  # noqa: BLE001  (a conferencia nunca derruba o planejamento)
        return framing
    if not cam_scene_changed(stats):
        return framing
    fit = analyze_framing(src, info, start, end, facecam=None, preferred="fit", profile_key=profile_key,
                          split_cam_h=cam_h)
    fit.reason = (f"Troca de cena: o rosto do streamer aparece dentro da câmera marcada em só "
                  f"{stats['share']:.0%} do corte (tela de intervalo, mapa ou câmera em outro lugar); o corte mostra "
                  "o quadro inteiro com fundo desfocado para não sair torto.")
    return fit


def place_big_caption(cap: dict, layout: str, cam_h: int) -> None:
    """Legenda grande (perfil de jogo): no layout camera + jogo fica no terco central da area do jogo, abaixo da
    camera, longe do minimapa (canto de baixo) e da faixa de baixo do Shorts."""
    if layout != "facecam_split":
        return
    game_y = max(0.2, min(0.8, float(cap.get("game_y", 0.5))))
    y = cam_h + (OUT_H - cam_h) * game_y
    y = min(y, OUT_H - SHORTS_BOTTOM_PX - float(cap.get("cap_px") or 85))
    cap["position"] = round(y / OUT_H, 3)


def place_big_hook(hook: dict, layout: str, info: MediaInfo, cam_h: int) -> None:
    """Gancho grande: no layout camera + jogo o bloco comeca na emenda e desce pelo topo da area do jogo (nunca
    sobe no rosto); nos outros layouts fica onde o layout manda, centrado."""
    if layout == "facecam_split":
        # o topo da linha do libass fica ~0,2 da fonte acima das maiusculas: as letras comecam logo abaixo da emenda
        hook["position"], hook["align"] = round((cam_h - 24) / OUT_H, 3), "top"
    else:
        hook["position"] = hook_position_for(layout, info, cam_h)
        hook.pop("align", None)


def pick_cover_t(src: Path, start: float, end: float, hint: float, **kw) -> float:
    """Capa num quadro bom (rosto inteiro, nitido, fora de fusao/troca de camera); sem leitura possivel, o pico."""
    try:
        from .live import best_cover_time

        return best_cover_time(src, start, end, hint=hint, **kw)
    except Exception:  # noqa: BLE001  (a capa nunca derruba o planejamento)
        return hint


NO_CAMERA_NOTE = (" Câmera do streamer não encontrada na live: se ela tem câmera, marque a posição dela no projeto "
                  "(Projetos › Streamer e live › Câmera do streamer) para usar o layout câmera + jogo; sem isso "
                  "o recorte pode cortar a câmera.")


def no_camera_note(facecam: dict | None, layout: str, info: MediaInfo) -> str:
    """Aviso no motivo do layout quando a camera nao foi achada (a deteccao so reconhece rosto de verdade): o
    recorte automatico nao sabe onde fica o retangulo da webcam e pode corta-lo ao meio."""
    w, h = info.display_size
    if facecam or layout in ("facecam_split", "interview") or not h or w / h <= 1.0:
        return ""
    return NO_CAMERA_NOTE


EDIT_STYLES = {
    "cortes": "Cortes de live (direto, sem efeitos)",
    "dinamico": "Dinâmico (zooms, efeitos sonoros e transições)",
}
# legenda dos cortes observados: frase curta inteira, sem destaque da palavra falada, texto branco com contorno
CORTES_CAPTIONS = {"style": "frase", "font": "Poppins ExtraBold", "size": 118, "primary": "#FFFFFF",
                   "highlight": "#FFE45E", "outline": "#000000", "uppercase": False, "max_words": 5}


def cam_band_px(fraction: float) -> int:
    """Altura (px, par) da faixa da camera a partir da fracao da tela (0,28 a 0,50)."""
    try:
        f = float(fraction)
    except (TypeError, ValueError):
        f = 0.40
    return int(round(max(0.28, min(0.50, f)) * 1920 / 2)) * 2


STREAMER_TAG = {"twitch": "twitch.tv/{h}", "kick": "kick.com/{h}", "youtube": "youtube.com/@{h}",
                "tiktok": "@{h}", "instagram": "@{h}"}
BLEEP_MODES = {"off": {"mode": "off", "until": 0.0},
               # o YouTube pesa mais o palavrao forte nos primeiros segundos do video
               "start": {"mode": "beep", "until": 7.0},
               "all": {"mode": "beep", "until": 0.0},
               "mute_all": {"mode": "mute", "until": 0.0}}


def nametag_config(brand: dict) -> dict:
    """Canal do streamer na tela (ex.: twitch.tv/gaules), ligado quando o projeto tem o usuario do streamer."""
    streamer = brand.get("streamer") or {}
    tag = brand.get("nametag") or {}
    handle = str(streamer.get("handle") or "").lstrip("@")
    text = STREAMER_TAG.get(str(streamer.get("platform") or ""), "@{h}").format(h=handle) if handle else ""
    # desligado por padrao: nos cortes observados o @ na tela e raro (4 de 30); e pedido de campanhas de cortes
    return {"enabled": bool(text) and bool(tag.get("enabled", False)), "text": text,
            "position": tag.get("position") or "auto"}


def bleep_config(choice: str) -> dict:
    return dict(BLEEP_MODES.get(choice, BLEEP_MODES["off"]))


# Nenhum dos cortes observados usa abertura com repeticao do pico (todos ja comecam no meio da acao): fica
# desligada por padrao e o perfil (ou o editor) liga quando quiser.
TEASER_PROFILES: tuple[str, ...] = ()


def pick_teaser(sig: Signals, start: float, end: float, rel_peaks: list[float], profile_key: str, profile: dict,
                intensity: float) -> dict | None:
    """Abertura com o melhor momento ("cold open"): o corte comeca mostrando 2 a 3 s do pico e depois volta para
    o inicio. Vale quando ha preparacao longa antes do pico (mais de 5 s), em cortes de risada e de historia.
    Mostra a reacao, nao o desfecho inteiro; em susto e jogada competitiva entregaria o final, entao fica desligada.
    """
    cfg = profile.get("teaser") or {}
    enabled = cfg.get("enabled", profile_key in TEASER_PROFILES)
    duration = end - start
    if not enabled or intensity < 0.35 or duration < 20 or not rel_peaks:
        return None
    rate = sig.rate
    a, b = int(start * rate), int(end * rate)
    curve = excitement_curve(sig)[a:b] if b > a else np.zeros(0)
    best = max(rel_peaks, key=lambda p: float(curve[min(len(curve) - 1, int(p * rate))]) if len(curve) else 0.0)
    if best < 5.0 or best > duration - 1.5:
        return None
    length = float(cfg.get("length", 2.6))
    t0 = round(max(1.0, best - 0.5), 2)
    t1 = round(min(duration - 0.2, t0 + length), 2)
    if t1 - t0 < 1.2:
        return None
    return {"enabled": True, "start": t0, "end": t1, "sfx": "whoosh"}


def crop_keyframes(src: Path, framing: Framing, layout: str, start: float, end: float) -> list[list[float]]:
    """Caminho do recorte: na entrevista segue o rosto de quem fala; nos demais layouts, o movimento."""
    if layout == "interview":
        # a analise do enquadramento ja seguiu o rosto tomada a tomada (salta na troca de camera)
        path = framing.face_keyframes if framing.layout == "interview" and framing.face_keyframes else None
        return [[round(t, 2), round(x, 4)] for t, x in (path or detect_face_path(src, start, end))]
    return framing.to_dict()["keyframes"]


def relayout_texts(plan: dict, info: MediaInfo, old_layout: str | None) -> None:
    """O layout automatico mudou (ex.: camera + jogo virou recorte no rosto): legenda e gancho voltam para o lugar
    do layout novo, e a webcam so fica no plano se ele ainda for camera + jogo."""
    layout = str(plan.get("layout") or "fill")
    cam_h = split_cam_h(plan)
    cap = dict(plan.get("captions") or {})
    cap["position"] = caption_position_for(layout, info, 0.68, cam_h)
    if cap.get("cap_px"):
        place_big_caption(cap, layout, cam_h)  # legenda grande do perfil do jogo: mesmo tamanho em qualquer layout
    elif old_layout == "facecam_split" and layout != "facecam_split":
        # na emenda a legenda tinha encolhido para dividir espaco com o gancho
        cortes = plan.get("edit_style", "cortes") == "cortes"
        cap["size"] = CORTES_CAPTIONS["size"] if cortes else DEFAULT_CAPTIONS["size"]
    elif layout == "facecam_split":
        cap["size"] = min(int(cap.get("size") or 118), size_for_cap_height(str(cap.get("font") or "Anton"), 60))
    plan["captions"] = cap
    hook = plan.get("hook")
    if isinstance(hook, dict) and hook.get("style", "outline") == "outline":
        hook = {**hook, "position": hook_position_for(layout, info, cam_h)}
        if hook.get("cap_px"):
            place_big_hook(hook, layout, info, cam_h)
        plan["hook"] = hook
    if layout != "facecam_split":
        plan["facecam"] = None


def rebuild_for_range(plan: dict, *, src: Path, info: MediaInfo, old_start: float, new_start: float,
                      new_end: float, sig: Signals | None, tr: Transcript | None, profile: dict,
                      facecam: dict | None, keep_words: bool = False) -> dict:
    """Quando o usuario muda inicio/fim: recalcula o que depende do tempo, mantendo o estilo escolhido."""
    out = copy.deepcopy(plan)
    duration = new_end - new_start
    shift = old_start - new_start
    if tr is not None and not keep_words:
        out["words"] = [{"t0": round(max(0.0, w["t0"] - new_start), 3),
                         "t1": round(min(duration, w["t1"] - new_start), 3), "text": w["text"]}
                        for w in tr.words(new_start, new_end)]
    else:
        out["words"] = [{"t0": round(w["t0"] + shift, 3), "t1": round(w["t1"] + shift, 3), "text": w["text"]}
                        for w in out.get("words", []) if 0 <= w["t0"] + shift < duration]
    for key in ("zooms", "sfx"):
        out[key] = [{**item, "t": round(item["t"] + shift, 2)} for item in out.get(key, [])
                    if 0 <= item["t"] + shift < duration]
    teaser = out.get("teaser")
    if isinstance(teaser, dict) and "start" in teaser and "end" in teaser:
        a, b = float(teaser["start"]) + shift, float(teaser["end"]) + shift
        # o momento da abertura saiu do corte (ou ficou colado no comeco): sem abertura
        out["teaser"] = {**teaser, "start": round(a, 2), "end": round(b, 2)} if a >= 1.0 and b <= duration - 0.2 else None
    preferred = out.get("layout", "auto") if out.get("layout_manual") else "auto"
    framing = analyze_framing(src, info, new_start, new_end, facecam=facecam, preferred=preferred,
                              profile_key=out.get("profile", ""), split_cam_h=split_cam_h(out))
    if not out.get("layout_manual"):
        old_layout = out.get("layout")
        out["layout"], out["layout_reason"] = framing.layout, framing.reason
        if old_layout != framing.layout:
            relayout_texts(out, info, old_layout)
    # trechos em quadro inteiro (planos abertos, cenas sem a camera) mudam com o trecho
    out["full_frame"] = framing.full_frame_plan() if out.get("layout") == framing.layout else None
    if not out.get("crop_manual"):
        out["crop"] = {"keyframes": crop_keyframes(src, framing, out.get("layout") or framing.layout,
                                                   new_start, new_end)}
    if sig is not None:
        out["black"] = black_clip(sig, new_start, new_end)
    if sig is not None and isinstance(out.get("audio"), dict):
        out["audio"] = {**out["audio"], "silent": bool(info.has_audio) and silent_clip(sig, new_start, new_end)}
    silence = out.get("silence") or {}
    if silence.get("enabled") and sig is not None and tr is not None:
        segs = build_keep_segments(duration, removable_pauses(sig, tr, new_start, new_end),
                                   max_pause=float(silence.get("max_pause", 0.7)))
        silence["keep"] = [[a, b] for a, b in segs]
    else:
        silence["keep"] = []
    out["silence"] = silence
    moved = float(out.get("cover_t", 1.0)) + shift
    hint = max(0.0, min(duration - 0.2, moved))
    lay = out.get("layout") or framing.layout
    if 0.0 <= moved <= duration - 0.2:
        out["cover_t"] = hint  # a capa (escolhida a mao ou nao) continua dentro do trecho: fica
        return out
    out["cover_t"] = pick_cover_t(src, new_start, new_end, round(hint, 2), layout=lay,
                                  facecam=out.get("facecam") if lay == "facecam_split" else None,
                                  size=info.display_size, cam_h=split_cam_h(out),
                                  keep=(out.get("silence") or {}).get("keep") or None,
                                  keyframes=(out.get("crop") or {}).get("keyframes"))
    return out
