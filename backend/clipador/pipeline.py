"""Etapas do processamento, cada uma como tarefa independente e reexecutavel da fila:

video.import_url -> video.ingest -> video.transcribe -> video.analyze -> video.select -> clip.render (um por corte)

Cada etapa grava seu resultado em disco/banco antes de enfileirar a proxima, entao uma reinicializacao
retoma do ponto em que parou.
"""

from __future__ import annotations

import copy
import logging
import shutil
from pathlib import Path

import httpx
from sqlalchemy import select

from . import storage
from .ai import games, llm
from .ai.metadata import generate_metadata
from .ai.selection import SelectionPrefs, select_clips
from .ai.transcribe import Transcript, transcribe, unload_model
from .chat import ChatSignal, chat_signal, chat_summary, chat_topic, load_chat, load_chat_history
from .config import get_settings
from .db import session_scope, utcnow
from .editing import build_plan, plan_hash
from .jobs.queue import FAILURE_HOOKS, JobContext, PermanentError, enqueue, handler
from .media.analysis import Signals, analyze_signals, detect_facecam, excitement_curve, find_peaks
from .media.ffmpeg import Cancelled, extract_frame, probe
from .media.render import render_clip
from .models import Clip, MusicTrack, Project, Video
from .notify import notify
from .profiles import MOMENT_KINDS, effective_values, features_used, find_profile

DEFAULT_PREFS = {
    "min_duration": 15, "max_duration": 59, "clips_per_video": 6, "priorities": [], "avoid_words": [],
    "themes": "", "intensity": 0.6, "layout": "auto", "fps": 30, "variant_min_days": 7,
    "reference_refresh_days": 7, "auto_render": True,
    # lives longas: a quantidade de cortes acompanha a duracao (canais de cortes tiram 5 a 15 por hora)
    "clips_per_hour": 6,
    # pares [como a transcricao escreve, como deve aparecer] para nomes, apelidos, jogos e girias
    "glossary": [],
    # posicao fixa da camera do streamer no overlay da live (vale para todas as lives do projeto)
    "cam_rect": None,
    # de quem e o material: own (proprio), authorized (com permissao do streamer), third_party (sem permissao)
    "source_rights": "own",
    # bipe de palavrao: off, start (so os primeiros 7 s, onde o YouTube e mais rigido), all, mute_all
    "bleep": "start",
    # cortes: direto, sem zoom/efeitos, gancho na emenda e legenda em frases (padrao dos canais de cortes);
    # dinamico: o estilo com zooms, efeitos sonoros e transicoes
    "edit_style": "cortes",
    # fracao da altura da tela ocupada pela camera no layout camera + jogo (cortes observados: 29% a 50%)
    "cam_height": 0.38,
    # quanto o chat demora para reagir ao lance (s): atraso da transmissao + tempo de digitar
    "chat_lag_s": 18,
    # espera minima entre a live e a publicacao (h); ex.: o Gaules so libera cortes 24 h depois do VOD
    "publish_delay_hours": 0,
    # cortes: titulo em CAIXA ALTA com o nome do streamer (padrao dos canais BR); normal: frase comum
    "title_style": "cortes",
}
LONG_VIDEO_S = 1800.0
MAX_CLIPS = 60
log = logging.getLogger(__name__)
# idioma detectado pelo reconhecimento de fala abaixo desta confianca (ou sem nenhuma fala: o Whisper "detecta"
# ingles em cima de silencio, com ~0,5) nao vale mais que o idioma do projeto
LANG_MIN_CONFIDENCE = 0.7


def effective_language(detected: str | None, confidence: float | None, project_language: str | None, *,
                       has_speech: bool = True) -> str:
    """Idioma dos textos do corte: o detectado so quando ha fala e a deteccao e confiavel; senao, o do projeto."""
    proj = str(project_language or "").strip()[:2].lower()
    det = str(detected or "").strip()[:2].lower()
    if not det:
        return proj or "pt"
    if proj and (not has_speech or float(confidence or 0.0) < LANG_MIN_CONFIDENCE):
        return proj
    return det


def clips_wanted(prefs: dict, duration: float) -> int:
    """Videos curtos usam `clips_per_video`; lives longas, `clips_per_hour` (nunca menos que o primeiro)."""
    base = int(prefs.get("clips_per_video") or 6)
    per_hour = float(prefs.get("clips_per_hour") or 0)
    if per_hour <= 0 or duration <= LONG_VIDEO_S:
        return base
    return int(min(MAX_CLIPS, max(base, round(duration / 3600.0 * per_hour))))


def load_transcript(path: Path, prefs: dict | None = None) -> Transcript:
    """Transcricao com o glossario do projeto aplicado (legendas, titulos e IA leem a versao corrigida)."""
    tr = Transcript.load(path)
    tr.drop_foreign()  # fala do jogo em outro idioma (cutscene em inglês numa live em português) não é do streamer
    tr.join_hyphen_pieces()  # "bem -vindos" vira "bem-vindos" antes do glossario, da legenda e da IA
    glossary = (prefs or {}).get("glossary") or []
    tr.apply_glossary(glossary)
    # o mesmo fim de frase para selecao, legenda, SRT e textos da IA ("o dia Uma linha" vira "o dia. Uma linha")
    names = [w for pair in glossary if isinstance(pair, (list, tuple)) and len(pair) == 2
             for w in str(pair[1]).split()]
    tr.mark_sentence_ends(names)
    return tr


def load_chat_signal(vdir: Path, duration: float, rate: int, lag: float = 18.0) -> tuple[ChatSignal | None, dict]:
    """Chat anexado a live, se cobrir uma parte relevante dela."""
    messages = load_chat(vdir / "chat.json")
    summary = chat_summary(messages, duration)
    if not messages or (summary.get("cobertura") or 0) < 0.3:
        return None, summary
    return chat_signal(messages, duration, rate, lag=float(lag), history=load_chat_history(vdir / "chat.json")), summary

STAGES = [("ingest", "Validação do arquivo"), ("transcribe", "Transcrição"), ("analyze", "Análise de áudio e imagem"),
          ("select", "Seleção dos cortes"), ("render", "Edição e renderização"), ("done", "Concluído")]
STAGE_WEIGHT = {"ingest": (0.0, 0.04), "transcribe": (0.04, 0.44), "analyze": (0.44, 0.74), "select": (0.74, 0.86),
                "render": (0.86, 1.0)}


def prefs_of(project: Project) -> dict:
    return {**DEFAULT_PREFS, **(project.prefs or {})}


# prioridade na fila (menor sai antes): o momento marcado na live passa na frente das partes, e as partes na frente
# do resto, para o corte do lance sair enquanto a live ainda esta quente (C6)
PRIO_MARK, PRIO_SEGMENT, PRIO_DEFAULT = 10, 50, 100


