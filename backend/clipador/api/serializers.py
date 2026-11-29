"""Conversao dos modelos para JSON. Tokens e caminhos internos nunca sao expostos."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ..models import (Account, Clip, EditingProfile, Job, Notification, Project, Publication, ReferenceVideo,
                      Video)
from ..pipeline import STAGES, prefs_of
from ..profiles import MOMENT_KINDS, PROFILE_NAMES, effective_values, features_used
from ..publish.base import PLATFORMS


def iso(dt: datetime | None) -> str | None:
    """Datas saem em ISO 8601 UTC com 'Z'; o navegador converte para o fuso escolhido."""
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def project_out(p: Project, counts: dict | None = None) -> dict:
    brand = dict(p.brand or {})
    brand["has_logo"] = bool(brand.get("logo_path") and Path(brand["logo_path"]).exists())
    brand.pop("logo_path", None)
    return {"id": p.id, "name": p.name, "game": p.game, "channel_name": p.channel_name, "niche": p.niche,
            "audience": p.audience, "language": p.language, "tone": p.tone, "mode": p.mode,
            "prefs": prefs_of(p), "brand": brand, "created_at": iso(p.created_at), **(counts or {})}


def video_out(v: Video, clip_count: int | None = None) -> dict:
    return {
        "id": v.id, "project_id": v.project_id, "title": v.title, "source_type": v.source_type,
        "source_url": v.source_url if v.source_type == "url" else "", "original_filename": v.original_filename,
        "size_bytes": v.size_bytes, "duration": v.duration, "width": v.width, "height": v.height, "fps": v.fps,
        "has_audio": v.has_audio, "language": v.language, "language_confidence": v.language_confidence,
        "game": v.game, "game_confidence": v.game_confidence, "game_source": v.game_source,
        "rights_confirmed": v.rights_confirmed, "status": v.status, "stage": v.stage, "progress": v.progress,
        "error": v.error, "facecam": v.facecam, "summary": v.summary or {}, "created_at": iso(v.created_at),
        "stages": [{"key": k, "label": label} for k, label in STAGES],
        "has_file": bool(v.path and Path(v.path).exists()), "clip_count": clip_count,
    }


def _part(plan: dict, key: str) -> dict:
    """Parte do plano que deve ser um objeto. Um corte gravado com outro tipo ali (antes de o PATCH conferir os
    tipos) sai sem ela na lista, em vez de derrubar a lista inteira de cortes."""
    value = plan.get(key)
    return value if isinstance(value, dict) else {}


def clip_out(c: Clip, full: bool = False) -> dict:
    plan = c.plan if isinstance(c.plan, dict) else {}
    out = {
        "id": c.id, "video_id": c.video_id, "project_id": c.project_id, "start": c.start, "end": c.end,
        "duration": round(c.end - c.start, 2), "output_duration": c.output_duration, "title": c.title,
        "kind": c.kind, "kind_label": MOMENT_KINDS.get(c.kind, c.kind), "reason": c.reason, "score": c.score,
        "signals": c.signals or {}, "profile_key": c.profile_key,
        "profile_name": PROFILE_NAMES.get(c.profile_key, c.profile_key), "profile_reason": c.profile_reason,
        "status": c.status, "approval": c.approval, "error": c.error, "variant_of": c.variant_of,
        "variant_label": c.variant_label, "format": plan.get("format", "vertical"), "layout": plan.get("layout", ""),
        "layout_reason": plan.get("layout_reason", ""), "has_output": bool(c.output_path and Path(c.output_path).exists()),
        "has_cover": bool(c.cover_path and Path(c.cover_path).exists()),
        "rendered_at": iso(c.rendered_at), "created_at": iso(c.created_at), "meta": c.meta or {},
        "hook_text": _part(plan, "hook").get("text", ""),
        "caption_style": _part(plan, "captions").get("style", ""),
    }
    if full:
        out["plan"] = plan
    return out


def reference_out(r: ReferenceVideo) -> dict:
    return {
        "id": r.id, "platform": r.platform, "external_id": r.external_id, "url": r.url, "title": r.title,
        "channel_title": r.channel_title, "channel_url": f"https://www.youtube.com/channel/{r.channel_id}",
        "published_at": iso(r.published_at), "duration": r.duration, "views": r.views, "likes": r.likes,
        "comments": r.comments, "channel_subs": r.channel_subs, "channel_median_views": r.channel_median_views,
        "views_per_day": r.views_per_day, "engagement_rate": r.engagement_rate, "outlier_ratio": r.outlier_ratio,
        "score": r.score, "score_parts": r.score_parts or {}, "game": r.game, "language": r.language,
        "scope": r.scope, "category": r.category, "category_name": PROFILE_NAMES.get(r.category, r.category),
        "category_source": r.category_source, "features": r.features or {}, "thumbnail_url": r.thumbnail_url,
        "fetched_at": iso(r.fetched_at), "analyzed_at": iso(r.analyzed_at),
    }


def profile_out(p: EditingProfile, references: list[ReferenceVideo] | None = None) -> dict:
    return {
        "id": p.id, "key": p.key, "name": p.name, "game": p.game, "language": p.language,
        "sample_size": p.sample_size, "analyzed_at": iso(p.analyzed_at), "updated_at": iso(p.updated_at),
        "values": effective_values(p, p.key), "base": p.base or {}, "derived": p.derived or {},
        "overrides": p.overrides or {}, "features": features_used(p, p.key),
        "references": [reference_out(r) for r in (references or [])],
    }


def account_out(a: Account) -> dict:
    return {
        "id": a.id, "platform": a.platform, "platform_name": PLATFORMS.get(a.platform, a.platform),
        "label": a.label, "username": a.username, "external_id": a.external_id, "status": a.status,
        "status_detail": a.status_detail, "project_id": a.project_id, "timezone": a.timezone,
        "daily_limit": a.daily_limit, "min_interval_minutes": a.min_interval_minutes, "slots": a.slots or [],
        "weekdays": a.weekdays or [], "auto_publish": a.auto_publish, "paused": a.paused,
        "options": a.options or {}, "scopes": a.scopes, "created_at": iso(a.created_at),
    }


def publication_out(p: Publication, clip: Clip | None = None, account: Account | None = None,
                    metrics: dict | None = None) -> dict:
    state = p.remote_state or {}
    return {
        "id": p.id, "clip_id": p.clip_id, "account_id": p.account_id, "platform": p.platform,
        "platform_name": PLATFORMS.get(p.platform, p.platform), "mode": p.mode, "title": p.title,
        "description": p.description, "hashtags": p.hashtags or [], "options": p.options or {},
        "scheduled_at": iso(p.scheduled_at), "status": p.status, "attempts": p.attempts,
        "last_error": p.last_error, "external_id": p.external_id, "external_url": p.external_url,
        "detail": state.get("detail", ""), "has_export": bool(state.get("export_dir")),
        "published_at": iso(p.published_at), "created_at": iso(p.created_at),
        "clip_title": clip.title if clip else "", "clip_has_cover": bool(clip and clip.cover_path),
        "account_label": (account.label or account.username) if account else "",
        "metrics": metrics,
    }


def job_out(j: Job) -> dict:
    return {"id": j.id, "type": j.type, "status": j.status, "progress": j.progress, "stage": j.stage,
            "error": j.error, "attempts": j.attempts, "max_attempts": j.max_attempts, "video_id": j.video_id,
            "clip_id": j.clip_id, "cancel_requested": j.cancel_requested, "created_at": iso(j.created_at),
            "started_at": iso(j.started_at), "finished_at": iso(j.finished_at), "run_after": iso(j.run_after)}


def notification_out(n: Notification) -> dict:
    return {"id": n.id, "level": n.level, "title": n.title, "body": n.body, "link": n.link, "read": n.read,
            "created_at": iso(n.created_at)}
