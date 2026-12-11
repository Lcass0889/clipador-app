"""Tarefa "story.produce": escreve, narra e monta uma historia (Fabrica de Historias, do Clipador Pro Mark 3).

Etapas: plano -> capitulos (escreve, narra e atualiza a memoria de cada um) -> capitulos extras se a narracao
ficar curta -> audio unico -> video completo 16:9 -> cortes 9:16 de suspense -> copia para a pasta de cortes
prontos (Videos\\Clipador\\Historias) com o texto para postar.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

from ..ai import llm
from ..config import get_settings
from ..db import session_scope, utcnow
from ..jobs.queue import FAILURE_HOOKS, JobCancelled, JobContext, PermanentError, handler
from ..media.ffmpeg import Cancelled
from ..media.watermark import from_settings as watermark_from_settings
from ..models import Story
from ..notify import notify
from . import render, voices, writer

log = logging.getLogger("clipador.stories")

JOB_TYPE = "story.produce"
CTA = "História completa no canal"


def story_dir(story_id: int) -> Path:
    return get_settings().stories_dir / str(story_id)


def _update(story_id: int, **values) -> None:
    with session_scope() as db:
        s = db.get(Story, story_id)
        if s is None:
            return
        for k, v in values.items():
            setattr(s, k, v)


def _export(story: dict, folder: Path) -> Path | None:
    """Copia video, cortes, roteiro e textos para Videos\\Clipador\\Historias\\<data> - <titulo>."""
    if not get_settings().auto_export:
        return None
    from ..exports import _safe, _usable_root

    try:
        dest = _usable_root() / "Histórias" / f"{utcnow().strftime('%Y-%m-%d')} - {_safe(story['title'], 60)}"
        dest.mkdir(parents=True, exist_ok=True)
        outs = story["outputs"]
        shutil.copy(outs["full"]["path"], dest / "Vídeo completo (16x9).mp4")
        lines = [story["title"], "", story["description"], "", story["hashtags"], ""]
        for c in outs.get("cuts", []):
            shutil.copy(c["path"], dest / f"Corte {c['n']:02d} (9x16).mp4")
            lines += [f"--- Corte {c['n']:02d} ---", c["title"], c["description"], ""]
        shutil.copy(outs["script"], dest / "Roteiro.txt")
        (dest / "Texto para postar.txt").write_text("\n".join(lines), encoding="utf-8")
        return dest
    except OSError as exc:
        log.warning("não foi possível copiar a história para a pasta de cortes prontos: %s", exc)
        return None


@handler(JOB_TYPE, lane="heavy", max_attempts=1)
def produce(ctx: JobContext) -> None:
    story_id = int(ctx.payload["story_id"])
    with session_scope() as db:
        st = db.get(Story, story_id)
        if st is None:
            raise PermanentError("A história foi apagada antes de começar.")
        p = dict(st.params or {})
        st.status = "running"
        st.error = ""
    try:
        _produce(ctx, story_id, p)
    except (JobCancelled, Cancelled):
        _update(story_id, status="cancelled", error="Cancelada.", finished_at=utcnow())
        raise JobCancelled() from None
    except llm.BudgetExceeded as exc:
        _update(story_id, status="failed", error=str(exc), finished_at=utcnow())
        raise PermanentError(str(exc), needs_action=True) from exc
    except (llm.LLMError, voices.VoiceError) as exc:
        _update(story_id, status="failed", error=str(exc), finished_at=utcnow())
        raise PermanentError(str(exc)) from exc
    except Exception as exc:
        from ..jobs.queue import friendly_error

        _update(story_id, status="failed", error=friendly_error(exc), finished_at=utcnow())
        raise


def _produce(ctx: JobContext, story_id: int, p: dict) -> None:
    info = llm.resolve()
    if info.provider == "none":
        raise PermanentError(
            "A Fábrica de Histórias precisa de uma IA para escrever: ligue o Claude (chave da API) ou o Ollama "
            "em Configurações → Chaves e integrações → Inteligência artificial.", needs_action=True)
    genre = writer.NICHES.get(p.get("genre", ""), p.get("genre") or writer.NICHES["drama"])
    voice_id = p.get("voice") or voices.DEFAULT_VOICE
    speed = float(p.get("speed") or 1.1)
    minutes = max(3.0, min(45.0, float(p.get("minutes") or 15)))
    n_cuts = max(0, min(10, int(p.get("cuts") or 0)))
    online_ok = bool(p.get("allow_online", True))
    style = p.get("caption_style") or "karaoke"
    color = p.get("highlight") or "#FFD60A"

    folder = story_dir(story_id)
    work = folder / "work"
    work.mkdir(parents=True, exist_ok=True)
    wm = watermark_from_settings()
    _update(story_id, ai_model=f"{info.provider}:{info.model}")

    wpm = voices.estimate_wpm(voice_id, speed)
    _total_words, n_chapters, per_chapter = writer.plan_targets(minutes, wpm)
    ctx.progress(0.01, "Preparando a voz", force=True)
    voice = voices.get_voice(voice_id)
    if not voices.installed(voice):
        ctx.progress(0.01, f"Baixando a voz {voice.label} (~{voice.download_mb} MB, só na primeira vez)", force=True)
        try:
            voices.ensure_models(voice, on_progress=lambda f: ctx.progress(0.01 + 0.03 * f))
        except voices.VoiceError as exc:
            if not online_ok:
                raise
            log.warning("modelo da voz não baixou (%s); a narração usará a reserva", exc)

    ctx.progress(0.05, "Escrevendo o plano da história", force=True)
    plan, memory = writer.outline(genre, str(p.get("premise") or ""), n_chapters)
    title = plan["title"]
    _update(story_id, title=title, synopsis=plan["synopsis"], description=plan["description"],
            hashtags=plan["hashtags"])
    script = folder / "roteiro.txt"
    script.write_text(f"TÍTULO: {title}\nGÊNERO: {genre}\nAVISO: história de ficção original no formato de "
                      f"relatos.\nSINOPSE: {plan['synopsis']}\n{'=' * 60}\n", encoding="utf-8")

    words: list[dict] = []
    wavs: list[Path] = []
    offset = 0.0
    written = 0
    engine = ""
    caps = plan["chapters"]

    def do_chapter(number: int, total: int, focus: str, final: bool, label: str) -> None:
        nonlocal offset, written, engine
        ctx.check_cancel()
        frac = 0.07 + 0.6 * min(1.0, (number - 1) / max(1, total))
        ctx.progress(frac, f"Capítulo {number} de {total}: escrevendo", force=True)
        text = writer.chapter(memory, number, total, focus, per_chapter, final=final)
        written += len(text.split())
        with open(script, "a", encoding="utf-8") as f:
            f.write(f"\n--- {label} ---\n{text}\n")
        ctx.progress(frac + 0.3 / max(1, total), f"Capítulo {number} de {total}: narrando")
        wav = work / f"cap_{number:02d}.wav"
        ch_words, ch_dur, engine = voices.synthesize(text, voice_id, wav, speed=speed,
                                                     allow_online_fallback=online_ok)
        words.extend({"word": w["word"], "start": round(w["start"] + offset, 3), "end": round(w["end"] + offset, 3)}
                     for w in ch_words)
        wavs.append(wav)
        offset += ch_dur
        if not final:
            writer.remember(memory, number, text)

    number = 0
    for focus in caps[:-1]:
        number += 1
        do_chapter(number, n_chapters, focus, False, f"CAPÍTULO {number}")

    # se a narracao vai ficar bem abaixo da meta, capitulos extras antes do final (como no Mark 3)
    target = minutes * 60.0
    expected_final = per_chapter / max(90.0, wpm) * 60.0
    extra = 0
    while offset + expected_final < target * 0.85 and extra < writer.MAX_EXTRA_CHAPTERS \
            and number + 1 < writer.MAX_TOTAL_CHAPTERS:
        extra += 1
        number += 1
        focus = writer.extension_focus(memory, number)
        do_chapter(number, number + 1, focus, False, f"CAPÍTULO {number} (EXTRA)")
    number += 1
    do_chapter(number, number, caps[-1], True, f"CAPÍTULO FINAL ({number})")

    ctx.progress(0.70, "Juntando a narração", force=True)
    master = work / "narracao.wav"
    total = render.concat_wavs(wavs, master, is_cancelled=ctx.is_cancelled)
    _update(story_id, duration=round(total, 2), words=written, engine=engine)

    ctx.progress(0.72, "Montando o vídeo completo (16:9)", force=True)
    bg_h = render.build_background_loop(work, False, choice=str(p.get("background") or ""),
                                        is_cancelled=ctx.is_cancelled)
    (work / "full.ass").write_text(render.build_ass(words, 0.0, total, vertical=False, style=style, highlight=color,
                                                    headline=title, headline_seconds=8.0, watermark=wm),
                                   encoding="utf-8")
    full = folder / "historia_16x9.mp4"
    render.render_video(work, bg_h, master, "full.ass", full, duration=total,
                        on_progress=lambda f: ctx.progress(0.72 + 0.16 * f, "Renderizando o vídeo completo (16:9)"),
                        is_cancelled=ctx.is_cancelled)

    cuts_out: list[dict] = []
    if n_cuts > 0 and total > 45.0:
        ctx.progress(0.88, "Escolhendo os cortes de suspense (9:16)", force=True)
        picks = writer.pick_cliffhangers(words, total, n_cuts, title)
        if picks:
            bg_v = render.build_background_loop(work, True, choice=str(p.get("background") or ""),
                                                is_cancelled=ctx.is_cancelled)
            bg_len = max(1.0, float(render.probe(bg_v).duration))
            for i, c in enumerate(picks, 1):
                ctx.check_cancel()
                ctx.progress(0.9 + 0.08 * (i - 1) / len(picks), f"Renderizando o corte {i} de {len(picks)}",
                             force=True)
                dur = c["end"] - c["start"]
                ass = f"cut_{i:02d}.ass"
                (work / ass).write_text(render.build_ass(words, c["start"], c["end"], vertical=True, style=style,
                                                         highlight=color, headline=c["hook"], footer=CTA,
                                                         watermark=wm), encoding="utf-8")
                out = folder / f"corte_{i:02d}_9x16.mp4"
                render.render_video(work, bg_v, master, ass, out, duration=dur, audio_start=c["start"],
                                    bg_start=(c["start"] * 0.37) % bg_len, is_cancelled=ctx.is_cancelled)
                cuts_out.append({
                    "n": i, "path": str(out), "start": c["start"], "end": c["end"], "duration": round(dur, 2),
                    "hook": c["hook"], "category": c["category"],
                    "title": f"{c['hook']} | {title} (parte {i})"[:100],
                    "description": f"{c['reason']} Assista à história completa no canal! {plan['hashtags']}".strip(),
                })

    outputs = {"full": {"path": str(full), "duration": round(total, 2)}, "cuts": cuts_out, "script": str(script)}
    story = {"title": title, "description": plan["description"], "hashtags": plan["hashtags"], "outputs": outputs}
    (folder / "historia.json").write_text(json.dumps({**story, "words": words}, ensure_ascii=False), encoding="utf-8")
    exported = _export(story, folder)
    if exported:
        outputs["export_dir"] = str(exported)
    shutil.rmtree(work, ignore_errors=True)
    _update(story_id, status="done", outputs=outputs, finished_at=utcnow())
    ctx.progress(1.0, "História pronta", force=True)
    mins, secs = divmod(int(round(total)), 60)
    with session_scope() as db:
        notify(db, "info", "História pronta",
               f"“{title}”: {mins}:{secs:02d} de narração e {len(cuts_out)} corte(s) 9:16.", link="/historias",
               dedupe_key=f"story-done-{story_id}")


def _on_failure(ctx: JobContext, status: str, message: str, needs_action: bool) -> None:
    """Reflete na historia o fim de uma tarefa cancelada ou que falhou fora do handler (ex.: cancelada na fila)."""
    if ctx.type != JOB_TYPE:
        return
    story_id = int(ctx.payload.get("story_id") or 0)
    with session_scope() as db:
        s = db.get(Story, story_id)
        if s is None or s.status in ("done", "failed", "cancelled"):
            return
        s.status = "cancelled" if status == "cancelled" else "failed"
        s.error = s.error or message or ("Cancelada." if status == "cancelled" else "Falhou.")
        s.finished_at = utcnow()
    if status == "failed":
        with session_scope() as db:
            notify(db, "warning", "A história não foi concluída", message[:300], link="/historias",
                   dedupe_key=f"story-failed-{story_id}")


FAILURE_HOOKS.append(_on_failure)