def prio_of(summary: dict | None) -> int:
    kind = ((summary or {}).get("live") or {}).get("kind")
    return PRIO_MARK if kind == "mark" else PRIO_SEGMENT if kind == "segment" else PRIO_DEFAULT


def _prio(video_id: int) -> int:
    with session_scope() as db:
        v = db.get(Video, video_id)
        return prio_of(v.summary if v is not None else None)


def _set_video(video_id: int, **values) -> None:
    with session_scope() as db:
        v = db.get(Video, video_id)
        if v:
            for k, val in values.items():
                setattr(v, k, val)


def _stage_progress(ctx: JobContext, video_id: int, stage: str, label: str):
    lo, hi = STAGE_WEIGHT[stage]
    state = {"last": 0.0}

    def report(fraction: float) -> None:
        import time

        ctx.progress(fraction, label)
        now = time.monotonic()
        if now - state["last"] > 1.5:
            state["last"] = now
            _set_video(video_id, progress=round(lo + (hi - lo) * max(0.0, min(1.0, fraction)), 4))

    return report


def _load_video(video_id: int) -> tuple[Path, dict]:
    with session_scope() as db:
        v = db.get(Video, video_id)
        if v is None:
            raise PermanentError("O vídeo foi excluído.")
        if not v.path or not Path(v.path).exists():
            raise PermanentError("O arquivo original do vídeo não está mais no disco.")
        p = db.get(Project, v.project_id)
        return Path(v.path), {
            "id": v.id, "title": v.title, "filename": v.original_filename, "duration": v.duration,
            "source_type": v.source_type,
            "language": v.language, "language_confidence": v.language_confidence, "game": v.game,
            "game_source": v.game_source, "facecam": v.facecam,
            "project_id": v.project_id, "summary": dict(v.summary or {}),
            "project": {"game": p.game, "language": p.language, "mode": p.mode, "prefs": prefs_of(p),
                        "brand": dict(p.brand or {}), "tone": p.tone, "niche": p.niche, "audience": p.audience,
                        "channel": p.channel_name},
        }


def start_pipeline(db, video: Video) -> None:
    video.status, video.stage, video.progress, video.error = "processing", "ingest", 0.0, ""
    db.commit()
    enqueue(db, "video.ingest", {"video_id": video.id}, dedupe_key=f"video.ingest:{video.id}", video_id=video.id,
            priority=prio_of(video.summary))


# ----------------------------------------------------------------------------- importacao por link
@handler("video.import_url", lane="light", max_attempts=3)
def import_url(ctx: JobContext) -> None:
    """Baixa um ARQUIVO de video por link direto (HTTP/HTTPS). Paginas de plataformas nao sao aceitas."""
    video_id = int(ctx.payload["video_id"])
    with session_scope() as db:
        v = db.get(Video, video_id)
        if v is None:
            raise PermanentError("O vídeo foi excluído.")
        url = v.source_url
    s = get_settings()
    storage.check_storage()
    dest_dir = storage.video_dir(video_id)
    name = storage.safe_name(url.split("?")[0].rstrip("/").split("/")[-1] or "video.mp4")
    if Path(name).suffix.lower() not in storage.ALLOWED_EXT:
        name += ".mp4"
    tmp = dest_dir / (name + ".part")
    limit = int(s.max_upload_gb * 1024 ** 3)
    ctx.progress(0.0, "Baixando o arquivo", force=True)
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(30, read=120)) as r:
            if r.status_code >= 400:
                raise PermanentError(f"O link respondeu com erro {r.status_code}. Verifique se ele é público.")
            ctype = r.headers.get("content-type", "")
            if "text/html" in ctype:
                raise PermanentError(
                    "O link aponta para uma página, não para um arquivo de vídeo. Use um link direto para o "
                    "arquivo (por exemplo, o download do seu próprio armazenamento).")
            total = int(r.headers.get("content-length") or 0)
            if total and total > limit:
                raise PermanentError(f"O arquivo passa do limite de {s.max_upload_gb:.0f} GB.")
            done = 0
            with tmp.open("wb") as f:
                for chunk in r.iter_bytes(1024 * 1024):
                    f.write(chunk)
                    done += len(chunk)
                    if done > limit:
                        raise PermanentError(f"O arquivo passa do limite de {s.max_upload_gb:.0f} GB.")
                    ctx.progress(done / total if total else 0.0, "Baixando o arquivo")
    except PermanentError:
        tmp.unlink(missing_ok=True)
        raise
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    final = dest_dir / name
    shutil.move(str(tmp), str(final))
    sha = storage.sha256_file(final)
    if ctx.is_cancelled():
        # cancelado depois do download (o hash de um arquivo grande leva segundos): como no cancelamento
        # durante o download, o arquivo nao fica e o processamento nao comeca
        try:
            final.unlink(missing_ok=True)
        except OSError:
            pass
        ctx.check_cancel()
    with session_scope() as db:
        v = db.get(Video, video_id)
        v.path, v.original_filename, v.size_bytes, v.sha256 = str(final), name, final.stat().st_size, sha
        start_pipeline(db, v)


# ----------------------------------------------------------------------------- ingestao
@handler("video.ingest", lane="heavy", max_attempts=2)
def ingest(ctx: JobContext) -> None:
    video_id = int(ctx.payload["video_id"])
    src, _ = _load_video(video_id)
    ctx.progress(0.1, "Validando o arquivo", force=True)
    info = storage.validate_video_file(src)
    w, h = info.display_size
    poster = storage.video_dir(video_id) / "poster.jpg"
    try:
        extract_frame(src, min(info.duration * 0.1, 30.0), poster, width=640)
    except Exception:  # noqa: BLE001
        pass
    # Cancelamento pedido depois da ultima verificacao: a etapa para aqui, sem enfileirar a proxima. O status
    # nao e regravado: quem enfileira a ingestao ja marca "processing", e regravar desfazia o "cancelled".
    ctx.check_cancel()
    _set_video(video_id, duration=info.duration, width=w, height=h, fps=round(info.fps, 3),
               has_audio=info.has_audio, stage="transcribe", progress=0.04, error="")
    with session_scope() as db:
        enqueue(db, "video.transcribe", {"video_id": video_id}, dedupe_key=f"video.transcribe:{video_id}",
                video_id=video_id, priority=_prio(video_id))


