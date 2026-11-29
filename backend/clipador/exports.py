"""Cortes prontos numa pasta comum do Windows (Videos\\Clipador), para postar a mao.

Cada corte renderizado vira, na pasta da live:
    corte-012 - TITULO DO CORTE.mp4   o video pronto
    corte-012 - TITULO DO CORTE.jpg   a capa
    corte-012 - TITULO DO CORTE.txt   titulo, descricao e hashtags de cada plataforma, para colar

Renderizar de novo troca os arquivos; rejeitar ou excluir o corte tira eles da pasta. Os caminhos gravados ficam
em `clip.signals["exportado"]`, e so esses arquivos sao apagados (nada mais na pasta e tocado).
"""
from __future__ import annotations

import logging
import re
import shutil
from datetime import timezone
from difflib import SequenceMatcher
from pathlib import Path

from sqlalchemy import select

from .config import get_settings
from .db import session_scope
from .models import Clip, LiveSession, Video

log = logging.getLogger(__name__)

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


FALLBACK_NAME = "Cortes do Clipador"


def export_root() -> Path:
    s = get_settings()
    return Path(s.export_dir) if s.export_dir else Path.home() / "Videos" / "Clipador"


def _usable_root() -> Path:
    """A pasta configurada, ou <usuario>/Cortes do Clipador quando o Windows nao deixa gravar nela (a "Protecao
    contra ransomware" bloqueia programas desconhecidos na pasta Videos e responde "arquivo nao encontrado")."""
    root = export_root()
    try:
        root.mkdir(parents=True, exist_ok=True)
        return root
    except OSError as exc:
        alt = Path.home() / FALLBACK_NAME
        log.warning("sem permissao para gravar em %s (%s); usando %s", root, exc, alt)
        alt.mkdir(parents=True, exist_ok=True)
        return alt


def _safe(text: str, limit: int = 80) -> str:
    text = _BAD.sub(" ", text or "")
    text = re.sub(r"\s+", " ", text).strip().rstrip(". ")
    return text[:limit].rstrip(". ") or "sem titulo"


def _local_date(dt) -> str:
    if dt is None:
        return ""
    return dt.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d")


def _folder_name(db, video: Video) -> str:
    live = ((video.summary or {}).get("live") or {})
    sid = live.get("session_id")
    if sid:
        sess = db.get(LiveSession, int(sid))
        if sess is not None:
            return _safe(f"{_local_date(sess.started_at)} - {sess.title or sess.source_label or 'Live'}")
    return _safe(f"{_local_date(video.created_at)} - {video.title}")


def _tags(tags) -> str:
    out: list[str] = []
    for t in tags or []:
        t = str(t).strip()
        if not t:
            continue
        t = t if t.startswith("#") else f"#{t}"
        if t.lower() not in {o.lower() for o in out}:
            out.append(t)
    return " ".join(out)


def post_text(clip: Clip) -> str:
    """Texto para colar na hora de postar, por plataforma."""
    meta = clip.meta or {}
    yt, tt, ig = meta.get("youtube") or {}, meta.get("tiktok") or {}, meta.get("instagram") or {}
    parts: list[str] = []
    title = yt.get("title") or clip.title
    parts.append("=== YOUTUBE SHORTS ===")
    parts.append(f"Título:\n{title}")
    if yt.get("description"):
        parts.append(f"Descrição:\n{yt['description']}")
    if yt.get("hashtags"):
        parts.append(_tags(yt["hashtags"]))
    for label, m in (("TIKTOK", tt), ("INSTAGRAM REELS", ig)):
        if m.get("caption") or m.get("hashtags"):
            parts.append(f"\n=== {label} ===")
            text = "\n\n".join(x for x in (m.get("caption") or "", _tags(m.get("hashtags"))) if x)
            parts.append(text)
    if meta.get("cover_text"):
        parts.append(f"\nTexto da capa: {meta['cover_text']}")
    flags = clip.signals or {}
    if flags.get("repetido_de"):
        parts.append(f"\nAtenção: este trecho repete o corte {flags['repetido_de']:03d} (a live retransmitiu o mesmo "
                     "conteúdo). Poste só um dos dois.")
    if flags.get("sem_lance"):
        parts.append("\nAtenção: nenhum lance claro foi detectado neste trecho. Confira antes de postar.")
    return "\n\n".join(parts).strip() + "\n"


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _remove(paths) -> None:
    roots = (export_root(), Path.home() / FALLBACK_NAME)
    for p in paths or []:
        if not any(_inside(Path(p), r) for r in roots):  # so apaga dentro da pasta de cortes prontos atual (nunca fora dela)
            continue
        try:
            Path(p).unlink(missing_ok=True)
        except OSError as exc:  # arquivo aberto num player: fica, e o proximo export tenta de novo
            log.warning("nao consegui apagar %s: %s", p, exc)


