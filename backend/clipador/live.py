"""Gravação de live pelo programa: trechos sobrepostos viram vídeos no pipeline enquanto a live roda.

Fluxo (o Electron grava numa janela oculta, desktop/src/recorder.js; o backend organiza). O contrato entre as
partes está em docs/gravacao-contrato-v2.md.
- O programa grava a tela/janela escolhida + o som do computador em trechos de `segment_seconds`, cada um
  continuando por mais `overlap_seconds` depois que o seguinte começa. Assim todo momento de até ~1 min cabe
  inteiro em algum trecho, mesmo caindo na divisa.
- Cada trecho fechado vira um vídeo do projeto e passa pelo pipeline normal (transcrição, análise, seleção,
  render). Para não repetir cortes, cada trecho só fica com os momentos cujo centro cai na parte "dele".
- A tecla de marcar momento grava o instante; ~25 s depois o Clipador recorta [instante - antes, instante + depois]
  (60/20 s por padrão, ajustável por marca) do trecho em gravação e manda esse pedaço para o pipeline com o
  momento como candidato forçado. Marcas do chat ao vivo entram como sugestões: só viram corte se aceitas.
- O programa dá sinal a cada 5 s (heartbeat). Se o backend reiniciar no meio da live, a sessão fica "orphan" e
  volta a "recording" no primeiro sinal; só sem sinal por mais de 1 min ela vira "interrupted".

Nada é baixado de plataforma nenhuma: é o que está na tela deste computador.
"""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

from sqlalchemy import func, select

from . import storage
from .config import get_settings
from .db import session_scope, utcnow
from .jobs.queue import (ACTIVE, FAILURE_HOOKS, JobContext, PermanentError, RetryLater, enqueue, handler,
                         request_cancel)
from .media.ffmpeg import Cancelled, encoder_args, probe, run_ffmpeg
from .models import Clip, Job, LiveSession, Setting, Video

log = logging.getLogger(__name__)

MARK_BEFORE = 60.0  # o recorte do momento marcado começa 1 min antes da tecla (padrão; cada marca pode mudar)
MARK_AFTER = 20.0  # e vai até 20 s depois (a reação continua)
BEFORE_LIMITS = (5.0, 300.0)
AFTER_LIMITS = (3.0, 120.0)
MERGE_MAX_SPAN = 300.0  # marcas juntadas nunca passam de 5 min de recorte
MARK_DELAY = 25.0  # espera os dados chegarem ao arquivo antes de recortar
MARK_RETRIES = 8
SEGMENT_MIN, SEGMENT_MAX = 120, 1800
FILE_RE = re.compile(r"^seg-\d{4}\.(mp4|webm|mkv)$")
MEDIA_EXT = (".mkv", ".mp4", ".webm")

LIVE_ACTIVE = ("recording", "orphan")  # o programa ainda pode estar gravando
ORPHAN_GRACE = 60.0  # sem sinal por mais que isto depois de um reinício do backend: a gravação foi interrompida
RESUME_HOURS = 12.0  # uma gravação parada há menos que isto ainda pode ser continuada
RAW_SETTLE = 10.0  # o bruto só é apagado depois de parado (tamanho e data) por este tempo
PRIO_MARK, PRIO_SEGMENT = 10, 50  # prioridade na fila: marca antes de parte, parte antes do resto (100)

MARK_SOURCES = ("key", "panel", "tray", "chat")
MARK_STATES = ("suggested", "waiting", "extracted", "clip_ready", "failed", "cancelled", "dismissed")
LABEL_MAX = 80
CHANNEL_RE = re.compile(r"^[a-z0-9_]{2,25}$")  # login da Twitch


class LiveConflict(Exception):
    """Pedido que não cabe no estado atual da gravação (vira 409 na API)."""


class MarkNotFound(Exception):
    """Momento inexistente nesta gravação (vira 404 na API)."""


# ----------------------------------------------------------------------------- pontos de extensão
# O chat ao vivo (backend/clipador/livechat/) se registra aqui: começa quando a sessão começa a gravar e para
# quando ela termina. Cada função recebe o id da sessão.
SESSION_LISTENERS: dict[str, list[Callable[[int], None]]] = {"started": [], "ended": []}


def _notify_listeners(event: str, session_id: int) -> None:
    for fn in list(SESSION_LISTENERS.get(event) or []):
        try:
            fn(int(session_id))
        except Exception:  # noqa: BLE001  (o chat nunca derruba a gravação)
            log.exception("falha no ouvinte %s da gravação %s", event, session_id)


def on_session_started(session_id: int) -> None:
    """A sessão começou a gravar: criada, retomada ou de volta de "orphan" (o backend reiniciou e o programa deu
    sinal). Chamada sempre depois do commit, fora de transação. O chat ao vivo começa aqui."""
    _notify_listeners("started", session_id)


def on_session_ended(session_id: int) -> None:
    """A sessão parou: encerrada, interrompida ou excluída. Chamada depois do commit. O chat ao vivo para aqui."""
    _notify_listeners("ended", session_id)


# A parte virou vídeo (ou foi remontada de novo, mais longa): cada função recebe o vídeo (dentro da transação,
# antes do pipeline começar), o início da parte e a duração dela, em segundos da live. O chat ao vivo grava aqui
# a fatia dele no chat.json do vídeo.
PART_LISTENERS: list[Callable[[Video, float, float], None]] = []


def _notify_part(video: Video, start: float, duration: float) -> None:
    for fn in list(PART_LISTENERS):
        try:
            fn(video, float(start), float(duration))
        except Exception:  # noqa: BLE001  (o chat nunca derruba a parte)
            log.exception("falha ao juntar o chat à parte (vídeo %s)", video.id)


# ----------------------------------------------------------------------------- utilitários
def crop_filter(capture: dict | None) -> str:
    """Filtro do FFmpeg que recorta a area da live (dimensoes pares, exigidas pelo H.264); vazio sem area."""
    crop = (capture or {}).get("crop")
    if not crop:
        return ""
    return (f"crop=w=trunc(iw*{crop['w']}/2)*2:h=trunc(ih*{crop['h']}/2)*2:"
            f"x=trunc(iw*{crop['x']}/2)*2:y=trunc(ih*{crop['y']}/2)*2")


def session_dir(session_id: int) -> Path:
    return get_settings().data_dir / "lives" / str(int(session_id))