# ----------------------------------------------------------------------------- transcricao
@handler("video.transcribe", lane="heavy", max_attempts=2)
def transcribe_video(ctx: JobContext) -> None:
    video_id = int(ctx.payload["video_id"])
    src, meta = _load_video(video_id)
    vdir = storage.video_dir(video_id)
    out = vdir / "transcript.json"
    _set_video(video_id, stage="transcribe")
    info = probe(src)
    if not info.has_audio:
        Transcript(language=meta["project"]["language"] or "", duration=info.duration).save(out)
    elif not out.exists() or ctx.payload.get("force"):
        report = _stage_progress(ctx, video_id, "transcribe", "Transcrevendo a fala")
        report(0.0)
        llm.unload_ollama()
        forced = ctx.payload.get("language") or None
        prompt = meta["project"]["game"] or meta["game"] or None
        try:
            tr = transcribe(src, language=forced, duration=info.duration, on_progress=report,
                            is_cancelled=ctx.is_cancelled, initial_prompt=prompt,
                            prefer_language=meta["project"]["language"] or None)
        except Cancelled:
            ctx.check_cancel()
            raise
        finally:
            unload_model()
        tr.save(out)
        llm.record_usage("transcribe_seconds", f"faster-whisper:{tr.model}:{tr.device}", info.duration, "s")
    tr = Transcript.load(out)
    ctx.check_cancel()  # vale tambem para video sem audio e transcricao ja em disco, que nao verificam antes
    # sem fala (ou com deteccao incerta), o idioma "detectado" e chute em cima de silencio: vale o do projeto
    lang = effective_language(tr.language, tr.language_probability, meta["project"]["language"],
                              has_speech=bool(tr.segments)) if (tr.language or meta["project"]["language"]) else ""
    _set_video(video_id, language=lang,
               language_confidence=round(tr.language_probability, 3), stage="analyze",
               progress=STAGE_WEIGHT["transcribe"][1])
    with session_scope() as db:
        enqueue(db, "video.analyze", {"video_id": video_id}, dedupe_key=f"video.analyze:{video_id}",
                video_id=video_id, priority=prio_of(meta["summary"]))


# ----------------------------------------------------------------------------- analise
def _alive_times(sig_path: Path, duration: float, fractions: tuple[float, ...]) -> list[float]:
    """Instantes perto de `fractions` da duracao com imagem de verdade (sem tela preta nem imagem congelada)."""
    wanted = [duration * f for f in fractions]
    try:
        from .ai.selection import dead_picture_spans

        dead = dead_picture_spans(Signals.load(sig_path))
    except Exception:  # noqa: BLE001  (sem curvas: usa os instantes de sempre)
        return wanted
    out: list[float] = []
    for t in wanted:
        if not any(a <= t <= b for a, b in dead):
            out.append(t)
            continue
        # o trecho com imagem mais proximo
        options = [b + 1.0 for a, b in dead if b + 1.0 < duration] + [a - 1.0 for a, b in dead if a - 1.0 > 0]
        options = [x for x in options if not any(a <= x <= b for a, b in dead)]
        if options:
            out.append(min(options, key=lambda x: abs(x - t)))
    return sorted(set(round(x, 2) for x in out))


@handler("video.analyze", lane="heavy", max_attempts=2)
def analyze_video(ctx: JobContext) -> None:
    video_id = int(ctx.payload["video_id"])
    src, meta = _load_video(video_id)
    vdir = storage.video_dir(video_id)
    _set_video(video_id, stage="analyze")
    info = probe(src)
    sig_path = vdir / "signals.npz"
    if not sig_path.exists() or ctx.payload.get("force"):
        report = _stage_progress(ctx, video_id, "analyze", "Analisando áudio e movimento")
        try:
            sig = analyze_signals(src, info, vdir / "work", on_progress=lambda f: report(f * 0.85),
                                  is_cancelled=ctx.is_cancelled)
        except Cancelled:
            ctx.check_cancel()
            raise
        sig.save(sig_path)
    ctx.progress(0.88, "Procurando facecam", force=True)
    facecam = meta["facecam"]
    cam_rect = meta["project"]["prefs"].get("cam_rect")
    if facecam and facecam.get("manual"):
        pass  # marcada a mao neste video: vale mais que a do projeto e que a deteccao
    elif cam_rect:
        facecam = {**cam_rect, "project": True}  # o overlay da live e o mesmo em todas as lives do streamer
    elif facecam is None or facecam.get("project") or ctx.payload.get("force"):
        try:
            facecam = detect_facecam(src, info, vdir / "work")
        except Exception:  # noqa: BLE001
            facecam = None

    ctx.progress(0.93, "Identificando o jogo", force=True)
    updates: dict = {"facecam": facecam}
    if meta["game_source"] != "manual":
        tr = Transcript.load(vdir / "transcript.json") if (vdir / "transcript.json").exists() else Transcript()
        frames: list[Path] = []
        if llm.available(vision=True) and not meta["project"]["game"]:
            # so quadros com imagem: num quadro preto a IA "via" uma Triforce que so existia na fala (TS-03)
            for i, at in enumerate(_alive_times(sig_path, info.duration, (0.3, 0.7))):
                fp = vdir / "work" / f"game_{i}.jpg"
                try:
                    extract_frame(src, at, fp, width=640)
                    frames.append(fp)
                except Exception:  # noqa: BLE001
                    pass
        streamer = dict((meta["project"]["brand"] or {}).get("streamer") or {})
        found = games.identify_game(filename=meta["filename"], title=meta["title"],
                                    transcript_text=" ".join(s["text"] for s in tr.segments[:80]),
                                    project_game=meta["project"]["game"], frames=frames or None,
                                    # titulo de live e chamariz ("LIVE 24 JOGANDO GTA 6" jogando Mario Kart)
                                    title_trusted=meta.get("source_type") != "live",
                                    not_games=[str(streamer.get("name") or ""), str(streamer.get("handle") or ""),
                                               str(meta["project"].get("channel") or "")])
        updates.update(game=found["game"], game_confidence=found["confidence"], game_source=found["source"])
        with session_scope() as db:  # junta ao resumo (o chat anexado antes da analise fica la)
            current = dict((db.get(Video, video_id).summary or {}))
        updates["summary"] = {**current, "game_evidence": found["evidence"]}
    shutil.rmtree(vdir / "work", ignore_errors=True)
    ctx.check_cancel()  # a identificacao do jogo pode esperar a IA por muito tempo sem verificar
    _set_video(video_id, stage="select", progress=STAGE_WEIGHT["analyze"][1], **updates)
    with session_scope() as db:
        enqueue(db, "video.select", {"video_id": video_id}, dedupe_key=f"video.select:{video_id}",
                video_id=video_id, priority=prio_of(meta["summary"]))


# ----------------------------------------------------------------------------- selecao
def _has_speech(vdir: Path) -> bool:
    try:
        return bool(Transcript.load(vdir / "transcript.json").segments)
    except Exception:  # noqa: BLE001
        return False


