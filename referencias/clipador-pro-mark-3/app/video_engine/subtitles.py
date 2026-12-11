from pathlib import Path
from typing import Dict, List


def hex_to_ass_bgr(hex_color: str) -> str:
    h = (hex_color or "").lstrip("#")
    if len(h) != 6:
        return "&H0000FFFF&"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b.upper()}{g.upper()}{r.upper()}&"


def format_ass_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        s += 1
        cs = 0
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def generate_custom_ass(
    words: List[Dict],
    clip_start: float,
    clip_end: float,
    headline_text: str,
    ass_path: Path,
    sub_style: str = "Karaokê Destaque (3 palavras)",
    primary_hex: str = "#FFFFFF",
    highlight_hex: str = "#FFFF00",
    font_size: int = 74,
    margin_v: int = 420,
    watermark_text: str = "",
    watermark_mode: str = "Desativada",
    watermark_pos: str = "Centro (Sobre o Vídeo)",
    play_res_x: int = 1080,
    play_res_y: int = 1920,
    footer_cta: str = "",
) -> None:
    clip_words = [
        {
            "word": str(w["word"]).upper(),
            "start": max(0.0, float(w["start"]) - clip_start),
            "end": min(clip_end - clip_start, float(w["end"]) - clip_start),
        }
        for w in words
        if float(w["end"]) > clip_start and float(w["start"]) < clip_end and str(w["word"]).strip()
    ]

    prim_ass = hex_to_ass_bgr(primary_hex)
    high_ass = hex_to_ass_bgr(highlight_hex)
    scale_factor = play_res_y / 1920.0
    adj_font = max(32, int(font_size * scale_factor))
    adj_margin_v = max(60, int(margin_v * scale_factor))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Headline,Arial Black,{max(30, int(56*scale_factor))},&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,-1,0,0,0,100,100,0,0,3,14,0,8,60,60,{max(40, int(240*scale_factor))},1
Style: Karaoke,Arial Black,{adj_font},{prim_ass},{high_ass},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,60,60,{adj_margin_v},1
Style: Watermark,Arial Black,{max(24, int(34*scale_factor))},&H88FFFFFF,&H88FFFFFF,&H66000000,&H00000000,-1,0,0,0,100,100,1,0,1,2,0,5,30,30,30,1
Style: FooterCTA,Arial Black,{max(26, int(44*scale_factor))},&H0000FFFF,&H0000FFFF,&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,3,10,0,2,40,40,{max(60, int(140*scale_factor))},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events: List[str] = []
    total_dur = max(1.0, clip_end - clip_start)

    clean_head = (headline_text or "").replace("{", "").replace("}", "").strip().upper()
    if clean_head:
        events.append(f"Dialogue: 2,{format_ass_time(0.0)},{format_ass_time(total_dur)},Headline,,0,0,0,,{clean_head}")

    if footer_cta:
        clean_cta = footer_cta.replace("{", "").replace("}", "").strip().upper()
        events.append(f"Dialogue: 2,{format_ass_time(0.0)},{format_ass_time(total_dur)},FooterCTA,,0,0,0,,{clean_cta}")

    wm = (watermark_text or "").replace("{", "").replace("}", "").strip()
    if wm and watermark_mode != "Desativada":
        cx, cy = play_res_x // 2, play_res_y // 2
        if watermark_mode == "Animada (Flutuante Anti-Roubo)":
            coords = [
                (int(play_res_x * 0.25), int(play_res_y * 0.40)),
                (int(play_res_x * 0.75), int(play_res_y * 0.60)),
                (int(play_res_x * 0.25), int(play_res_y * 0.60)),
                (int(play_res_x * 0.75), int(play_res_y * 0.40)),
                (cx, cy),
            ]
            step_t = 8.0
            t_cur = 0.0
            idx_c = 0
            while t_cur < total_dur:
                t_nxt = min(total_dur, t_cur + step_t)
                x1, y1 = coords[idx_c % len(coords)]
                x2, y2 = coords[(idx_c + 1) % len(coords)]
                events.append(
                    f"Dialogue: 3,{format_ass_time(t_cur)},{format_ass_time(t_nxt)},Watermark,,0,0,0,,"
                    f"{{\\move({x1},{y1},{x2},{y2})\\alpha&H65&}}{wm}"
                )
                t_cur = t_nxt
                idx_c += 1
        else:
            pos_map = {
                "Centro (Sobre o Vídeo)": (cx, cy),
                "Centro-Baixo": (cx, int(play_res_y * 0.68)),
                "Topo-Direito": (int(play_res_x * 0.80), int(play_res_y * 0.22)),
                "Base-Esquerda": (int(play_res_x * 0.22), int(play_res_y * 0.70)),
            }
            px, py = pos_map.get(watermark_pos, (cx, cy))
            events.append(
                f"Dialogue: 3,{format_ass_time(0.0)},{format_ass_time(total_dur)},Watermark,,0,0,0,,"
                f"{{\\pos({px},{py})\\alpha&H60&}}{wm}"
            )

    words_per_line = 1 if "1 Palavra" in sub_style else (5 if "Frase Completa" in sub_style else 3)
    groups: List[List[Dict]] = []
    curr_group: List[Dict] = []
    for w in clip_words:
        if not curr_group:
            curr_group.append(w)
        else:
            gap = w["start"] - curr_group[-1]["end"]
            if gap > 0.42 or len(curr_group) >= words_per_line:
                groups.append(curr_group)
                curr_group = [w]
            else:
                curr_group.append(w)
    if curr_group:
        groups.append(curr_group)

    for grp in groups:
        for idx, active_w in enumerate(grp):
            seg_s = active_w["start"] if idx == 0 else max(active_w["start"], grp[idx - 1]["end"])
            seg_e = active_w["end"]
            if seg_e <= seg_s:
                seg_e = seg_s + 0.08
            parts = []
            for j, item in enumerate(grp):
                txt = item["word"].replace("{", "").replace("}", "")
                if j == idx and "Sem Destaque" not in sub_style:
                    parts.append(f"{{\\c{high_ass}\\fscx112\\fscy112}}{txt}{{\\c{prim_ass}\\fscx100\\fscy100}}")
                else:
                    parts.append(txt)
            events.append(f"Dialogue: 1,{format_ass_time(seg_s)},{format_ass_time(seg_e)},Karaoke,,0,0,0,,{' '.join(parts)}")

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(header + "\n".join(events), encoding="utf-8")