def unexport(clip: Clip) -> None:
    """Tira da pasta os arquivos deste corte (chamar com a sessao aberta; quem chama faz o commit)."""
    files = list((clip.signals or {}).get("exportado") or [])
    if not files:
        return
    _remove(files)
    clip.signals = {k: v for k, v in (clip.signals or {}).items() if k != "exportado"}


def refresh_text(clip: Clip) -> None:
    """Textos editados no editor: reescreve so o .txt ja salvo na pasta."""
    for p in (clip.signals or {}).get("exportado") or []:
        if p.endswith(".txt") and Path(p).parent.exists():
            try:
                Path(p).write_text(post_text(clip), encoding="utf-8-sig")
            except OSError as exc:
                log.warning("nao consegui atualizar %s: %s", p, exc)


def _speech(clip: Clip) -> str:
    words = " ".join(str(w.get("text", "")) for w in ((clip.plan or {}).get("words") or []))
    return re.sub(r"[^\w ]+", "", words.lower()).strip()


def repeated_of(db, clip: Clip) -> int | None:
    """Corte anterior do mesmo projeto com a mesma fala. Live "24 horas" que retransmite trechos ja passados (real,
    Jogatividade05, 19/11/2026: 55 de 267 cortes repetidos) gerava o mesmo corte duas vezes."""
    mine = _speech(clip)
    if len(mine) < 40:
        return None
    others = db.scalars(select(Clip).where(Clip.project_id == clip.project_id, Clip.id < clip.id,
                                           Clip.status == "rendered", Clip.approval != "rejected")).all()
    for other in others:
        if (other.signals or {}).get("repetido_de"):
            continue
        text = _speech(other)
        if not text:
            continue
        sm = SequenceMatcher(None, mine, text, autojunk=False)
        if sm.real_quick_ratio() >= 0.6 and sm.quick_ratio() >= 0.6 and sm.ratio() >= 0.6:
            return other.id
    return None


def export_clip(clip_id: int) -> list[str]:
    """Copia o corte pronto para a pasta da live. Nunca derruba o render: erro vira so um aviso no log."""
    if not get_settings().auto_export:
        return []
    try:
        with session_scope() as db:
            clip = db.get(Clip, clip_id)
            if clip is None:
                return []
            if clip.approval == "rejected" or clip.status != "rendered" or not clip.output_path \
                    or not Path(clip.output_path).exists():
                unexport(clip)
                return []
            video = db.get(Video, clip.video_id)
            if video is None:
                return []
            folder = _usable_root() / _folder_name(db, video)
            dup = repeated_of(db, clip)
            flags = {k: v for k, v in (clip.signals or {}).items() if k != "repetido_de"}
            if dup:
                flags["repetido_de"] = dup
                folder = folder / "repetidos"  # mesma fala de um corte anterior: fica a parte, nao some
            clip.signals = flags
            folder.mkdir(parents=True, exist_ok=True)
            title = (clip.meta or {}).get("youtube", {}).get("title") or clip.title or f"Corte {clip.id}"
            stem = f"corte-{clip.id:03d} - {_safe(title)}"
            old = list((clip.signals or {}).get("exportado") or [])
            written: list[str] = []
            mp4 = folder / f"{stem}.mp4"
            tmp = folder / f".{stem}.mp4.parcial"
            shutil.copyfile(clip.output_path, tmp)
            tmp.replace(mp4)
            written.append(str(mp4))
            if clip.cover_path and Path(clip.cover_path).exists():
                jpg = folder / f"{stem}.jpg"
                shutil.copyfile(clip.cover_path, jpg)
                written.append(str(jpg))
            txt = folder / f"{stem}.txt"
            txt.write_text(post_text(clip), encoding="utf-8-sig")  # com BOM: o Bloco de Notas abre os acentos certos
            written.append(str(txt))
            _remove([p for p in old if p not in written])
            clip.signals = {**(clip.signals or {}), "exportado": written}
            return written
    except Exception as exc:  # noqa: BLE001
        log.warning("nao consegui salvar o corte %s na pasta de cortes prontos: %s", clip_id, exc)
        return []