def _live_cuts(video_id: int, live_info: dict, duration: float,
               live_ctx: dict) -> tuple[list[dict], dict, list[dict] | None]:
    """Cortes que os outros videos da mesma gravacao ja fizeram, em segundos deste video, e a origem das marcas.

    Antes, um momento marcado ja cortado bloqueava a janela INTEIRA do recorte dele (80 s) e a parte descartava o
    lance mais forte da live por cair nela; enquanto isso um vizinho que pegava so metade do lance passava (SEL-02).
    Agora valem os cortes de verdade: o que ja esta num corte sai; um lance maior colado num corte ainda nao
    aprovado vira o lance inteiro e substitui o antigo. A janela da marca so continua bloqueada enquanto o video
    dela ainda nao tem corte (selecao em andamento)."""
    from .live import mark_times, session_videos
    from .models import LiveSession, Publication

    sid = int(live_info.get("session_id") or 0)
    offset = float(live_info.get("offset") or 0)
    existing: list[dict] = []
    with session_scope() as db:
        row = db.get(LiveSession, sid) if sid else None
        if row is None:
            return existing, live_ctx, None
        marks = [dict(m) for m in (row.marks or [])]
        videos = [v for v in session_videos(db, sid, row.project_id) if v.id != video_id]
        others = {v.id: float(((v.summary or {}).get("live") or {}).get("offset") or 0) for v in videos}
        kinds = {v.id: str(((v.summary or {}).get("live") or {}).get("kind") or "") for v in videos}
        if others:
            # o corte que falhou no render (ex.: recusado por gravacao sem som) continua ocupando o lance: sem
            # isso cada video seguinte da live recortava o mesmo momento de novo, com sobreposicao (live real)
            rows = db.scalars(select(Clip).where(Clip.video_id.in_(list(others)), Clip.approval != "rejected")).all()
            published = set(db.scalars(select(Publication.clip_id).where(
                Publication.clip_id.in_([c.id for c in rows]))).all()) if rows else set()
            for c in rows:
                if (c.plan or {}).get("format") == "horizontal":
                    continue
                a = others[c.video_id] + float(c.start) - offset
                b = others[c.video_id] + float(c.end) - offset
                if b <= 0 or a >= duration:
                    continue
                mark_t, mark_label = _clip_mark(c, others[c.video_id], offset, marks)
                existing.append({"id": c.id, "start": round(a, 2), "end": round(b, 2), "score": float(c.score or 0),
                                 "mark_t": mark_t, "label": mark_label,
                                 "replaceable": c.approval == "pending" and c.id not in published
                                 and c.variant_of is None, "kind": kinds.get(c.video_id, ""),
                                 "quality": _clip_quality(c),
                                 # bordas gravadas pela selecao: um comeco fora de frase nunca ganha de um na frase
                                 "start_kind": str((c.signals or {}).get("borda_inicio") or ""),
                                 "end_kind": str((c.signals or {}).get("borda_fim") or "")})
    ctx = dict(live_ctx)
    if existing and ctx.get("exclude"):
        ctx["exclude"] = [(a, b) for a, b in ctx["exclude"]
                          if not any(min(b, e["end"]) - max(a, e["start"]) > 0 for e in existing)]
    meta: list[dict] = []
    kind = live_info.get("kind")
    for rel in ctx.get("marks") or []:
        if kind == "mark":
            found = next((m for m in marks if int(m.get("n") or 0) == int(live_info.get("mark") or 0)), None)
        else:
            found = next((m for m in marks if abs(mark_times(m)[-1] - offset - float(rel)) < 0.05), None)
        meta.append({"source": (found or {}).get("source") or "key", "live_t": round(offset + float(rel), 2),
                     "note": str((found or {}).get("reason") or "")})
    return existing, ctx, meta


def _clip_mark(c, video_offset: float, offset: float, marks: list[dict]) -> tuple[float | None, str]:
    """Corte de uma marca do operador (F8 ou rotulo): o instante da tecla em segundos deste video e o rotulo.
    (None, "") se o corte nao vem de marca. Sem o instante gravado (corte antigo), a marca da sessao mais perto
    do corte."""
    from .live import mark_times

    sig = c.signals or {}
    if sig.get("fonte") != "marca":
        return None, ""
    a, b = video_offset + float(c.start), video_offset + float(c.end)
    t = None
    try:
        if sig.get("marca_t") is not None:
            t = video_offset + float(sig["marca_t"])
    except (TypeError, ValueError):
        t = None
    near = sorted(((abs(mark_times(m)[-1] - (t if t is not None else (a + b) / 2)), m) for m in marks
                   if a - 15.0 <= mark_times(m)[-1] <= b + 15.0), key=lambda x: x[0])
    if t is None and near:
        t = mark_times(near[0][1])[-1]
    if t is None:
        return None, ""
    label = str((near[0][1].get("label") if near else "") or "")
    return round(t - offset, 2), label


def _clip_quality(c) -> float:
    """Qualidade gravada pela selecao que fez o corte (nota sem o bonus de origem + bordas). Corte de uma selecao
    antiga: a nota sem o bonus de 15 pontos da marca/pedido (as duas notas ficam na mesma escala)."""
    from .ai.selection import COMMAND_BONUS, FORCED_SOURCES

    sig = c.signals or {}
    if sig.get("qualidade") is not None:
        try:
            return float(sig["qualidade"])
        except (TypeError, ValueError):
            pass
    score = float(c.score or 0)
    return round(score - COMMAND_BONUS, 1) if sig.get("fonte") in FORCED_SOURCES else score


def _supersede(db, ids: list[int], new_id: int, whole: bool = True) -> None:
    """O corte novo fica com o lance: os cortes antigos (ainda nao aprovados nem publicados) saem da lista. A nota
    so diz "pega o lance inteiro" quando o novo contem o antigo (`whole`)."""
    for old_id in ids:
        old = db.get(Clip, int(old_id))
        if old is None or old.approval != "pending":
            continue
        old.approval = "rejected"
        note = (f"Substituído pelo corte {new_id}, que pega o lance inteiro." if whole else
                f"Substituído pelo corte {new_id}, do mesmo lance com começo e fim de frase melhores.")
        if note not in (old.reason or ""):
            old.reason = f"{old.reason or ''} {note}".strip()
        old.signals = {**(old.signals or {}), "substituido_por": new_id}
        from .exports import unexport

        unexport(old)  # o substituto entra na pasta de cortes prontos quando renderizar
        # corte vizinho aparado para nao encostar no que saiu: o trecho entre os dois pode ter sumido de todos
        # os cortes (r2 do GTA 6: a virada 193,2-202,4 s). Fica o aviso no vizinho, com a janela de antes
        for nb in db.scalars(select(Clip).where(Clip.project_id == old.project_id,
                                                Clip.approval != "rejected")).all():
            sig = nb.signals or {}
            if nb.id in (old.id, new_id) or sig.get("aparado_por") != old.id:
                continue
            before = sig.get("janela_antes_do_aparo") or []
            span = (f" (a janela antes do aparo ia de {float(before[0]):.1f} a {float(before[1]):.1f} s do vídeo)"
                    if len(before) == 2 else "")
            warn = (f"Este corte foi aparado para não encostar no corte {old.id}, que depois foi substituído pelo "
                    f"corte {new_id}: a virada pode ter ficado de fora{span}; confira.")
            if warn not in (nb.reason or ""):
                nb.reason = f"{nb.reason or ''} {warn}".strip()
            nb.signals = {**sig, "aviso_aparo": warn}


