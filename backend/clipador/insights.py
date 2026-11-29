"""Comparacao de desempenho dos PROPRIOS videos publicados.

Cuidados aplicados:
- cada grupo mostra o tamanho da amostra e um rotulo de confianca;
- com poucos videos o resultado e chamado de tendencia, nao de conclusao;
- as dimensoes se misturam (um perfil pode ter sido usado so em um jogo), entao nenhum resultado
  e atribuido automaticamente a uma unica caracteristica.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import utcnow
from .models import Account, Clip, MetricSnapshot, Publication, Video
from .profiles import MOMENT_KINDS, PROFILE_NAMES
from .publish.base import PLATFORMS

MIN_TREND, MIN_SOLID = 5, 15


def confidence_label(n: int) -> str:
    if n < MIN_TREND:
        return "poucos vídeos: apenas uma tendência"
    if n < MIN_SOLID:
        return "indício: amostra ainda pequena"
    return "mais consistente"


def duration_bucket(seconds: float) -> str:
    if seconds < 20:
        return "até 20 s"
    if seconds < 35:
        return "20–35 s"
    if seconds < 60:
        return "35–60 s"
    return "60 s ou mais"


def published_rows(db: Session, project_id: int | None = None, days: int = 180) -> list[dict]:
    since = utcnow() - timedelta(days=days)
    q = select(Publication).where(Publication.status == "published", Publication.published_at >= since)
    rows: list[dict] = []
    for p in db.scalars(q).all():
        clip = db.get(Clip, p.clip_id)
        if clip is None or (project_id and clip.project_id != project_id):
            continue
        snap = db.scalars(select(MetricSnapshot).where(MetricSnapshot.publication_id == p.id)
                          .order_by(MetricSnapshot.collected_at.desc()).limit(1)).first()
        if snap is None or snap.views is None:
            continue
        video = db.get(Video, clip.video_id)
        plan = clip.plan or {}
        age_days = max(1.0, (snap.collected_at - p.published_at).total_seconds() / 86400)
        rows.append({
            "publication_id": p.id, "clip_id": clip.id, "title": p.title or clip.title, "platform": p.platform,
            "url": p.external_url, "published_at": p.published_at, "views": snap.views, "likes": snap.likes,
            "comments": snap.comments, "shares": snap.shares, "extra": snap.extra or {},
            "views_per_day": round(snap.views / age_days, 1), "collected_at": snap.collected_at,
            "game": (video.game if video else "") or "não identificado",
            "duration": duration_bucket(clip.output_duration or (clip.end - clip.start)),
            "opening": "com texto de gancho" if (plan.get("hook") or {}).get("text") else "sem texto de gancho",
            "caption_style": (plan.get("captions") or {}).get("style", "") or "sem legenda",
            "profile": PROFILE_NAMES.get(clip.profile_key, clip.profile_key or "—"),
            "kind": MOMENT_KINDS.get(clip.kind, clip.kind or "—"),
            "layout": plan.get("layout", "") or "—",
        })
    return rows


DIMENSIONS = {"game": "Jogo", "duration": "Duração", "opening": "Abertura", "caption_style": "Estilo de legenda",
              "profile": "Perfil de edição", "kind": "Tipo de momento", "layout": "Layout", "platform": "Plataforma"}


def compare(rows: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for dim, label in DIMENSIONS.items():
        groups: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            groups[str(r[dim])].append(r)
        items = []
        for name, group in groups.items():
            views = [g["views"] for g in group]
            vpd = [g["views_per_day"] for g in group]
            items.append({"value": PLATFORMS.get(name, name) if dim == "platform" else name, "n": len(group),
                          "median_views": statistics.median(views), "mean_views": round(statistics.fmean(views), 1),
                          "median_views_per_day": statistics.median(vpd),
                          "confidence": confidence_label(len(group))})
        items.sort(key=lambda x: x["median_views"], reverse=True)
        out[dim] = {"label": label, "groups": items}
    return out


def hypotheses(comparison: dict) -> list[dict]:
    """Sugestoes prudentes para testar. So aparecem com amostra minima nos dois lados da comparacao."""
    out: list[dict] = []
    for dim, block in comparison.items():
        solid = [g for g in block["groups"] if g["n"] >= MIN_TREND]
        if len(solid) < 2:
            continue
        best, worst = solid[0], solid[-1]
        if worst["median_views"] <= 0 or best["median_views"] / max(1, worst["median_views"]) < 1.3:
            continue
        out.append({
            "dimension": block["label"],
            "text": (f"{block['label']}: “{best['value']}” teve mediana de {best['median_views']:.0f} visualizações "
                     f"(n={best['n']}) contra {worst['median_views']:.0f} de “{worst['value']}” (n={worst['n']})."),
            "caveat": ("Hipótese para testar, não conclusão: outras características mudaram junto e a amostra é "
                       f"pequena ({confidence_label(min(best['n'], worst['n']))})."),
        })
    return out


def kind_bonus(db: Session, project_id: int) -> dict[str, float]:
    """Pequeno ajuste (no maximo ±5 pontos) na nota de selecao, baseado nos proprios resultados.
    So atua com pelo menos MIN_TREND videos por tipo; e um empurrao leve, nao uma regra."""
    rows = published_rows(db, project_id)
    by_kind: dict[str, list[float]] = defaultdict(list)
    inv = {v: k for k, v in MOMENT_KINDS.items()}
    for r in rows:
        by_kind[inv.get(r["kind"], r["kind"])].append(r["views_per_day"])
    solid = {k: statistics.median(v) for k, v in by_kind.items() if len(v) >= MIN_TREND}
    if len(solid) < 2:
        return {}
    overall = statistics.median(list(solid.values()))
    if overall <= 0:
        return {}
    return {k: round(max(-5.0, min(5.0, (m / overall - 1) * 10)), 1) for k, m in solid.items()}


# ----------------------------------------------------------------------------- painel de desempenho
DASH_PLATFORMS = ("youtube", "instagram", "tiktok")
LIVE_STATUSES = ("published", "sent_to_inbox")
COUNTERS = ("views", "likes", "comments", "shares")
# extras que sao media por video (o resto soma)
AVERAGED = ("averageViewDuration", "averageViewPercentage", "ig_reels_avg_watch_time")


def _local_day(dt: datetime, tz) -> str:
    return dt.replace(tzinfo=timezone.utc).astimezone(tz).date().isoformat()


def dashboard(db: Session, days: int = 30, tz_name: str = "America/Sao_Paulo") -> dict:
    """Numeros de cada video publicado, separados por rede, e a evolucao das visualizacoes por dia.

    As metricas guardadas sao contadores acumulados (cada coleta grava o total do momento). Na curva,
    cada dia usa a ultima coleta feita ate o fim daquele dia; sem coleta nova, repete o valor anterior.
    """
    try:
        tz = ZoneInfo(tz_name)
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("America/Sao_Paulo")
    now = utcnow()
    since = now - timedelta(days=days)

    pubs = db.scalars(select(Publication).where(Publication.platform.in_(DASH_PLATFORMS))).all()
    live = [p for p in pubs if p.status in LIVE_STATUSES and p.published_at and p.published_at >= since]
    scheduled = [p for p in pubs if p.status in ("scheduled", "queued", "publishing")]

    snaps_by_pub: dict[int, list[MetricSnapshot]] = defaultdict(list)
    if live:
        for s in db.scalars(select(MetricSnapshot).where(MetricSnapshot.publication_id.in_([p.id for p in live]))
                            .order_by(MetricSnapshot.collected_at)).all():
            snaps_by_pub[s.publication_id].append(s)

    first_day = date.fromisoformat(_local_day(since, tz))
    last_day = date.fromisoformat(_local_day(now, tz))
    day_list = [(first_day + timedelta(days=i)).isoformat() for i in range((last_day - first_day).days + 1)]
    index = {d: i for i, d in enumerate(day_list)}
    series = {k: [0] * len(day_list) for k in DASH_PLATFORMS}

    platforms = {k: {"key": k, "name": PLATFORMS.get(k, k), "posts": 0, "with_metrics": 0, "inbox": 0,
                     "views": 0, "likes": 0, "comments": 0, "shares": 0, "connected": False, "account": ""}
                 for k in DASH_PLATFORMS}
    extra_sum: dict[str, dict[str, float]] = {k: defaultdict(float) for k in DASH_PLATFORMS}
    extra_n: dict[str, dict[str, int]] = {k: defaultdict(int) for k in DASH_PLATFORMS}
    for acc in db.scalars(select(Account)).all():
        if acc.platform in platforms and acc.status == "connected":
            platforms[acc.platform]["connected"] = True
            platforms[acc.platform]["account"] = acc.username or acc.label

    videos: dict[int, dict] = {}
    updated_at = None
    for p in live:
        clip = db.get(Clip, p.clip_id)
        if clip is None:
            continue
        snaps = snaps_by_pub.get(p.id, [])
        last = snaps[-1] if snaps else None
        plat = platforms[p.platform]
        plat["posts"] += 1
        # envio pela caixa de entrada do TikTok (mesmo marcado depois como publicado): o id e do envio, nao do
        # post, e o TikTok nunca devolve numeros para ele
        inbox = p.status == "sent_to_inbox" or (p.platform == "tiktok" and not (p.external_id or "").isdigit())
        if inbox:
            plat["inbox"] += 1
        if last is not None:
            plat["with_metrics"] += 1
            for c in COUNTERS:
                plat[c] += getattr(last, c) or 0
            for k, v in (last.extra or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    extra_sum[p.platform][k] += v
                    extra_n[p.platform][k] += 1
            if updated_at is None or last.collected_at > updated_at:
                updated_at = last.collected_at

        # curva: ultimo valor de cada dia, repetido para frente ate a proxima coleta
        per_day: dict[str, int] = {}
        for s in snaps:
            if s.views is not None:
                per_day[_local_day(s.collected_at, tz)] = s.views
        running = 0
        for d in day_list:
            running = per_day.get(d, running)
            series[p.platform][index[d]] += running

        # historico do video: no maximo um ponto por hora
        history: list[list] = []
        last_key = None
        for s in snaps:
            if s.views is None:
                continue
            key = s.collected_at.strftime("%Y%m%d%H")
            if key == last_key and history:
                history[-1] = [s.collected_at, s.views]
            else:
                history.append([s.collected_at, s.views])
            last_key = key

        v = videos.setdefault(clip.id, {
            "clip_id": clip.id, "title": clip.title or p.title or f"Corte {clip.id}",
            "has_cover": bool(clip.cover_path), "rendered_at": clip.rendered_at,
            "first_published_at": p.published_at, "views": 0, "likes": 0, "comments": 0, "shares": 0,
            "platforms": {},
        })
        v["first_published_at"] = min(v["first_published_at"], p.published_at)
        v["platforms"][p.platform] = {
            "publication_id": p.id, "status": "sent_to_inbox" if inbox and last is None else p.status,
            "url": p.external_url or "", "published_at": p.published_at, "scheduled_at": p.scheduled_at,
            "views": last.views if last else None, "likes": last.likes if last else None,
            "comments": last.comments if last else None, "shares": last.shares if last else None,
            "extra": (last.extra or {}) if last else {}, "collected_at": last.collected_at if last else None,
            "history": history[-240:],
        }
        if last is not None:
            for c in COUNTERS:
                v[c] += getattr(last, c) or 0

    # rede ainda agendada de um video que ja saiu em outra: aparece como "agendado" na linha dele
    for p in scheduled:
        if p.clip_id in videos and p.platform not in videos[p.clip_id]["platforms"]:
            videos[p.clip_id]["platforms"][p.platform] = {
                "publication_id": p.id, "status": p.status, "url": "", "published_at": None,
                "scheduled_at": p.scheduled_at, "views": None, "likes": None, "comments": None, "shares": None,
                "extra": {}, "collected_at": None, "history": []}

    plat_out = []
    for k in DASH_PLATFORMS:
        extra = {name: (round(total / max(1, extra_n[k][name]), 1) if name in AVERAGED else total)
                 for name, total in extra_sum[k].items()}
        plat_out.append({**platforms[k], "extra": extra})

    totals = {c: sum(pl[c] for pl in plat_out) for c in COUNTERS}
    totals.update(videos=len(videos), posts=sum(pl["posts"] for pl in plat_out), scheduled=len(scheduled))
    next_post = min((p.scheduled_at for p in scheduled if p.scheduled_at), default=None)
    return {
        "days": days, "updated_at": updated_at, "next_post_at": next_post,
        "totals": totals, "platforms": plat_out,
        "series": {"dates": day_list, **series},
        "videos": sorted(videos.values(), key=lambda v: (v["views"], v["first_published_at"]), reverse=True),
    }