def clock(t: float) -> str:
    t = max(0, int(t))
    h, rest = divmod(t, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _lock(db, row: LiveSession | None = None) -> None:
    """Reserva a escrita no banco ANTES de ler as listas de trechos e marcas (BEGIN IMMEDIATE, L18).

    Trechos e marcas são listas JSON regravadas inteiras: sem a reserva, o pedido do programa e a tarefa da fila
    liam a mesma lista ao mesmo tempo e uma das gravações sumia. Se a transação já escreveu algo, a reserva já
    existe e nada muda. Com `row`, relê a sessão depois de reservar (o que estava na memória pode ser velho)."""
    db.flush()
    conn = db.connection()
    if conn.connection.dbapi_connection.in_transaction:
        return
    conn.exec_driver_sql("BEGIN IMMEDIATE")
    if row is not None:
        db.refresh(row)


def _touch(session: LiveSession) -> bool:
    """Sinal do programa (heartbeat, trecho ou marca). Uma sessão "orphan" volta a gravar; devolve se voltou."""
    session.last_seen_at = utcnow()
    if session.status == "orphan":
        session.status, session.ended_at = "recording", None
        return True
    return False


def session_videos(db, session_id: int, project_id: int | None = None) -> list[Video]:
    """Vídeos da biblioteca que vieram desta gravação (partes e momentos), em ordem de criação.

    O filtro pelo id da sessão é feito no banco: o projeto pode ter dezenas de lives antigas."""
    q = select(Video).where(Video.source_type == "live",
                            func.json_extract(Video.summary, "$.live.session_id") == int(session_id))
    if project_id is not None:
        q = q.where(Video.project_id == project_id)
    return list(db.scalars(q.order_by(Video.id)).all())


LAST_ID_KEY = "live.last_session_id"


def reserve_session_id(db) -> int:
    """Id da gravação nova, que nunca repete o de uma excluída (M1).

    O SQLite reaproveita o maior id apagado quando a tabela não tem AUTOINCREMENT (bancos antigos). Um id repetido
    misturaria a gravação nova com os vídeos, as tarefas e a pasta da excluída. Por isso o próximo id passa de tudo
    o que já usou um: o maior id da tabela, o último reservado, os vídeos que vieram de gravações e as pastas."""
    _lock(db)
    used = [int(db.scalar(select(func.max(LiveSession.id))) or 0)]
    saved = db.get(Setting, LAST_ID_KEY)
    if saved is not None:
        try:
            used.append(int(saved.value or 0))
        except (TypeError, ValueError):
            pass
    for summary in db.scalars(select(Video.summary).where(Video.source_type == "live")).all():
        lv = (summary or {}).get("live") or {}
        for key in ("session_id", "deleted_session"):
            try:
                used.append(int(lv.get(key) or 0))
            except (TypeError, ValueError):
                pass
    try:
        used += [int(p.name) for p in (get_settings().data_dir / "lives").iterdir() if p.name.isdigit()]
    except OSError:
        pass
    new_id = max(used) + 1
    db.merge(Setting(key=LAST_ID_KEY, value=new_id))
    return new_id


def forget_session(db, session: LiveSession) -> list[Job]:
    """Exclusão da gravação (M1): os vídeos e cortes ficam na biblioteca, mas deixam de apontar para ela.

    Cada vídeo guarda o id antigo em `deleted_session` (o id nunca volta a ser usado). Partes de sessões antigas,
    que moravam na pasta da gravação, vão para a pasta do vídeo antes de a pasta ser apagada. Devolve as tarefas
    da gravação ainda na fila ou rodando, para cancelar depois do commit."""
    folder = session_dir(session.id).resolve()
    for v in session_videos(db, session.id):
        summary = dict(v.summary or {})
        lv = dict(summary.get("live") or {})
        lv["deleted_session"], lv["session_id"] = session.id, 0
        summary["live"] = lv
        v.summary = summary
        src = Path(v.path) if v.path else None
        if src is not None and src.is_file() and src.resolve().parent == folder:
            target = storage.video_dir(v.id) / src.name
            try:
                shutil.move(str(src), target)
                v.path = str(target)
            except OSError:
                log.info("parte %s em uso; fica na pasta da gravação excluída", src.name)
    jobs = db.scalars(select(Job).where(Job.status.in_(ACTIVE), Job.type.like("live.%"))).all()
    return [j for j in jobs if int((j.payload or {}).get("session_id") or 0) == session.id]


def _too_old(session: LiveSession) -> bool:
    ref = session.ended_at or session.last_seen_at or session.started_at or utcnow()
    return utcnow() - ref > timedelta(hours=RESUME_HOURS)


def _clamp(value, default: float, limits: tuple[float, float]) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(v):
        return default
    return round(min(limits[1], max(limits[0], v)), 2)


def _clean_label(label: str | None) -> str:
    return " ".join(str(label or "").split())[:LABEL_MAX]


def mark_status(m: dict) -> str:
    """Estado da marca; o "done" de sessões antigas é lido como "extracted"."""
    s = str(m.get("status") or "waiting")
    return "extracted" if s == "done" else s


def mark_times(m: dict) -> list[float]:
    """Instantes da marca: mais de um quando teclas próximas foram juntadas (C8)."""
    ts = [float(x) for x in (m.get("ts") or []) if x is not None]
    return sorted(ts) if ts else [float(m["t"])]


def mark_window(m: dict) -> tuple[float, float]:
    """Recorte da marca em segundos da live: [primeiro instante - antes, último instante + depois]."""
    ts = mark_times(m)
    before = _clamp(m.get("before"), MARK_BEFORE, BEFORE_LIMITS)
    after = _clamp(m.get("after"), MARK_AFTER, AFTER_LIMITS)
    return max(0.0, ts[0] - before), ts[-1] + after


def mark_out(m: dict) -> dict:
    """Marca no formato do contrato, com os padrões de sessões antigas preenchidos."""
    out = {"n": m.get("n"), "t": m.get("t"), "before": MARK_BEFORE, "after": MARK_AFTER, "label": "",
           "source": "key", "client_id": "", "score": None, "video_id": None, "error": "", "at": ""}
    out.update({k: v for k, v in m.items() if k != "merged_ids"})
    out["status"] = mark_status(m)
    return out


# ----------------------------------------------------------------------------- ciclo da sessão
_boot = time.monotonic()


def recover_interrupted() -> int:
    """Na partida do backend: as gravações que estavam "gravando" ficam "orphan" e nada é fechado.

    O programa continua gravando durante um reinício do backend; no primeiro sinal dele (heartbeat, trecho ou
    marca) a sessão volta a "recording". Uma tarefa "live.orphan_check", 1 min depois, interrompe só as que não
    deram sinal (e aí fecha os trechos abertos: o .mkv de um trecho aberto continua legível até onde chegou)."""
    global _boot
    _boot = time.monotonic()
    with session_scope() as db:
        rows = db.scalars(select(LiveSession).where(LiveSession.status.in_(LIVE_ACTIVE))).all()
        for row in rows:
            row.status = "orphan"
        if rows:
            db.flush()
            enqueue(db, "live.orphan_check", {}, dedupe_key="live.orphan_check",
                    run_after=utcnow() + timedelta(seconds=ORPHAN_GRACE))
        return len(rows)


@handler("live.orphan_check", lane="light", max_attempts=3)
def orphan_check(ctx: JobContext) -> None:
    """Sessões "orphan" sem sinal do programa há mais de 1 min viram "interrupted" (e os trechos seguem)."""
    wait = ORPHAN_GRACE - (time.monotonic() - _boot)
    if wait > 1:  # tarefa de uma execução anterior: o programa ainda não teve tempo de dar sinal
        raise RetryLater("Esperando o programa de gravação dar sinal", int(wait) + 1)
    ended: list[int] = []
    with session_scope() as db:
        _lock(db)
        cutoff = utcnow() - timedelta(seconds=ORPHAN_GRACE)
        for row in db.scalars(select(LiveSession).where(LiveSession.status == "orphan")).all():
            if row.last_seen_at is not None and row.last_seen_at > cutoff:
                continue
            row.status, row.ended_at = "interrupted", row.last_seen_at or utcnow()
            close_open_segments(db, row)
            ended.append(row.id)
    for sid in ended:
        on_session_ended(sid)


def interrupt_others(db, keep_id: int | None = None) -> list[int]:
    """Só uma gravação por vez: as outras que ainda gravam viram "interrupted". Devolve os ids (para avisar os
    ouvintes depois do commit)."""
    ended = []
    for row in db.scalars(select(LiveSession).where(LiveSession.status.in_(LIVE_ACTIVE))).all():
        if row.id != keep_id:
            row.status, row.ended_at = "interrupted", utcnow()
            close_open_segments(db, row)
            ended.append(row.id)
    return ended


def heartbeat(db, session: LiveSession, elapsed: float) -> str:
    """Sinal do programa a cada ~5 s. Guarda o último sinal e a hora do instante 0 da gravação (clock_anchor)."""
    _lock(db, session)
    if session.status not in LIVE_ACTIVE:
        if _too_old(session):
            raise LiveConflict("Esta gravação terminou há mais de 12 h.")
        return session.status  # parada há pouco: o programa decide se continua (POST /resume)
    _touch(session)
    elapsed = max(0.0, float(elapsed))
    anchor = utcnow() - timedelta(seconds=elapsed)
    if session.clock_anchor is None or anchor < session.clock_anchor:
        session.clock_anchor = anchor  # a menor estimativa é a de menor atraso do pedido
    session.elapsed = max(float(session.elapsed or 0), elapsed)
    return session.status


def resume(db, session: LiveSession) -> tuple[dict, list[int]]:
    """Continua uma gravação "interrupted"/"orphan" das últimas 12 h na mesma sessão.

    Os trechos que ficaram abertos são da execução anterior do programa (que caiu): fecham e seguem para o
    pipeline. Devolve o próximo índice de trecho e o relógio da sessão para o trecho novo, mais os ids de outras
    gravações interrompidas por esta."""
    _lock(db, session)
    if session.status == "stopped":
        raise LiveConflict("Esta gravação foi encerrada. Comece uma nova.")
    if session.status == "interrupted" and _too_old(session):
        raise LiveConflict("Esta gravação parou há mais de 12 h. Comece uma nova.")
    ended = interrupt_others(db, keep_id=session.id)
    if session.status != "recording":
        close_open_segments(db, session)
    now = utcnow()
    offset = float(session.elapsed or 0)
    if session.clock_anchor is not None:
        offset = max(offset, (now - session.clock_anchor).total_seconds())  # o buraco fica no relógio da live
    session.status, session.ended_at = "recording", None
    _touch(session)
    next_index = max((int(s["index"]) for s in (session.segments or [])), default=-1) + 1
    return {"status": "recording", "next_index": next_index, "offset": round(offset, 3)}, ended


# ----------------------------------------------------------------------------- trechos
def close_open_segments(db, session: LiveSession) -> int:
    """Fecha os trechos que ficaram abertos (gravação interrompida); o mais recente vira o último da live."""
    open_segs = sorted((s for s in (session.segments or []) if s.get("state") == "open"), key=lambda s: s["index"])
    last = max((s["index"] for s in (session.segments or []) if s.get("state") != "discarded"), default=-1)
    for seg in open_segs:
        register_segment(db, session, index=seg["index"], name=seg["file"], start=seg["start"], state="closed",
                         final=seg["index"] == last)
    return len(open_segs)


def seg_path(session_id: int, seg: dict) -> Path:
    """Arquivo de um trecho: o remontado (com duração e índice) quando já existe, senão o bruto da gravação.

    O remontado mora na pasta do vídeo da parte (C4); sessões antigas o deixavam na pasta da gravação."""
    folder = session_dir(session_id)
    fixed = seg.get("fixed")
    if fixed:
        if seg.get("video_id"):
            moved = get_settings().videos_dir / str(int(seg["video_id"])) / fixed
            if moved.is_file():
                return moved
        if (folder / fixed).is_file():
            return folder / fixed
    return folder / seg["file"]


def _segment_file(session: LiveSession, name: str) -> Path:
    if not FILE_RE.match(name or ""):
        raise ValueError("Nome de trecho inválido.")
    return session_dir(session.id) / name


def ownership(session: LiveSession, index: int, final: bool, start: float | None = None) -> tuple[float, float | None]:
    """Parte do trecho que é "dele" (segundos relativos ao início do trecho): o centro de cada corte decide.

    O primeiro trecho, e o primeiro depois de um buraco (gravação retomada), é dono desde o começo: não há
    vizinho anterior cobrindo a sobreposição."""
    half = session.overlap_seconds / 2.0
    own_from = 0.0 if index == 0 or _after_gap(session, index, start) else half
    own_to = None if final else session.segment_seconds + half
    return own_from, own_to


def _after_gap(session: LiveSession, index: int, start: float | None) -> bool:
    if start is None:
        return False
    prev = [s for s in (session.segments or []) if s["index"] < index and s.get("state") != "discarded"]
    if not prev:
        return True
    p = max(prev, key=lambda s: s["index"])
    dur = float(p.get("duration") or 0)
    return dur > 0 and p["start"] + dur <= float(start) + 1.0


def register_segment(db, session: LiveSession, *, index: int, name: str, start: float, state: str,
                     final: bool = False, duration: float = 0.0, damaged: bool = False, seen: bool = False) -> bool:
    """Trecho aberto (só anota o arquivo) ou fechado (segue para "live.segment", que o remonta e o põe no
    pipeline). Devolve True quando um fechamento foi enfileirado agora.

    Um fechamento repetido com duração maior (o programa continuou gravando depois que o backend fechou o trecho
    por conta própria) é aceito e remonta a parte de novo. O arquivo gravado pelo programa não traz duração nem
    índice (o MediaRecorder escreve enquanto grava), por isso o trecho fechado é remontado antes de virar vídeo."""
    _segment_file(session, name)  # valida o nome
    _lock(db, session)
    if seen:
        _touch(session)
    segs = [dict(s) for s in (session.segments or [])]
    seg = next((s for s in segs if s["index"] == index), None)
    if seg is None:
        seg = {"index": index, "file": name, "start": round(float(start), 3), "state": "open", "duration": 0.0,
               "video_id": None}
        segs.append(seg)
    prev_state, prev_duration = seg.get("state"), float(seg.get("duration") or 0)
    seg.update(file=name, start=round(float(start), 3))
    if duration > 0 and (prev_state == "open" or duration > prev_duration):
        seg["duration"] = round(float(duration), 2)
    if damaged:
        seg["damaged"] = True  # o programa perdeu um pedaço da gravação deste trecho
    if state == "discarded" and prev_state == "open":
        # sobra de poucos segundos de um trecho que começou junto com o fim da live: o anterior cobre o mesmo
        # tempo e vira o último
        seg["state"] = "discarded"
        try:
            (session_dir(session.id) / name).unlink(missing_ok=True)
        except OSError:
            log.info("sobra %s ainda em uso; fica até apagar a gravação", name)
    queue = state == "closed" and prev_state == "open"
    replace = (state == "closed" and prev_state in ("processing", "closed") and not seg.get("skipped")
               and duration > prev_duration + 1.0)
    if queue:
        seg["state"], seg["final"] = "processing", bool(final)
    elif replace:
        # vale o que o programa diz agora: um trecho fechado pelo backend (orphan_check) como o último da live
        # deixa de ser o último quando o programa, que continuou gravando, manda o fechamento de verdade (M8)
        seg["state"], seg["final"] = "processing", bool(final)
    segs.sort(key=lambda s: s["index"])
    session.segments = segs
    session.elapsed = max(float(session.elapsed or 0), seg["start"] + float(seg.get("duration") or 0))
    if queue or replace:
        db.flush()
        payload = {"session_id": session.id, "index": index}
        if replace:
            payload["replace"] = True
        enqueue(db, "live.segment", payload, priority=PRIO_SEGMENT,
                dedupe_key=f"live.segment:{session.id}:{index}" + (":r" if replace else ""))
    return queue or replace


def _update_session(session_id: int, fn: Callable[[LiveSession], None]) -> bool:
    """Muda a sessão com a escrita reservada (L18). Devolve False se ela não existe mais."""
    with session_scope() as db:
        _lock(db)
        row = db.get(LiveSession, session_id)
        if row is None:
            return False
        fn(row)
        return True


def _set_segment(session_id: int, index: int, **values) -> None:
    def apply(row: LiveSession) -> None:
        segs = [dict(s) for s in (row.segments or [])]
        for s in segs:
            if s["index"] == index:
                s.update(values)
                row.elapsed = max(float(row.elapsed or 0), s["start"] + float(s.get("duration") or 0))
        row.segments = segs

    _update_session(session_id, apply)


def _remux(src: Path, out: Path, capture: dict, ctx: JobContext) -> str:
    """Remonta o trecho (ganha duração e índice); com área da live, recorta. Devolve o erro ou ""."""
    crop = crop_filter(capture)
    if crop:
        # area da live: recorta e deixa a taxa de quadros constante (a captura da tela e variavel)
        fps = int(capture.get("fps") or 30)
        video_args = ["-vf", f"{crop},fps={fps}", *encoder_args(fps, "final")]
    else:
        video_args = ["-c:v", "copy"]  # so remonta: ganha duracao e indice sem recodificar
    tmp = out.with_name(out.stem + ".tmp.mkv")
    try:
        run_ffmpeg(["-fflags", "+genpts", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", *video_args,
                    "-c:a", "copy", "-f", "matroska", str(tmp)], is_cancelled=ctx.is_cancelled, timeout=3600)
        tmp.replace(out)
    except Cancelled:
        tmp.unlink(missing_ok=True)
        ctx.check_cancel()
        raise
    except Exception as exc:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        return f"Trecho ilegível: {getattr(exc, 'summary', exc)}"
    return ""


def _drop_raw(session_id: int, raw: Path, size_before: int) -> None:
    """Apaga o bruto só se ele parou de crescer: o programa pode ainda estar escrevendo nele (C1). Ainda recente,
    uma tarefa confere de novo daqui a pouco."""
    try:
        st = raw.stat()
    except OSError:
        return
    if st.st_size != size_before:
        log.info("trecho bruto %s ainda cresce; fica até apagar a gravação", raw.name)
        return
    if time.time() - st.st_mtime <= RAW_SETTLE:
        with session_scope() as db:
            enqueue(db, "live.raw_cleanup", {"session_id": session_id, "file": raw.name, "size": size_before},
                    dedupe_key=f"live.raw_cleanup:{session_id}:{raw.name}",
                    run_after=utcnow() + timedelta(seconds=RAW_SETTLE + 2))
        return
    try:
        raw.unlink()  # o remontado tem o mesmo conteúdo; um recorte de momento pode estar lendo o bruto
    except OSError:
        log.info("trecho bruto %s ainda em uso; fica até apagar a gravação", raw.name)


@handler("live.raw_cleanup", lane="light", max_attempts=2)
def raw_cleanup(ctx: JobContext) -> None:
    name = str(ctx.payload.get("file") or "")
    if not FILE_RE.match(name):
        return
    raw = session_dir(int(ctx.payload["session_id"])) / name
    try:
        st = raw.stat()
    except OSError:
        return
    if st.st_size == int(ctx.payload.get("size") or -1) and time.time() - st.st_mtime > RAW_SETTLE:
        try:
            raw.unlink()
        except OSError:
            log.info("trecho bruto %s ainda em uso; fica até apagar a gravação", name)


def _segment_video(db, session_id: int, project_id: int, index: int, started_at=None) -> Video | None:
    """Vídeo já criado para esta parte (uma tentativa anterior caiu antes de anotar no trecho).

    Só vale um vídeo criado depois do início desta gravação: nunca o de outra sessão com o mesmo id (M1)."""
    for v in session_videos(db, session_id, project_id):
        lv = (v.summary or {}).get("live") or {}
        if lv.get("kind") != "segment" or int(lv.get("index", -1)) != index:
            continue
        if started_at is not None and v.created_at is not None and v.created_at < started_at - timedelta(minutes=1):
            continue
        return v
    return None


@handler("live.segment", lane="light", max_attempts=3)
def finalize_segment(ctx: JobContext) -> None:
    """Trecho fechado: remonta sem recodificar (ganha duração e índice), confere e manda para o pipeline.

    A parte remontada mora na pasta do vídeo (C4): apagar a gravação bruta não apaga a fonte dos cortes."""
    sid, index = int(ctx.payload["session_id"]), int(ctx.payload["index"])
    replace = bool(ctx.payload.get("replace"))
    with session_scope() as db:
        row = db.get(LiveSession, sid)
        if row is None:
            raise PermanentError("Gravação não encontrada.")
        seg = next((dict(s) for s in (row.segments or []) if s["index"] == index), None)
        if seg is None or seg.get("skipped") or (seg.get("video_id") and not replace):
            if seg is not None and seg.get("state") == "processing":
                _set_segment(sid, index, state="closed")
            return
        own_from, own_to = ownership(row, index, bool(seg.get("final")), seg["start"])
        title, project_id, capture = row.title, row.project_id, dict(row.capture or {})
        started_at = row.started_at
    folder = session_dir(sid)
    raw = folder / seg["file"]
    if seg.get("video_id"):
        _refinalize(ctx, sid, index, seg, raw, capture, (own_from, own_to))
        return
    if replace:
        with session_scope() as db:  # o fechamento anterior ainda está remontando: espera ele terminar
            first = db.scalars(select(Job).where(Job.dedupe_key == f"live.segment:{sid}:{index}",
                                                 Job.status.in_(ACTIVE), Job.id != ctx.job_id)).first()
        if first is not None:
            raise RetryLater("Esperando o fechamento anterior do trecho", 10)
    out = folder / f"parte-{index + 1:04d}.mkv"
    src = raw
    if not raw.is_file() or raw.stat().st_size < 64 * 1024:
        if out.is_file():  # remontado numa tentativa anterior, que caiu depois de apagar o bruto
            src = out
        elif not seg.get("final") and float(seg.get("duration") or 0) < 5.0:
            # sobra de poucos segundos sem imagem (o gravador reabriu logo antes de uma queda ou reinicio): o
            # trecho seguinte, que se sobrepoe a este, cobre o mesmo tempo; nao e erro para o usuario
            _set_segment(sid, index, state="discarded")
            raw.unlink(missing_ok=True)
            return
        else:
            _set_segment(sid, index, state="closed", error="Trecho vazio ou curto demais; não foi processado.")
            return
    src_bytes = raw.stat().st_size if src == raw else 0
    if src != out:
        error = _remux(src, out, capture, ctx)
        if error:
            _set_segment(sid, index, state="closed", error=error)
            return
    try:
        info = storage.validate_video_file(out)
    except Exception as exc:  # noqa: BLE001
        _set_segment(sid, index, state="closed", error=f"Trecho ilegível: {exc}")
        return
    # sobra do fim da live que não é dona de nada: o trecho anterior já cobre este tempo (L19)
    own_end = info.duration if own_to is None else min(info.duration, own_to)
    if own_end <= own_from + 1.0:
        out.unlink(missing_ok=True)
        _set_segment(sid, index, state="closed", duration=round(info.duration, 2), skipped=True, error="",
                     note="Sobra curta: o trecho anterior já cobre este tempo.")
        if src == raw:
            _drop_raw(sid, raw, src_bytes)
        return

    from .pipeline import start_pipeline

    with session_scope() as db:
        video = _segment_video(db, sid, project_id, index, started_at)
        if video is None:
            video = Video(project_id=project_id, title=f"{title} · parte {index + 1}"[:300], source_type="live",
                          original_filename=out.name, rights_confirmed=True,
                          summary={"live": {"session_id": sid, "kind": "segment", "index": index,
                                            "offset": seg["start"], "own_from": own_from, "own_to": own_to}})
            db.add(video)
            db.flush()
        target = storage.video_dir(video.id) / out.name
        shutil.move(str(out), target)
        video.path, video.size_bytes = str(target), target.stat().st_size
        vid = video.id
        _notify_part(video, seg["start"], info.duration)
        start_pipeline(db, video)
    _set_segment(sid, index, state="closed", fixed=out.name, duration=round(info.duration, 2), video_id=vid,
                 error="", src_bytes=src_bytes)
    if src == raw:
        _drop_raw(sid, raw, src_bytes)


def _refinalize(ctx: JobContext, sid: int, index: int, seg: dict, raw: Path, capture: dict,
                own: tuple[float, float | None]) -> None:
    """A parte já virou vídeo, mas o programa mandou um fechamento com duração maior: remonta a partir do bruto
    (se ele cresceu) e reprocessa o mesmo vídeo. Cortes já renderizados ou aprovados ficam.

    A posse é recalculada (`own`): a parte fechada como a última da live pelo backend deixa de ser dona até o fim
    do arquivo quando o programa continuou gravando e abriu a seguinte (M8)."""
    vid = int(seg["video_id"])
    if not raw.is_file() or raw.stat().st_size <= int(seg.get("src_bytes") or 0):
        _set_segment(sid, index, state="closed")  # nada novo no bruto
        return
    with session_scope() as db:
        busy = db.scalars(select(Job).where(Job.video_id == vid, Job.status.in_(ACTIVE))).all()
        video = db.get(Video, vid)
        target = Path(video.path) if video is not None and video.path else None
    if target is None:
        _set_segment(sid, index, state="closed")
        return
    if busy:
        with session_scope() as db:
            for job in db.scalars(select(Job).where(Job.video_id == vid, Job.status.in_(ACTIVE))).all():
                request_cancel(db, job)
        raise RetryLater("Esperando o processamento anterior da parte parar", 15)
    src_bytes = raw.stat().st_size
    fresh = target.with_name(target.stem + ".nova.mkv")
    error = _remux(raw, fresh, capture, ctx)
    if error:
        log.info("parte %s da gravação %s não foi remontada de novo: %s", index + 1, sid, error)
        _set_segment(sid, index, state="closed")
        return
    try:
        info = storage.validate_video_file(fresh)
        os.replace(fresh, target)
    except PermissionError as exc:
        fresh.unlink(missing_ok=True)
        raise RetryLater("A parte ainda está aberta em outra tarefa", 15) from exc
    except Exception as exc:  # noqa: BLE001
        fresh.unlink(missing_ok=True)
        log.info("parte %s da gravação %s ilegível ao remontar de novo: %s", index + 1, sid, exc)
        _set_segment(sid, index, state="closed")
        return
    vdir = target.parent
    for name in ("transcript.json", "signals.npz", "poster.jpg"):  # feitos com a parte curta
        (vdir / name).unlink(missing_ok=True)

    from .pipeline import start_pipeline

    with session_scope() as db:
        video = db.get(Video, vid)
        if video is not None:
            video.size_bytes, video.duration = target.stat().st_size, info.duration
            summary = dict(video.summary or {})
            summary["live"] = {**(summary.get("live") or {}), "own_from": own[0], "own_to": own[1]}
            video.summary = summary
            _notify_part(video, seg["start"], info.duration)
            start_pipeline(db, video)
    _set_segment(sid, index, state="closed", duration=round(info.duration, 2), src_bytes=src_bytes, error="")
    _drop_raw(sid, raw, src_bytes)


# ----------------------------------------------------------------------------- marcas
def _queue_mark(db, session_id: int, n: int, *, attempt: int = 0, delay: float = MARK_DELAY, tag: str = "") -> None:
    enqueue(db, "live.mark", {"session_id": session_id, "n": n, "try": attempt}, priority=PRIO_MARK,
            dedupe_key=f"live.mark:{session_id}:{n}:{attempt}{tag}",
            run_after=utcnow() + timedelta(seconds=max(0.0, delay)))


def _mark_jobs(db, session_id: int, n: int) -> list[Job]:
    return db.scalars(select(Job).where(Job.type == "live.mark", Job.status.in_(ACTIVE),
                                        Job.dedupe_key.like(f"live.mark:{session_id}:{n}:%"))).all()


def add_mark(db, session: LiveSession, t: float, *, before: float | None = None, after: float | None = None,
             label: str = "", source: str = "key", client_id: str = "", status: str = "waiting",
             score: float | None = None, seen: bool = False) -> dict:
    """Marca um momento. Devolve {mark, merged, duplicate}.

    - `client_id` torna o pedido idempotente: o programa reenvia a marca do diário local com o mesmo id.
    - Tecla a menos de 1 min de uma marca ainda esperando o recorte estende a anterior (um vídeo e um corte para
      o mesmo lance, C8) e adia a extração.
    - `status="suggested"` (o chat ao vivo): só uma sugestão; não recorta nada até ser aceita."""
    _lock(db, session)
    marks = [dict(m) for m in (session.marks or [])]
    client_id = str(client_id or "").strip()[:64]
    if client_id:
        hit = next((m for m in marks if m.get("client_id") == client_id
                    or client_id in (m.get("merged_ids") or [])), None)
        if hit is not None:
            if seen:
                _touch(session)
            # reenvio de uma tecla que tinha sido juntada a outra marca: a resposta continua dizendo "juntada",
            # para o programa não contar um momento a mais nem deixar desfazer (e apagar) a marca anterior (M4)
            merged = client_id in (hit.get("merged_ids") or [])
            return {"mark": mark_out(hit), "merged": merged, "duplicate": True}
    if session.status not in LIVE_ACTIVE:
        raise LiveConflict("Esta gravação já terminou.")
    if seen:
        _touch(session)
    t = round(max(0.0, float(t)), 2)
    before = _clamp(before, MARK_BEFORE, BEFORE_LIMITS)
    after = _clamp(after, MARK_AFTER, AFTER_LIMITS)
    label = _clean_label(label)
    source = source if source in MARK_SOURCES else "key"
    status = "suggested" if status == "suggested" else "waiting"
    session.elapsed = max(float(session.elapsed or 0), t)

    if status == "waiting":
        for prev in reversed(marks):
            if mark_status(prev) != "waiting":
                continue
            ts = mark_times(prev)
            if min(abs(t - x) for x in ts) >= MARK_BEFORE:
                continue
            new_ts = sorted({*ts, t})
            b = max(_clamp(prev.get("before"), MARK_BEFORE, BEFORE_LIMITS), before)
            a = max(_clamp(prev.get("after"), MARK_AFTER, AFTER_LIMITS), after)
            if (new_ts[-1] + a) - (new_ts[0] - b) > MERGE_MAX_SPAN:
                continue  # juntar daria um recorte longo demais: vira outra marca
            prev.update(ts=new_ts, t=new_ts[0], before=b, after=a, rev=int(prev.get("rev") or 0) + 1)
            if label and not prev.get("label"):
                prev["label"] = label
            if client_id:
                prev["merged_ids"] = [*(prev.get("merged_ids") or []), client_id]
            session.marks = marks
            db.flush()
            # adia o recorte: os dados do fim da janela nova ainda vão chegar ao arquivo
            later = utcnow() + timedelta(seconds=MARK_DELAY)
            for job in _mark_jobs(db, session.id, int(prev["n"])):
                if job.status == "queued" and job.run_after < later:
                    job.run_after = later
            return {"mark": mark_out(prev), "merged": True, "duplicate": False}

    n = max((int(m.get("n") or 0) for m in marks), default=0) + 1
    mark = {"n": n, "t": t, "before": before, "after": after, "label": label, "source": source,
            "client_id": client_id, "status": status,
            "score": None if score is None else round(float(score), 3), "video_id": None, "error": "",
            "at": utcnow().isoformat() + "Z"}
    marks.append(mark)
    session.marks = marks
    db.flush()
    if status == "waiting":
        _queue_mark(db, session.id, n)
    return {"mark": mark_out(mark), "merged": False, "duplicate": False}


def _find_mark(session: LiveSession, n: int) -> tuple[list[dict], dict]:
    marks = [dict(m) for m in (session.marks or [])]
    m = next((m for m in marks if int(m.get("n") or 0) == int(n)), None)
    if m is None:
        raise MarkNotFound("Momento não encontrado.")
    return marks, m


def update_mark(db, session: LiveSession, n: int, *, label: str | None = None, before: float | None = None,
                after: float | None = None) -> dict:
    """Muda o rótulo (sempre) e o pré/pós (só antes do recorte: "waiting" ou "suggested")."""
    _lock(db, session)
    marks, m = _find_mark(session, n)
    if (before is not None or after is not None) and mark_status(m) not in ("waiting", "suggested"):
        if mark_status(m) in ("cancelled", "dismissed"):
            raise LiveConflict("Este momento foi desfeito; não há recorte para ajustar. Marque o momento de novo.")
        raise LiveConflict("O recorte deste momento já foi feito; só o rótulo pode mudar.")
    if before is not None:
        m["before"] = _clamp(before, MARK_BEFORE, BEFORE_LIMITS)
    if after is not None:
        m["after"] = _clamp(after, MARK_AFTER, AFTER_LIMITS)
    if before is not None or after is not None:
        m["rev"] = int(m.get("rev") or 0) + 1  # um recorte em andamento com a janela velha é refeito
    if label is not None:
        m["label"] = _clean_label(label)
        if m.get("video_id"):
            v = db.get(Video, int(m["video_id"]))
            if v is not None:  # a seleção do vídeo da marca usa o rótulo como dica de título e gancho
                summary = dict(v.summary or {})
                summary["live"] = {**(summary.get("live") or {}), "label": m["label"]}
                v.summary = summary
    session.marks = marks
    return mark_out(m)


def cancel_mark(db, session: LiveSession, n: int) -> dict:
    """Desfaz a marca: cancela o recorte pendente. Se já virou vídeo, o vídeo fica."""
    _lock(db, session)
    marks, m = _find_mark(session, n)
    if mark_status(m) in ("cancelled", "dismissed"):
        return mark_out(m)
    m["status"] = "cancelled"
    session.marks = marks
    db.flush()
    for job in _mark_jobs(db, session.id, int(n)):
        request_cancel(db, job)  # grava a sessão junto (commit)
    return mark_out(m)


def accept_suggestion(db, session: LiveSession, n: int) -> dict:
    """Sugestão do chat aceita: vira marca comum e o recorte é enfileirado."""
    _lock(db, session)
    marks, m = _find_mark(session, n)
    if mark_status(m) != "suggested":
        raise LiveConflict("Este momento não é uma sugestão pendente.")
    m["status"] = "waiting"
    session.marks = marks
    db.flush()
    _, b = mark_window(m)
    ready = float(session.elapsed or 0) >= b + 5.0 or session.status not in LIVE_ACTIVE
    _queue_mark(db, session.id, int(n), delay=0.0 if ready else MARK_DELAY)
    return mark_out(m)


def dismiss_suggestion(db, session: LiveSession, n: int) -> dict:
    _lock(db, session)
    marks, m = _find_mark(session, n)
    if mark_status(m) != "suggested":
        raise LiveConflict("Este momento não é uma sugestão pendente.")
    m["status"] = "dismissed"
    session.marks = marks
    return mark_out(m)


def _update_mark(session_id: int, n: int, fn: Callable[[dict], bool]) -> dict | None:
    """Muda uma marca com a escrita reservada. `fn` devolve se mudou; devolve a marca depois (ou None)."""
    result: dict = {}

    def apply(row: LiveSession) -> None:
        marks = [dict(m) for m in (row.marks or [])]
        for m in marks:
            if int(m.get("n") or 0) == int(n):
                if fn(m):
                    row.marks = marks
                    result.update(m)
                return

    _update_session(session_id, apply)
    return result or None


def _set_mark(session_id: int, n: int, **values) -> None:
    def apply(m: dict) -> bool:
        m.update(values)
        return True

    _update_mark(session_id, n, apply)


def _fail_waiting(error: str) -> Callable[[dict], bool]:
    """Marca ainda esperando o recorte passa a "failed" (uma desfeita no meio do caminho continua desfeita)."""
    def apply(m: dict) -> bool:
        if mark_status(m) != "waiting":
            return False
        m.update(status="failed", error=error)
        return True

    return apply


def _pick_segment(segs: list[dict], a: float, b: float, t: float | None = None) -> dict | None:
    """O trecho de onde sai o recorte [a, b] do momento `t`.

    Primeiro, o mais recente que cobre o recorte inteiro (um aberto cobre até onde a gravação chegar). Senão, entre
    os que contêm o instante marcado, o que cobre a maior parte do recorte: nunca um trecho que começa depois do
    lance (o recorte perderia justamente o momento marcado). Só "open" conta como aberto (L17)."""
    # descartado, com erro ou "sobra" pulada (o arquivo dela já foi apagado) nunca é fonte de recorte
    segs = [s for s in segs if s.get("state") != "discarded" and not s.get("error") and not s.get("skipped")]

    def end(s: dict) -> float:
        return float("inf") if s.get("state") == "open" else s["start"] + float(s.get("duration") or 0)

    fits = [s for s in segs if s["start"] <= a + 0.5 and end(s) >= b - 1.0]
    if fits:
        return max(fits, key=lambda s: s["start"])
    t = (a + b) / 2 if t is None else t
    holding = [s for s in segs if s["start"] <= t + 0.5 and end(s) > t]
    if holding:
        return max(holding, key=lambda s: (min(end(s), b) - max(s["start"], a), s["start"]))
    # O instante caiu num buraco da gravação (marca feita enquanto a captura reconectava): o lance de antes da
    # queda está no trecho que terminou antes dele. Usa o que mais cobre o "antes", se tiver ao menos 5 s dele.
    before = [s for s in segs if s["start"] <= t and a < end(s) <= t]
    best = max(before, key=lambda s: (min(end(s), t) - max(s["start"], a), s["start"]), default=None)
    if best is None or min(end(best), t) - max(best["start"], a) < 5.0:
        return None
    return best


@handler("live.mark", lane="light", max_attempts=2)
def extract_mark(ctx: JobContext) -> None:
    sid, n, attempt = int(ctx.payload["session_id"]), int(ctx.payload["n"]), int(ctx.payload.get("try", 0))
    with session_scope() as db:
        row = db.get(LiveSession, sid)
        if row is None:
            raise PermanentError("Gravação não encontrada.")
        mark = next((dict(m) for m in (row.marks or []) if int(m.get("n") or 0) == n), None)
        if mark is None or mark_status(mark) != "waiting":
            return  # já recortada, desfeita ou só sugerida
        segs = [dict(s) for s in (row.segments or [])]
        title, project_id, recording = row.title, row.project_id, row.status in LIVE_ACTIVE
        capture = dict(row.capture or {})
    rev = int(mark.get("rev") or 0)
    ts = mark_times(mark)
    a, b = mark_window(mark)
    seg = _pick_segment(segs, a, b, ts[0])
    if seg is None:
        _update_mark(sid, n, _fail_waiting("Nenhum trecho gravado cobre este momento."))
        return
    src = seg_path(sid, seg)
    if not src.is_file():
        _update_mark(sid, n, _fail_waiting("A parte gravada com este momento foi excluída antes do recorte."))
        return
    a = max(a, seg["start"])
    seg_end = seg["start"] + float(seg.get("duration") or 0)
    if seg.get("state") != "open" and seg_end <= ts[0]:
        b = seg_end  # marca feita durante uma queda da captura: o corte vai até onde a gravação chegou
    out = session_dir(sid) / f"marca-{n:03d}.mp4"
    # a parte ja remontada ja vem recortada; a bruta (ainda aberta) recebe aqui o mesmo recorte
    crop = "" if seg.get("fixed") and src.name == seg.get("fixed") else crop_filter(capture)
    vf = ["-vf", crop] if crop else []
    try:
        run_ffmpeg(["-ss", f"{a - seg['start']:.3f}", "-i", str(src), "-t", f"{b - a:.3f}",
                    "-map", "0:v:0", "-map", "0:a:0?", *vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
                   duration=b - a, is_cancelled=ctx.is_cancelled, timeout=600)
        got = probe(out).duration
    except Cancelled:
        out.unlink(missing_ok=True)
        ctx.check_cancel()
        raise
    except Exception as exc:  # noqa: BLE001
        got, error = 0.0, str(exc)
    else:
        error = ""
    with session_scope() as db:
        row = db.get(LiveSession, sid)
        now = next((dict(m) for m in ((row.marks if row else None) or []) if int(m.get("n") or 0) == n), None)
    if now is None or mark_status(now) != "waiting":
        out.unlink(missing_ok=True)  # desfeita enquanto recortava
        return
    if int(now.get("rev") or 0) != rev:
        out.unlink(missing_ok=True)  # juntada a outra tecla ou pré/pós mudou: recorta de novo com a janela nova
        with session_scope() as db:
            _queue_mark(db, sid, n, attempt=attempt, delay=5.0, tag=f"r{now.get('rev')}")
        return
    # o trecho ainda está sendo gravado e os dados do fim do recorte não chegaram: tenta de novo daqui a pouco
    if got < (b - a) - 4.0 and attempt < MARK_RETRIES and (seg.get("state") == "open" or recording):
        out.unlink(missing_ok=True)
        with session_scope() as db:
            _queue_mark(db, sid, n, attempt=attempt + 1, delay=10.0)
        return
    if got < 3.0:
        out.unlink(missing_ok=True)
        _set_mark(sid, n, status="failed", error=error or "O trecho gravado não tinha este momento.")
        return

    from .pipeline import start_pipeline

    # Conferência final e criação do vídeo na MESMA transação, com a escrita reservada (M6): uma tecla que chega
    # agora ou é juntada antes (o rev muda e o recorte é refeito) ou já encontra a marca "extracted" e vira outra
    # marca. Antes, a junção podia cair entre a conferência e o "extracted" e o lance novo ficava fora do corte.
    with session_scope() as db:
        row = db.get(LiveSession, sid)
        if row is not None:
            _lock(db, row)
        marks = [dict(m) for m in ((row.marks if row else None) or [])]
        now = next((m for m in marks if int(m.get("n") or 0) == n), None)
        if now is None or mark_status(now) != "waiting":
            out.unlink(missing_ok=True)  # desfeita no último instante
            return
        if int(now.get("rev") or 0) != rev:
            out.unlink(missing_ok=True)
            _queue_mark(db, sid, n, attempt=attempt, delay=5.0, tag=f"r{now.get('rev')}")
            return
        label = _clean_label(now.get("label"))
        video = Video(project_id=project_id, title=f"{title} · momento {clock(ts[-1])}"[:300], source_type="live",
                      original_filename=out.name, rights_confirmed=True,
                      summary={"live": {"session_id": sid, "kind": "mark", "mark": n, "offset": round(a, 3),
                                        "marks": [round(min(x, b) - a, 2) for x in ts], "label": label}})
        db.add(video)
        db.flush()
        target = storage.video_dir(video.id) / "marca.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(out), target)
        video.path, video.size_bytes = str(target), target.stat().st_size
        now.update(video_id=video.id, status="extracted", error="")
        row.marks = marks
        start_pipeline(db, video)  # grava tudo de uma vez (commit) e enfileira a primeira etapa


def mark_videos_with_clip(db, marks: list[dict]) -> set[int]:
    """Vídeos de marca que ainda têm o corte do momento: um corte não rejeitado (e que não falhou), ou um rejeitado
    pelo usuário. O corte rejeitado só porque outro corte da live o substituiu (`substituido_por`) não conta: o
    lance passou para outro vídeo, e se esse corte também sumiu, o momento ficou sem corte."""
    ids = [int(m.get("video_id") or 0) for m in marks if m.get("video_id")]
    if not ids:
        return set()
    out: set[int] = set()
    for c in db.scalars(select(Clip).where(Clip.video_id.in_(ids))).all():
        if c.approval == "rejected":
            if not (c.signals or {}).get("substituido_por"):
                out.add(c.video_id)  # o usuário recusou: a parte não refaz o que ele descartou
        elif c.status != "failed":
            out.add(c.video_id)
    return out


def _owner_video(db, session_id: int, t: float) -> Video | None:
    """O vídeo da parte dona do instante `t` (segundos da live)."""
    row = db.get(LiveSession, session_id)
    if row is None:
        return None
    for v in session_videos(db, session_id, row.project_id):
        lv = (v.summary or {}).get("live") or {}
        if lv.get("kind") != "segment":
            continue
        rel = t - float(lv.get("offset") or 0)
        own_to = lv.get("own_to")
        hi = float(v.duration or 0) if own_to is None else float(own_to)
        if float(lv.get("own_from") or 0) <= rel < (hi if hi > 0 else float("inf")):
            return v
    return None


def reopen_mark_for_redo(video_id: int) -> bool:
    """"Refazer com IA" no vídeo de uma marca: a marca volta a "extracted" (seleção em andamento), para o desfecho
    da nova seleção valer (mark_video_result só mexe numa marca "extracted"). Antes ela ficava "clip_ready" mesmo
    sem corte, a parte dona não refazia o momento e continuava excluindo a janela dele como "já cortada"."""
    with session_scope() as db:
        v = db.get(Video, video_id)
        lv = ((v.summary or {}).get("live") or {}) if v is not None else {}
    if lv.get("kind") != "mark":
        return False
    sid, n = int(lv.get("session_id") or 0), int(lv.get("mark") or 0)

    def apply(m: dict) -> bool:
        if mark_status(m) not in ("clip_ready", "failed") or int(m.get("video_id") or 0) != video_id:
            return False
        m.update(status="extracted", error="")
        return True

    return _update_mark(sid, n, apply) is not None


def mark_video_result(video_id: int, ok: bool, error: str = "", reselect: bool = True,
                      cancelled: bool = False, reopen: bool = False) -> None:
    """Desfecho do vídeo de uma marca (C7): com corte, a marca fica "clip_ready"; sem corte ou com falha, fica
    "failed" e a parte dona é selecionada de novo, agora com o momento forçado. Com `cancelled` (o usuário
    excluiu o corte do momento), fica "cancelled": a parte não refaz o que ele descartou."""
    with session_scope() as db:
        v = db.get(Video, video_id)
        lv = ((v.summary or {}).get("live") or {}) if v is not None else {}
        if reopen and video_id in mark_videos_with_clip(db, [{"video_id": video_id}]):
            reopen = False  # o vídeo ainda tem o corte do momento (aprovado, publicado): a marca continua pronta
    if lv.get("kind") != "mark":
        return
    sid, n = int(lv.get("session_id") or 0), int(lv.get("mark") or 0)

    def apply(m: dict) -> bool:
        st = mark_status(m)
        # `reopen` (nova seleção do vídeo da marca sem corte): "clip_ready" também falha. O "Refazer com IA" do
        # vídeo de uma marca já cortada que termina sem corte deixava a marca "clip_ready" sem corte nenhum, e a
        # parte dona nem refazia o momento nem deixava de excluí-lo (claude-v3, CNN marca 1 e felps marca 3)
        reopened = reopen and st == "clip_ready" and not ok and int(m.get("video_id") or 0) == video_id
        if st != "extracted" and not reopened:
            return False
        if ok:
            m.update(status="clip_ready", error="")
        elif cancelled:
            m.update(status="cancelled", error=error or "O corte deste momento foi excluído.")
        else:
            m.update(status="failed", error=error or "O vídeo do momento não gerou corte.")
        return True

    m = _update_mark(sid, n, apply)
    if ok or cancelled or m is None or not reselect:
        return
    from .pipeline import prio_of

    with session_scope() as db:
        owner = _owner_video(db, sid, mark_times(m)[-1])
        if owner is None or not (owner.status == "ready" or owner.stage == "render"):
            return  # a parte ainda não chegou à seleção: quando chegar, a marca que falhou já entra forçada
        owner.status, owner.stage, owner.error = "processing", "select", ""
        db.flush()
        enqueue(db, "video.select", {"video_id": owner.id}, dedupe_key=f"video.select:{owner.id}",
                video_id=owner.id, priority=prio_of(owner.summary))


def _live_failure_hook(ctx: JobContext, status: str, message: str, needs_action: bool) -> None:
    """Tarefa da gravação que desistiu ou foi cancelada: a marca e o trecho não ficam "esperando" para sempre
    (senão "Liberar espaço" ficaria bloqueado e o painel nunca diria "tudo cortado", M3)."""
    sid = int(ctx.payload.get("session_id") or 0)
    if not sid or status not in ("failed", "cancelled"):
        return
    cancelled = status == "cancelled"
    if ctx.type == "live.mark":
        n = int(ctx.payload.get("n") or 0)
        # a marca não some: como "failed", a parte dona da live ainda corta este momento
        error = "Recorte cancelado; a parte da live cuida deste momento." if cancelled else ""
        _update_mark(sid, n, _fail_waiting(message or error or "Falha ao recortar o momento."))
    elif ctx.type == "live.segment":
        index = int(ctx.payload.get("index", -1))

        def apply(row: LiveSession) -> None:
            segs = [dict(s) for s in (row.segments or [])]
            for s in segs:
                if s["index"] != index or s.get("state") != "processing":
                    continue
                s["state"] = "closed"
                if not s.get("video_id"):  # a parte já virou vídeo antes: ela continua valendo
                    s["error"] = message or ("Remontagem cancelada." if cancelled else "Falha ao remontar o trecho.")
            row.segments = segs

        _update_session(sid, apply)


FAILURE_HOOKS.append(_live_failure_hook)


# ----------------------------------------------------------------------------- seleção
def select_context(summary: dict, duration: float, prefs: dict) -> dict:
    """O que a seleção de um vídeo vindo da gravação precisa saber: marcas, faixas já cortadas e a parte dele."""
    live = (summary or {}).get("live") or {}
    kind = live.get("kind")
    if kind not in ("mark", "segment"):
        return {}
    sid = int(live.get("session_id") or 0)
    offset = float(live.get("offset") or 0)
    part_cuts: list[tuple[float, float]] = []  # cortes das partes, em segundos da live (só para vídeos de marca)
    with session_scope() as db:
        row = db.get(LiveSession, sid) if sid else None
        marks = [dict(m) for m in (row.marks or [])] if row else []
        cut_videos = mark_videos_with_clip(db, marks)
        if kind == "mark" and row is not None:
            parts = {v.id: float(((v.summary or {}).get("live") or {}).get("offset") or 0)
                     for v in session_videos(db, sid, row.project_id)
                     if ((v.summary or {}).get("live") or {}).get("kind") == "segment"}
            if parts:
                for c in db.scalars(select(Clip).where(Clip.video_id.in_(list(parts)),
                                                       Clip.approval != "rejected", Clip.status != "failed")).all():
                    part_cuts.append((parts[c.video_id] + float(c.start), parts[c.video_id] + float(c.end)))

    def rel_window(m: dict) -> tuple[float, float]:
        a, b = mark_window(m)
        return round(a - offset, 2), round(b - offset, 2)

    def already_cut(m: dict) -> bool:
        st = mark_status(m)
        if st == "clip_ready":
            # "clip_ready" sem nenhum corte vivo (o "Refazer com IA" do vídeo da marca não gerou corte, ou o corte
            # dela foi trocado por outro que depois sumiu) não é momento cortado: a parte não exclui a janela dela e
            # refaz o momento (claude-v3: a marca 3 do felps ficou "clip_ready" só com um corte rejeitado e a
            # "Linha Internacional de Data" sumiu das duas partes)
            return int(m.get("video_id") or 0) in cut_videos
        return st == "extracted" or (st == "cancelled" and bool(m.get("video_id")))

    if kind == "mark":
        label = _clean_label(live.get("label"))
        rel = [float(x) for x in live.get("marks") or []]
        n = int(live.get("mark") or 0)
        # marca vizinha já cortada antes desta (o lance seguiu depois do recorte dela): não repete o mesmo trecho
        exclude = []
        for m in marks:
            if int(m.get("n") or 0) < n and already_cut(m):
                a, b = rel_window(m)
                if b > 0 and a < duration:
                    exclude.append((a, b))
        # lance que uma parte já cortou (ex.: sugestão do chat aceita depois que a parte fechou, M5): não repete
        for a, b in part_cuts:
            a, b = round(a - offset, 2), round(b - offset, 2)
            if b > 0 and a < duration:
                exclude.append((a, b))
        return {"marks": rel, "mark_labels": [label] * len(rel), "label": label, "exclude": exclude,
                "max_clips": 1}

    own_from = float(live.get("own_from") or 0)
    own_to = live.get("own_to")
    own_to = duration if own_to is None else min(duration, float(own_to))
    forced, labels, exclude, hints = [], [], [], []
    for m in marks:
        st = mark_status(m)
        if already_cut(m):
            a, b = rel_window(m)
            if b > 0 and a < duration:  # toda marca cortada à parte cujo recorte cai neste trecho (L04)
                exclude.append((a, b))
            continue
        rel = mark_times(m)[-1] - offset
        if not own_from <= rel < own_to:
            continue  # o centro é do vizinho: ele cuida (L04)
        if st in ("waiting", "failed", "clip_ready"):
            # o recorte rápido falhou, não chegou ou ficou sem corte: o momento entra pela seleção do trecho
            forced.append(rel)
            labels.append(_clean_label(m.get("label")))
        elif st == "suggested":
            hints.append({"t": rel, "score": m.get("score"), "label": _clean_label(m.get("label"))})
    per_hour = float(prefs.get("clips_per_hour") or 6)
    want = max(1, math.ceil(per_hour * 1.5 * max(0.0, own_to - own_from) / 3600.0))
    return {"marks": forced, "mark_labels": labels, "exclude": exclude, "own": (own_from, own_to),
            "max_clips": want, "hints": hints}


# ----------------------------------------------------------------------------- arquivos
def raw_bytes(session_id: int) -> int:
    """Bytes da gravação bruta (os seg-*) ainda na pasta: o que "Liberar espaço" devolve."""
    folder = session_dir(session_id)
    total = 0
    try:
        for p in folder.iterdir():
            if FILE_RE.match(p.name):
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        return 0
    return total


def leftover_files(session_id: int, keep: set[Path]) -> list[Path]:
    """Vídeos na pasta da gravação que não são fonte de nenhum vídeo da biblioteca."""
    folder = session_dir(session_id)
    try:
        items = list(folder.iterdir())
    except OSError:
        return []
    kept = {p.resolve() for p in keep}
    return [p for p in items if p.is_file() and p.suffix.lower() in MEDIA_EXT and p.resolve() not in kept]


def remove_files(session_id: int, keep: set[Path] | None = None, everything: bool = False) -> None:
    """Apaga a gravação bruta. `keep`: arquivos que ainda são a fonte de vídeos (partes de sessões antigas, que
    moravam aqui). Com `everything` (exclusão da sessão) vai também o resto da pasta (chat, diário)."""
    folder = session_dir(session_id)
    if not folder.is_dir():
        return
    keep = keep or set()
    if everything and not keep:
        storage.remove_tree(folder)
        return
    targets = leftover_files(session_id, keep)
    if everything:
        kept = {p.resolve() for p in keep}
        targets = [p for p in folder.iterdir() if p.is_file() and p.resolve() not in kept]
    for p in targets:
        try:
            p.unlink()
        except OSError:
            log.info("arquivo %s em uso; fica na pasta da gravação", p.name)


# ----------------------------------------------------------------------------- capa do corte
# A capa sai do instante `cover_t` do plano (segundos relativos ao começo do corte). Antes era só o primeiro pico
# de empolgação, sem olhar a imagem: em lives reais saíram capa preta, queixo e microfone no painel da câmera,
# parede borrada e quadro no meio da fusão de transição da live (V8). Aqui o momento é escolhido olhando o que a
# capa mostra (o painel da câmera, ou a janela do recorte): fora de tela preta e de transição, nítido, parado e
# com um rosto inteiro e grande quando houver; o pico de empolgação só desempata (reação = expressão).
COVER_FPS = 4  # quadros analisados por segundo
COVER_H = 240  # altura das amostras analisadas
COVER_EDGE = 0.4  # nem o primeiro nem o último instante do corte
COVER_DARK = 28.0  # luminância média abaixo disso: tela preta/escurecendo
COVER_BLACK = 12.0  # o quadro inteiro abaixo disso: tela preta mesmo com o painel da câmera aceso
COVER_FLAT = 9.0  # desvio padrão abaixo disso: quadro chapado (tela de carregamento, preto com uma palavra)
COVER_SHARP = (4.0, 25.0)  # variância do laplaciano (amostra de 240 px): borrado abaixo de 4, nítido acima de 25
COVER_GAP = 2  # fusão: compara o quadro com os vizinhos a ±2 amostras (0,5 s)
COVER_CUT = 20.0  # diferença média (cinza) entre amostras vizinhas acima disso: troca de câmera/cena no meio
COVER_WEIGHTS = {"face": 0.45, "sharp": 0.25, "still": 0.10, "near": 0.20}
COVER_OUT_W = 1080  # largura da saída vertical (o painel da câmera ocupa a largura toda)
COVER_ASPECT = {"fill": 9 / 16, "focus": 1.0, "wide": 4 / 3, "interview": 9 / 16}  # = reframe.LAYOUT_ASPECT


def cover_roi(layout: str, facecam: dict | None, size: tuple[int, int],
              cam_h: int = 768) -> tuple[float, float, float, float] | None:
    """O pedaço do quadro original que aparece no painel da câmera do corte (x, y, w, h normalizados), ou None
    quando o layout não tem painel de câmera.

    O render recorta o retângulo da câmera e o amplia até cobrir 1080 x cam_h, cortando o excesso no centro; o
    rosto precisa estar inteiro dentro do que sobra, não só dentro do retângulo detectado."""
    if layout != "facecam_split" or not isinstance(facecam, dict):
        return None
    try:
        x, y, w, h = (float(facecam[k]) for k in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    sw, sh = max(1, int(size[0])), max(1, int(size[1]))
    fw, fh = max(1.0, w * sw), max(1.0, h * sh)
    ch = max(1, int(cam_h))
    s = max(COVER_OUT_W / fw, ch / fh)
    vw, vh = min(fw, COVER_OUT_W / s), min(fh, ch / s)
    rx, ry = x * sw + (fw - vw) / 2, y * sh + (fh - vh) / 2
    rx, ry = max(0.0, min(sw - vw, rx)), max(0.0, min(sh - vh, ry))
    if vw < 8 or vh < 8:
        return None
    return rx / sw, ry / sh, vw / sw, vh / sh


def cover_window(layout: str, keyframes: list | None, t: float, size: tuple[int, int]) -> tuple[float, float]:
    """(x, largura) normalizados da janela do quadro original que o corte mostra no instante `t`, nos layouts
    sem painel de câmera (o recorte segue os keyframes do plano, como no render)."""
    sw, sh = max(1, int(size[0])), max(1, int(size[1]))
    aspect = COVER_ASPECT.get(layout)
    wf = 1.0 if aspect is None else min(1.0, aspect * sh / sw)
    if wf >= 1.0:
        return 0.0, 1.0
    cx = 0.5
    kfs = [(float(a), float(b)) for a, b in (keyframes or []) if b is not None]
    if kfs:
        if t <= kfs[0][0]:
            cx = kfs[0][1]
        elif t >= kfs[-1][0]:
            cx = kfs[-1][1]
        else:
            for (t0, x0), (t1, x1) in zip(kfs, kfs[1:]):
                if t0 <= t <= t1:
                    cx = x0 + (x1 - x0) * (t - t0) / max(1e-6, t1 - t0)
                    break
    return min(1.0 - wf, max(0.0, cx - wf / 2)), wf


def face_quality(faces: list, with_cam: bool) -> float:
    """0 a 1: o melhor rosto da imagem analisada. Cada rosto é (x, y, w, h) normalizado, opcionalmente seguido
    dos 5 pontos do YuNet (olho, olho, nariz, canto da boca, canto da boca; x, y normalizados). Vale mais o rosto
    inteiro (olhos e boca dentro da imagem: não só o queixo, não só a testa), grande, de frente e perto do centro;
    o sorriso (boca mais larga que o normal) soma um pouco."""
    best = 0.0
    for f in faces:
        x, y, w, h = (float(v) for v in f[:4])
        if w <= 0 or h <= 0:
            continue
        ix = max(0.0, min(1.0, x + w) - max(0.0, x))
        iy = max(0.0, min(1.0, y + h) - max(0.0, y))
        vis = ix * iy / (w * h)
        size = min(1.0, h / (0.45 if with_cam else 0.25))
        center = 1.0 - min(1.0, abs(x + w / 2 - 0.5) * 1.2)
        frontal, smile = 0.6, 0.0
        if len(f) >= 14:
            pts = [(float(f[4 + 2 * i]), float(f[5 + 2 * i])) for i in range(5)]
            if not all(0.02 <= px <= 0.98 and 0.02 <= py <= 0.98 for px, py in pts):
                vis = min(vis, 0.5)  # olho ou boca fora da imagem: rosto cortado
            (rx, ry), (lx, ly), (nx, _), (mrx, mry), (mlx, mly) = pts
            eyes = math.hypot(lx - rx, ly - ry)
            # de frente os olhos ficam a ~40% da largura do rosto e o nariz no meio deles; de perfil, colados
            frontal = max(0.0, min(1.0, (eyes / w - 0.18) / 0.22))
            if eyes > 0:
                frontal *= 1.0 - min(1.0, abs(nx - (rx + lx) / 2) / eyes)
                smile = max(0.0, min(1.0, (math.hypot(mlx - mrx, mly - mry) / eyes - 0.85) / 0.3))
        cut = 1.0 if vis >= 0.85 else (0.6 if vis >= 0.65 else 0.15)
        q = size * (0.5 + 0.5 * frontal) * (0.8 + 0.2 * center) * cut
        best = max(best, min(1.0, q + 0.15 * smile * cut * size))
    return best


def face_finder() -> Callable[[object], list] | None:
    """Detector de rostos (YuNet, o mesmo modelo da detecção de câmera) que devolve caixa e os 5 pontos do rosto,
    normalizados. None sem o modelo/OpenCV: a capa segue sem o critério do rosto."""
    # Detectores compartilhados e nunca destruidos, com o OpenCV em uma thread (veja media.analysis.yunet_detect):
    # criar e soltar um detector por chamada corrompia o -shm do SQLite de vez em quando.
    try:
        from .media.analysis import yunet_available, yunet_detect

        if not yunet_available(0.7):
            return None
    except Exception:  # noqa: BLE001
        return None

    def find(img) -> list:
        h, w = img.shape[:2]
        out = yunet_detect(img, 0.7)
        if out is None:
            return []
        return [tuple(float(v) / (w if i % 2 == 0 else h) for i, v in enumerate(row[:14])) for row in out]

    return find


def sharpness(gray) -> float:
    """0 (borrado: parede fora de foco, borrão de movimento) a 1 (nítido), pela variância do laplaciano."""
    import cv2

    v = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    lo, hi = COVER_SHARP
    if v <= lo:
        return 0.0
    return min(1.0, math.log(v / lo) / math.log(hi / lo))


def in_dissolve(prev, cur, nxt) -> bool:
    """O quadro `cur` é a mistura de `prev` e `nxt` (fusão/escurecimento de transição da live)? Num corte seco ele
    é igual a um dos lados; em movimento de câmera a mistura dos vizinhos não reproduz o quadro."""
    import numpy as np

    a, b, c = (np.asarray(f, dtype=np.float32) for f in (prev, cur, nxt))
    d = a - c
    across = float(np.abs(d).mean())
    if across <= 10.0:
        return False
    alpha = float(((b - c) * d).sum() / max(1e-6, float((d * d).sum())))
    if not 0.12 <= alpha <= 0.88:
        return False
    side = min(float(np.abs(b - a).mean()), float(np.abs(b - c).mean()))
    res = float(np.abs(b - (alpha * a + (1 - alpha) * c)).mean())
    return side > 0.2 * across and res < 0.45 * side


def score_cover_frames(full: list, views: list, times: list[float], *, hint: float, keep: list | None = None,
                       faces: Callable[[object], list] | None = None, duration: float | None = None,
                       with_cam: bool = False) -> tuple[float, list[dict]]:
    """Escolhe o instante da capa entre quadros amostrados. `full`: quadros inteiros em cinza (2D); `views`: o
    que a capa mostra em cada quadro (painel da câmera ou a janela do recorte), em BGR ou cinza; `times`: instante
    de cada quadro (relativo ao corte). `faces(img)` devolve caixas normalizadas. Devolve (instante, notas)."""
    import cv2
    import numpy as np

    n = len(times)
    end = float(duration if duration is not None else ((times[-1] + 1.0 / COVER_FPS) if n else hint))
    if n == 0:
        return round(max(0.0, hint), 2), []
    gv = [cv2.cvtColor(v, cv2.COLOR_BGR2GRAY) if v.ndim == 3 else v for v in views]
    rr = [g.astype(np.int16) for g in gv]

    ff = [f.astype(np.int16) for f in full]

    def diff(i: int, j: int) -> float:
        return float(np.abs(rr[i] - rr[j]).mean())

    # perto de uma troca de câmera (programa com várias câmeras, cena do OBS): um ou dois quadros de diferença no
    # render e a capa cai na outra tomada (o queixo, a cadeira vazia); a capa fica a pelo menos 1 amostra dela
    cut_near = [any(float(np.abs(ff[i] - ff[j]).mean()) > COVER_CUT for j in (i - 1, i + 1) if 0 <= j < n)
                for i in range(n)]

    # quanto o que a capa mostra mexe (borrão de movimento): o menor dos dois lados, para que o quadro colado num
    # corte seco não pareça "em movimento"
    move = [min([diff(i, j) for j in (i - 1, i + 1) if 0 <= j < n] or [0.0]) for i in range(n)]
    k = COVER_GAP
    trans = [k <= i < n - k and in_dissolve(full[i - k], full[i], full[i + k]) for i in range(n)]
    # a fusão começa e termina misturando pouco: os vizinhos de um quadro de fusão também ficam de fora
    trans = [any(trans[max(0, i - 1):i + 2]) for i in range(n)]
    ref_move = float(np.median(move))

    def kept(t: float) -> bool:
        return not keep or any(float(a) + 0.2 <= t <= float(b) - 0.2 for a, b in keep)

    w = COVER_WEIGHTS
    notes: list[dict] = []
    for i, t in enumerate(times):
        dark = (float(gv[i].mean()) < COVER_DARK or float(gv[i].std()) < COVER_FLAT
                or float(full[i].mean()) < COVER_BLACK)
        face = face_quality(faces(views[i]) if faces is not None and not dark else [], with_cam)
        sharp = sharpness(gv[i])
        still = 1.0 - min(1.0, move[i] / (3.0 * ref_move + 8.0))
        near = math.exp(-abs(t - hint) / 6.0)
        score = w["face"] * face + w["sharp"] * sharp + w["still"] * still + w["near"] * near
        if trans[i]:
            score *= 0.2
        elif cut_near[i]:
            score *= 0.3
        if dark:
            score = -1.0
        if t < COVER_EDGE or t > end - COVER_EDGE or not kept(t):
            score -= 2.0
        notes.append({"t": round(t, 2), "score": round(score, 3), "face": round(face, 2), "sharp": round(sharp, 2),
                      "still": round(still, 2), "dark": dark, "transition": trans[i],
                      "cut": cut_near[i]})
    best = max(range(n), key=lambda j: (notes[j]["score"], -abs(times[j] - hint)))
    if notes[best]["score"] < 0:  # nenhum quadro aproveitável dentro do corte (tudo preto): fica o instante pedido
        return round(max(0.0, min(end - 0.2, hint)), 2), notes
    return round(times[best], 2), notes


def best_cover_time(src: str | Path, start: float, end: float, *, hint: float, layout: str = "",
                    facecam: dict | None = None, size: tuple[int, int] | None = None, cam_h: int = 768,
                    keep: list | None = None, keyframes: list | None = None, notes: list | None = None) -> float:
    """Instante da capa (segundos relativos a `start`) escolhido olhando os quadros do trecho [start, end] do
    vídeo original, como o corte vai mostrá-los (`layout`, `facecam`, `cam_h`, `keyframes` do recorte). Sem
    FFmpeg/OpenCV ou com falha na leitura, devolve `hint` (o pico, comportamento antigo). `notes`, se dado,
    recebe a nota de cada quadro (diagnóstico)."""
    import subprocess

    import numpy as np

    from .media.ffmpeg import CREATE_NO_WINDOW

    dur = max(0.0, float(end) - float(start))
    hint = max(0.0, min(max(0.0, dur - 0.2), float(hint)))
    if dur < 2 * COVER_EDGE + 0.5:
        return round(hint, 2)
    try:
        if size is None:
            info = probe(src)
            size = info.display_size if hasattr(info, "display_size") else (info.width, info.height)
        sw, sh = int(size[0]), int(size[1])
        if sw <= 0 or sh <= 0:
            return round(hint, 2)
        roi = cover_roi(layout, facecam, (sw, sh), cam_h)
        fw = max(2, int(round(COVER_H * sw / sh / 2)) * 2)
        if roi:
            rw = max(2, int(round(COVER_H * (roi[2] * sw) / (roi[3] * sh) / 2)) * 2)
            cx, cy = int(roi[0] * sw), int(roi[1] * sh)
            cw, ch = max(2, int(roi[2] * sw)) // 2 * 2, max(2, int(roi[3] * sh)) // 2 * 2
            graph = (f"[0:v]fps={COVER_FPS},split[a][b];[a]crop={cw}:{ch}:{cx}:{cy},scale={rw}:{COVER_H}:flags=area,"
                     f"setsar=1[r];[b]scale={fw}:{COVER_H}:flags=area,setsar=1[f];[r][f]hstack=inputs=2,"
                     "format=bgr24[v]")
        else:
            rw = 0
            graph = f"[0:v]fps={COVER_FPS},scale={fw}:{COVER_H}:flags=area,setsar=1,format=bgr24[v]"
        cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error",
               "-ss", f"{float(start):.3f}", "-t", f"{dur:.3f}", "-i", str(src), "-an",
               "-filter_complex", graph, "-map", "[v]", "-f", "rawvideo", "pipe:1"]
        proc = subprocess.run(cmd, capture_output=True, timeout=max(60.0, dur * 4), creationflags=CREATE_NO_WINDOW)
        tw = rw + fw
        frame = tw * COVER_H * 3
        count = len(proc.stdout) // frame if frame else 0
        if count < 3:
            return round(hint, 2)
        import cv2

        full, views, times = [], [], []
        for i in range(count):
            img = np.frombuffer(proc.stdout[i * frame:(i + 1) * frame], dtype=np.uint8).reshape(COVER_H, tw, 3)
            whole = img[:, rw:]
            t = i / COVER_FPS
            full.append(cv2.cvtColor(whole, cv2.COLOR_BGR2GRAY))
            if rw:
                views.append(np.ascontiguousarray(img[:, :rw]))
            else:
                x0, wf = cover_window(layout, keyframes, t, (sw, sh))
                a = int(round(x0 * fw))
                b = max(a + 2, min(fw, int(round((x0 + wf) * fw))))
                views.append(np.ascontiguousarray(whole[:, a:b]))
            times.append(t)
        t, frame_notes = score_cover_frames(full, views, times, hint=hint, keep=keep, faces=face_finder(), duration=dur,
                                            with_cam=roi is not None)
        if notes is not None:
            notes.extend(frame_notes)
        return t
    except Exception:  # noqa: BLE001  (a capa nunca derruba o planejamento: fica o instante do pico)
        log.debug("capa: análise dos quadros falhou", exc_info=True)
        return round(hint, 2)