GENERIC_TITLES = set(MOMENT_KINDS.values())


def _unstretch(text: str) -> str:
    """Letra esticada do chat ("lindoooo", "SINISTROOOO") volta ao normal no titulo e no gancho."""
    import re

    return re.sub(r"([^\W\d_])\1{2,}", r"\1", text)


def _chat_text(c, messages: list, lag: float, tr: Transcript) -> None:
    """Assunto do chat no trecho do corte: guardado nos sinais (a IA dos textos usa) e, num corte sem fala, vira o
    titulo de trabalho (em vez de "Momento engraçado") e o gancho (TS-05, TS-07)."""
    from .ai.selection import clean_hook, hook_problem

    topic = chat_topic(messages, c.start, c.end, lag)
    if not topic.get("mensagens"):
        return
    c.signals["chat_assunto"] = {k: topic[k] for k in ("palavras", "frases", "risadas", "mensagens")}
    if c.signals.get("palavras", 0) >= 4 or c.no_lance:
        return  # com fala, titulo e gancho vem dela; marca sem lance nao ganha assunto emprestado do chat
    phrases = [f for f in topic["frases"] if len(f.split()) >= 2] + \
              [f for f in topic["frases"] if len(f.split()) < 2 and len(f.strip(" ?!.")) >= 5]
    if phrases and not c.label and (not c.title or c.title in GENERIC_TITLES):
        title = _unstretch(clean_hook(phrases[0])).strip(" ?!.")
        c.title = (title.capitalize() if title.isupper() or title.islower() else title)[:80]
    if not c.hook_text:
        for option in phrases:
            hook = _unstretch(clean_hook(option)).rstrip(" ?!.")
            hook = hook.capitalize() if hook.isupper() or hook.islower() else hook
            if len(hook.split()) >= 2 and not hook_problem(hook):
                c.hook_text = hook + ("?" if option.strip().endswith("?") else "")
                break


@handler("video.select", lane="heavy", max_attempts=2)
def select_video(ctx: JobContext) -> None:
    from .research.service import ensure_fresh_references

    video_id = int(ctx.payload["video_id"])
    src, meta = _load_video(video_id)
    vdir = storage.video_dir(video_id)
    prefs = meta["project"]["prefs"]
    game = meta["game"] or meta["project"]["game"]
    language = effective_language(meta["language"], meta.get("language_confidence"), meta["project"]["language"],
                                  has_speech=_has_speech(vdir))
    _set_video(video_id, stage="select")
    report = _stage_progress(ctx, video_id, "select", "Pesquisando referências")
    report(0.02)

    research_note = ""
    try:
        research_note = ensure_fresh_references(game, language, max_age_days=int(prefs["reference_refresh_days"]),
                                                is_cancelled=ctx.is_cancelled)
    except Cancelled:
        ctx.check_cancel()
    except Exception as exc:  # noqa: BLE001  (pesquisa e complementar: a edicao segue com a base editorial)
        research_note = f"Pesquisa de referências indisponível agora: {exc}"
    ctx.check_cancel()

    report(0.3)
    ctx.progress(0.3, "Selecionando os melhores momentos", force=True)
    tr = load_transcript(vdir / "transcript.json", prefs)
    sig = Signals.load(vdir / "signals.npz")
    info = probe(src)
    lag = float(prefs.get("chat_lag_s") or 18)
    live_info = ((meta.get("summary") or {}).get("live") or {})
    if live_info.get("kind") in ("mark", "segment") and not (vdir / "chat.json").exists():
        # momento marcado (ou sugestao do chat aceita) tambem leva o chat da sessao: sem ele a selecao nao via a
        # reacao e os titulos ficavam genericos com o chat explodindo (TS-05)
        try:
            from .livechat.service import attach_live_chat

            with session_scope() as db:
                v = db.get(Video, video_id)
                if v is not None and attach_live_chat(db, v, sig.duration, lag):
                    meta["summary"] = dict(v.summary or {})
        except Exception:  # noqa: BLE001  (o chat nunca derruba a selecao)
            log.exception("falha ao juntar o chat da gravação ao vídeo %s", video_id)
    chat, chat_info = load_chat_signal(vdir, sig.duration, sig.rate, lag=lag)

    with session_scope() as db:
        profiles = {key: find_profile(db, key, game, language) for key in
                    ("competitive", "funny", "horror", "tutorial", "story")}
        values = {key: effective_values(row, key) for key, row in profiles.items()}
        used = {key: features_used(row, key) for key, row in profiles.items()}
        profile_meta = {key: {"id": row.id if row else None, "game": row.game if row else "",
                              "sample": row.sample_size if row else 0,
                              "analyzed_at": (row.analyzed_at.isoformat() + "Z") if row and row.analyzed_at else None,
                              "reference_ids": list(row.reference_ids or [])[:12] if row else []}
                        for key, row in profiles.items()}

    from .live import select_context

    live_ctx = select_context(meta.get("summary") or {}, sig.duration, prefs)
    existing: list[dict] = []
    mark_meta: list[dict] | None = None
    if live_info.get("kind") in ("mark", "segment"):
        existing, live_ctx, mark_meta = _live_cuts(video_id, live_info, sig.duration, live_ctx)
    want = int(ctx.payload.get("max_clips") or live_ctx.get("max_clips") or clips_wanted(prefs, sig.duration))
    sel_prefs = SelectionPrefs(
        min_duration=float(prefs["min_duration"]), max_duration=float(prefs["max_duration"]),
        max_clips=want,
        priorities=list(prefs["priorities"] or []), avoid_words=list(prefs["avoid_words"] or []),
        themes=str(prefs.get("themes") or ""), language=language,
        # parte da gravacao: a cota pela duracao (1 corte em 5 min) ganha vagas so para picos fortes do chat (SEL-03)
        burst_clips=max(1, want) if live_info.get("kind") == "segment" and not ctx.payload.get("max_clips") else 0)
    from .insights import kind_bonus

    with session_scope() as db:
        bonus = kind_bonus(db, meta["project_id"])
    from . import twitch

    viewer_clips = twitch.load(vdir)
    # trecho de gravação de live: só os momentos cujo centro cai na parte dele (o vizinho cobre o resto) e fora
    # dos momentos marcados que já viraram corte à parte; o filtro vem antes da escolha, para não gastar vagas (L07)
    chosen, sel_info = select_clips(tr, sig, sel_prefs, game=game, duration_hints=values, kind_bonus=bonus,
                                    chat=chat, marks=live_ctx.get("marks"), viewer_clips=viewer_clips,
                                    mark_labels=live_ctx.get("mark_labels"), own=live_ctx.get("own"),
                                    exclude=live_ctx.get("exclude"), hints=live_ctx.get("hints"),
                                    existing=existing, mark_meta=mark_meta,
                                    live_offset=float(live_info["offset"]) if live_info.get("kind") in
                                    ("mark", "segment") and live_info.get("offset") is not None else None,
                                    talk=not game, live_kind=str(live_info.get("kind") or ""))
    if chat is not None:
        messages = load_chat(vdir / "chat.json")
        for c in chosen:
            _chat_text(c, messages, lag, tr)
    if bonus:
        sel_info["ajuste_por_resultados"] = bonus
    if chat_info:
        sel_info["chat"] = {**chat_info, "usado": chat is not None}
        with session_scope() as db:  # a cobertura so e conhecida com a duracao do video
            v = db.get(Video, video_id)
            if v is not None and (v.summary or {}).get("chat"):
                v.summary = {**v.summary, "chat": {**v.summary["chat"], **chat_info}}
    ctx.check_cancel()
    report(0.7)

    curve = excitement_curve(sig)
    all_peaks = [p["t"] for p in find_peaks(curve, sig.rate, min_gap_s=4.0, limit=200, min_z=0.3)]
    created: list[int] = []
    brand = meta["project"]["brand"]
    replace = bool(ctx.payload.get("replace", True))
    with session_scope() as db:
        rows = db.scalars(select(Clip).where(Clip.video_id == video_id)).all()
        # uma nova selecao substitui candidatos ainda nao renderizados/aprovados; o resto e preservado
        # cortes longos horizontais sao montados a mao: uma nova selecao nunca os apaga
        replaceable = {c.id for c in rows if replace and c.approval == "pending" and c.variant_of is None
                       and c.status in ("candidate", "failed") and (c.plan or {}).get("format") != "horizontal"}
        # o corte longo horizontal (minutos da live, outro formato) nao e repeticao de um corte vertical: se ele
        # entrasse aqui, um corte longo de 0 a 7 min impedia qualquer corte novo dentro dele
        # o corte trocado sozinho por outro que pega o lance inteiro (`substituido_por`) nao foi recusado pelo
        # usuario: ele nao bloqueia o trecho. Antes, "Refazer com IA" na parte 2 do felps nao conseguia trocar o
        # corte do momento marcado (que comecava no meio da frase) porque o corte antigo da parte, trocado por ele,
        # ainda ocupava o lance
        kept_ranges = [(c.start, c.end) for c in rows
                       if c.id not in replaceable and (c.plan or {}).get("format") != "horizontal"
                       and not (c.approval == "rejected" and (c.signals or {}).get("substituido_por"))]
    kept_ranges += [tuple(r) for r in live_ctx.get("exclude") or []]  # momentos marcados já cortados à parte

    # Os planos sao calculados FORA de qualquer transacao de escrita (o progresso grava no banco).
    planned: list[tuple] = []
    repeated = 0
    for i, c in enumerate(chosen):
        if any(min(c.end, e1) - max(c.start, e0) > 0.5 * min(c.duration, e1 - e0) for e0, e1 in kept_ranges):
            repeated += 1
            continue  # ja existe um corte equivalente (evita repeticao)
        ctx.progress(0.7 + 0.3 * i / max(1, len(chosen)), "Planejando a edição de cada corte")
        profile = values[c.profile_key]
        plan = build_plan(src=src, info=info, start=c.start, end=c.end, kind=c.kind,
                          profile_key=c.profile_key, profile=profile, sig=sig, tr=tr,
                          peaks=[p for p in all_peaks if c.start <= p <= c.end][:6] or c.peaks,
                          hook_text=c.hook_text, facecam=meta["facecam"],
                          layout_pref=str(prefs.get("layout") or "auto"),
                          intensity=float(prefs["intensity"]), brand=brand, fps=int(prefs.get("fps") or 30),
                          bleep=str(prefs.get("bleep") or "off"), edit_style=str(prefs.get("edit_style") or "cortes"),
                          cam_height=float(prefs.get("cam_height") or 0.40))
        plan["references"] = {"profile": profile_meta[c.profile_key], "features": used[c.profile_key]}
        planned.append((c, plan))
    ctx.check_cancel()

    auto_render = bool(prefs.get("auto_render", True))
    with session_scope() as db:
        for old_id in replaceable:
            old = db.get(Clip, old_id)
            if old is not None:
                storage.remove_tree(get_settings().clips_dir / str(old.id))
                db.delete(old)
        db.flush()
        for c, plan in planned:
            clip = Clip(video_id=video_id, project_id=meta["project_id"], start=c.start, end=c.end,
                        title=c.title, kind=c.kind, reason=c.reason, score=c.score,
                        signals={**c.signals, "fonte": c.source, "picos": c.peaks}, profile_key=c.profile_key,
                        profile_reason=c.profile_reason, plan=plan, status="candidate",
                        approval="pending")
            db.add(clip)
            db.flush()
            created.append(clip.id)
            if c.replaces:
                _supersede(db, c.replaces, clip.id, whole=c.whole)
        v = db.get(Video, video_id)
        summary = dict(v.summary or {})
        summary.update(selection=sel_info, research=research_note, clips_created=len(created))
        v.summary = summary
        rendering = bool(created) and auto_render
        v.stage = "render" if rendering else "done"
        v.progress = STAGE_WEIGHT["select"][1] if rendering else 1.0
        v.status = "processing" if rendering else "ready"
        summary["selection"] = {**(summary.get("selection") or {}), "ja_tinham_corte": repeated}
        v.summary = summary
        if not created and not chosen and not kept_ranges:
            notify(db, "warning", f"Nenhum corte encontrado em “{v.title}”",
                   "A análise não achou trechos que atendam às regras de duração e conteúdo. Ajuste as "
                   "preferências do projeto ou crie um corte manualmente.", f"/videos/{video_id}",
                   f"no-clips:{video_id}")
        sid = live_info.get("session_id")
        if sel_info.get("aviso_imagem"):
            # tela preta/imagem congelada: o motivo de nao ter corte (ou de ter menos) e a captura, nao a live
            notify(db, "warning", f"Trecho sem imagem em “{v.title}”", sel_info["aviso_imagem"], f"/videos/{video_id}",
                   f"no-picture:{video_id}")
        if sel_info.get("aviso_som"):
            notify(db, "warning", f"Gravação sem som: “{v.title}”", sel_info["aviso_som"], f"/videos/{video_id}",
                   f"silent-audio:live-{sid}" if sid else f"silent-audio:{video_id}")
        if not created and repeated and not (meta.get("summary") or {}).get("live"):
            # nova selecao sem corte novo: avisa por que, em vez de terminar calada
            notify(db, "info", f"Nenhum corte novo em “{v.title}”",
                   ("O momento encontrado já tem" if repeated == 1 else f"Os {repeated} momentos encontrados já têm")
                   + " corte neste vídeo (aprovado, editado ou "
                   "renderizado). Exclua ou rejeite um corte para refazê-lo, ou crie um corte manualmente.",
                   f"/videos/{video_id}", f"no-new-clips:{video_id}")
    if prefs.get("auto_render", True):
        with session_scope() as db:
            for cid in created:
                enqueue(db, "clip.render", {"clip_id": cid}, dedupe_key=f"clip.render:{cid}", video_id=video_id,
                        clip_id=cid, priority=prio_of(meta["summary"]))
    if ((meta.get("summary") or {}).get("live") or {}).get("kind") == "mark":
        from .live import mark_video_result

        if not created:
            # sem corte: a marca falha e a parte dona seleciona de novo com o momento forçado; se o lance já virou
            # corte de outra marca vizinha, não há o que refazer
            repeated = sel_info.get("ja_cortados_a_parte", 0) > 0
            if sel_info.get("marca_vetada"):
                # a janela do recorte nao fecha com comeco e fim de frase (ex.: a fala vai ate a borda do recorte):
                # a parte dona, que tem a fala inteira, refaz o momento com ele forçado
                repeated = False
            mark_video_result(video_id, ok=False, reselect=not repeated, reopen=True,
                              error="Mesmo lance de um momento marcado antes: já virou corte." if repeated else
                              ("O recorte do momento corta a fala no meio; a parte da live refaz este momento com "
                               "a fala inteira." if sel_info.get("marca_vetada") else
                               "A seleção não achou um corte neste momento."))
        elif not prefs.get("auto_render", True):
            mark_video_result(video_id, ok=True)  # sem render automático: o corte já está na lista para revisar


# ----------------------------------------------------------------------------- render
@handler("clip.render", lane="heavy", max_attempts=2)
def render(ctx: JobContext) -> None:
    clip_id = int(ctx.payload["clip_id"])
    with session_scope() as db:
        clip = db.get(Clip, clip_id)
        if clip is None:
            raise PermanentError("O corte foi excluído.")
        video = db.get(Video, clip.video_id)
        project = db.get(Project, clip.project_id)
        if not video or not video.path or not Path(video.path).exists():
            raise PermanentError("O vídeo original deste corte não está mais no disco.")
        src = Path(video.path)
        start, end, plan = clip.start, clip.end, dict(clip.plan or {})
        brand = dict(project.brand or {})
        video_id, video_title = video.id, video.title
        # jogo nos textos e nas hashtags so quando confirmado (projeto, manual ou nome no titulo/arquivo): a sugestao
        # da IA ("Cellbit", "Zelda" numa tela preta) virava #zelda e #cellbitgame (TS-03)
        game = project.game or (video.game if video.game_source in ("manual", "project", "heuristic") else "")
        # o idioma "detectado" em cima de silencio (ingles, 0,5) nao passa por cima do idioma do projeto (TS-02)
        language = effective_language(video.language, video.language_confidence, project.language,
                                      has_speech=bool((clip.plan or {}).get("words")))
        proj = {"mode": project.mode, "tone": project.tone, "niche": project.niche, "audience": project.audience,
                "channel": project.channel_name, "streamer": dict(brand.get("streamer") or {}),
                "rights": str(prefs_of(project).get("source_rights") or "own"),
                "title_style": str(prefs_of(project).get("title_style") or "cortes"),
                "fmt": "horizontal" if plan.get("format") == "horizontal" else "vertical"}
        music = None
        mid = (plan.get("audio") or {}).get("music_id")
        if mid:
            track = db.get(MusicTrack, int(mid))
            if track and track.licensed and Path(track.path).exists():
                music = Path(track.path)
        clip.status, clip.error = "rendering", ""
        need_meta = not (clip.meta or {}).get("youtube")
        meta_at_start = copy.deepcopy(clip.meta or {})
        title, reason, kind = clip.title, clip.reason, clip.kind
        hook_text = ((plan.get("hook") or {}).get("text")) or ""
        chat_about = dict((clip.signals or {}).get("chat_assunto") or {})

    # O que este render vai produzir. O editor continua aceitando "Salvar" enquanto o FFmpeg roda; no fim,
    # o corte so e marcado como atualizado se inicio/fim/plano ainda forem estes.
    rendered_hash = plan_hash(start, end, plan, brand)
    storage.check_storage()
    out_dir = storage.clip_dir(clip_id)
    try:
        result = render_clip(src, start, end, plan, out_dir, brand=brand, music_path=music,
                             on_progress=lambda f: ctx.progress(f * 0.9, "Renderizando o corte"),
                             is_cancelled=ctx.is_cancelled, basename=f"clip_{clip_id}")
    except Cancelled:
        with session_scope() as db:
            c = db.get(Clip, clip_id)
            if c:
                c.status = "rendered" if c.output_path and Path(c.output_path).exists() else "candidate"
        ctx.check_cancel()
        raise

    meta = None
    if need_meta or ctx.payload.get("refresh_meta"):
        ctx.progress(0.93, "Gerando títulos e descrições", force=True)
        transcript_text = " ".join(w["text"] for w in plan.get("words", []))
        # so os padroes de titulo que o usuario deixou ligados no perfil entram no pedido a IA
        patterns = [f["value"] for f in (plan.get("references") or {}).get("features", [])
                    if str(f.get("feature", "")).lower().startswith("título") and f.get("applied", True)]
        try:
            meta = generate_metadata(title=title, hook_text=hook_text, reason=reason, transcript=transcript_text,
                                     game=game, kind_label=MOMENT_KINDS.get(kind, kind), language=language,
                                     tone=proj["tone"], niche=proj["niche"], audience=proj["audience"],
                                     channel=proj["channel"], title_patterns=patterns,
                                     variant_hint=str(ctx.payload.get("variant_hint") or ""),
                                     streamer=proj["streamer"], rights=proj["rights"],
                                     title_style=proj["title_style"], fmt=proj["fmt"], chat=chat_about)
        except Exception:  # noqa: BLE001
            meta = None

    content_hash = storage.sha256_file(result.output)
    with session_scope() as db:
        clip = db.get(Clip, clip_id)
        if clip is None:
            return
        clip.output_path, clip.cover_path, clip.srt_path = str(result.output), str(result.cover), str(result.srt)
        clip.output_duration = result.duration
        # editado durante o render: o arquivo novo existe, mas o corte continua "precisa renderizar de novo"
        unchanged = plan_hash(clip.start, clip.end, dict(clip.plan or {}), brand) == rendered_hash
        clip.render_hash = rendered_hash if unchanged else ""
        clip.content_hash = content_hash
        clip.status, clip.rendered_at, clip.error = "rendered", utcnow(), ""
        if meta and (clip.meta or {}) == meta_at_start:  # nao troca textos salvos pelo usuario durante o render
            clip.meta = meta
        llm.record_usage("render_seconds", result.encoder, result.duration, "s")
    # Cancelado com o arquivo ja pronto (ex.: enquanto a IA escrevia os titulos): o registro acima vale, porque
    # o arquivo novo ja esta no destino, mas a tarefa termina como cancelada e nada e aprovado ou agendado sozinho.
    # Corte pronto: vai sozinho para a pasta de cortes prontos (Videos\Clipador), com capa e texto para postar.
    from .exports import export_clip

    export_clip(clip_id)
    ctx.check_cancel()
    _after_render(video_id, video_title, clip_id, proj["mode"])
    from .live import mark_video_result

    mark_video_result(video_id, ok=True)  # vídeo de momento marcado: a marca fica "clip_ready"


def _after_render(video_id: int, video_title: str, clip_id: int, mode: str) -> None:
    from .publish.scheduler import autopilot_schedule

    with session_scope() as db:
        pending = db.scalars(select(Clip).where(Clip.video_id == video_id,
                                                Clip.status.in_(("candidate", "rendering")))).all()
        # cortes "candidate" sem tarefa ativa nao seguram o video
        from .models import Job

        active = db.scalars(select(Job).where(Job.video_id == video_id, Job.type == "clip.render",
                                              Job.status.in_(("queued", "running")))).all()
        active_ids = {j.clip_id for j in active if j.clip_id != clip_id}
        still = [c for c in pending if c.id in active_ids]
        # uma etapa do video na fila (ex.: nova selecao pedida enquanto o corte longo renderizava) segura o video
        # em "processando": sem isto ele aparecia pronto e a selecao ainda nem tinha rodado
        stage_pending = db.scalars(select(Job.id).where(Job.video_id == video_id, Job.type.like("video.%"),
                                                        Job.status.in_(("queued", "running")))).first()
        v = db.get(Video, video_id)
        if v is not None:
            total = len(db.scalars(select(Clip.id).where(Clip.video_id == video_id)).all()) or 1
            done = total - len(still)
            if still:
                lo, hi = STAGE_WEIGHT["render"]
                v.progress = round(lo + (hi - lo) * done / total, 4)
            elif v.status == "processing" and stage_pending is None:
                v.status, v.stage, v.progress = "ready", "done", 1.0
                if mode != "auto":
                    notify(db, "action", f"Cortes prontos para revisão: “{video_title}”",
                           ("1 corte renderizado aguardando sua aprovação." if done == 1
                            else f"{done} cortes renderizados aguardando sua aprovação."), f"/videos/{video_id}",
                           f"review:{video_id}")
    if mode == "auto":
        with session_scope() as db:
            clip = db.get(Clip, clip_id)
            # render_hash vazio = ha alteracoes salvas que este render nao incluiu: nao aprova nem agenda sozinho
            # corte sem som, ou de uma marca sem lance detectado: fica para o usuario conferir
            flags = (clip.signals or {}) if clip else {}
            if clip and clip.approval == "pending" and clip.status == "rendered" and clip.render_hash \
                    and not flags.get("sem_som") and not flags.get("sem_lance"):
                clip.approval = "approved"
                db.flush()
                autopilot_schedule(db, clip)


# ----------------------------------------------------------------------------- reflexo de falhas
def _failure_hook(ctx: JobContext, status: str, message: str, needs_action: bool) -> None:
    vid = ctx.payload.get("video_id")
    cid = ctx.payload.get("clip_id")
    mark_video: int | None = None  # vídeo de momento marcado que falhou (C7)
    mark_kept: int | None = None  # render cancelado de um corte de momento: o corte existe, só não renderizou (M3)
    mark_gone: int | None = None  # render cancelado porque o corte do momento foi excluído (M3)
    with session_scope() as db:
        if ctx.type.startswith("video.") and vid:
            v = db.get(Video, int(vid))
            if v:
                v.status = "cancelled" if status == "cancelled" else "failed"
                # cancelamento atendido no meio de uma etapa chega sem mensagem: o aviso nao pode ficar vazio
                v.error = message or ("Processamento cancelado." if status == "cancelled" else "")
                mark_video = v.id
                if status == "failed":
                    notify(db, "action" if needs_action else "warning", f"Falha ao processar “{v.title}”", message,
                           f"/videos/{v.id}", f"video-failed:{v.id}")
        if ctx.type == "clip.render" and cid and status == "cancelled":
            from .models import Job

            job = db.get(Job, ctx.job_id)
            vid_of = job.video_id if job is not None else None
            if vid_of is not None:
                other = db.scalars(select(Job).where(Job.video_id == vid_of, Job.status.in_(("queued", "running")),
                                                     Job.id != ctx.job_id)).first()
                if other is None:  # nada mais do vídeo na fila: a marca não fica "extracted" para sempre
                    if db.scalars(select(Clip.id).where(Clip.video_id == vid_of).limit(1)).first() is not None:
                        mark_kept = vid_of
                    else:
                        mark_gone = vid_of
        if ctx.type == "clip.render" and cid:
            c = db.get(Clip, int(cid))
            if c:
                c.status = "failed" if status == "failed" else (
                    "rendered" if c.output_path and Path(c.output_path).exists() else "candidate")
                c.error = message if status == "failed" else ""
                if status == "failed":
                    notify(db, "warning", f"Falha ao renderizar o corte “{c.title or c.id}”", message,
                           f"/clips/{c.id}", f"clip-failed:{c.id}")
                    mark_video = c.video_id
                v = db.get(Video, c.video_id)
                if v and v.status == "processing":
                    from .models import Job

                    other = db.scalars(select(Job).where(Job.video_id == v.id, Job.type == "clip.render",
                                                         Job.status.in_(("queued", "running")),
                                                         Job.id != ctx.job_id)).first()
                    if other is None:
                        v.status, v.stage, v.progress = "ready", "done", 1.0
    if mark_kept is not None or mark_gone is not None:
        from .live import mark_video_result

        if mark_kept is not None:
            mark_video_result(mark_kept, ok=True)  # o corte do momento está na lista; pode renderizar depois
        else:
            mark_video_result(mark_gone, ok=False, cancelled=True)
    if mark_video is not None:
        from .live import mark_video_result

        # so depois de gravar o desfecho do video: a marca falha e a parte dona seleciona de novo com o momento
        # forcado (um cancelamento pedido pelo usuario nao refaz nada)
        mark_video_result(mark_video, ok=False, reselect=status == "failed",
                          error=message or ("Processamento cancelado." if status == "cancelled" else ""))


FAILURE_HOOKS.append(_failure_hook)
