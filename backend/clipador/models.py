"""Modelos do banco. JSON e usado para planos de edicao e preferencias, que evoluem com frequencia."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, utcnow


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)


class Project(Base):
    __tablename__ = "projects"
    # AUTOINCREMENT: o id de um registro apagado nunca volta (pastas, tarefas e pacotes usam o id)
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    game: Mapped[str] = mapped_column(String(160), default="")
    channel_name: Mapped[str] = mapped_column(String(160), default="")
    niche: Mapped[str] = mapped_column(String(200), default="")
    audience: Mapped[str] = mapped_column(String(200), default="")
    language: Mapped[str] = mapped_column(String(12), default="pt")
    tone: Mapped[str] = mapped_column(String(200), default="")
    mode: Mapped[str] = mapped_column(String(20), default="review")  # review | auto
    prefs: Mapped[dict] = mapped_column(JSON, default=dict)
    brand: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    videos: Mapped[list[Video]] = relationship(back_populates="project", cascade="all, delete-orphan")


class Video(Base):
    __tablename__ = "videos"
    # AUTOINCREMENT: o id de um registro apagado nunca volta (pastas, tarefas e pacotes usam o id)
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    source_type: Mapped[str] = mapped_column(String(20), default="upload")  # upload | url | local
    source_url: Mapped[str] = mapped_column(Text, default="")
    original_filename: Mapped[str] = mapped_column(String(300), default="")
    path: Mapped[str] = mapped_column(Text, default="")
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    fps: Mapped[float] = mapped_column(Float, default=0.0)
    has_audio: Mapped[bool] = mapped_column(Boolean, default=True)
    language: Mapped[str] = mapped_column(String(12), default="")
    language_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    game: Mapped[str] = mapped_column(String(160), default="")
    game_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    game_source: Mapped[str] = mapped_column(String(20), default="")  # manual | project | ai | heuristic
    rights_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(40), default="")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(Text, default="")
    facecam: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="videos")
    clips: Mapped[list[Clip]] = relationship(back_populates="video", cascade="all, delete-orphan")


class Clip(Base):
    __tablename__ = "clips"
    # AUTOINCREMENT: o id de um registro apagado nunca volta (pastas, tarefas e pacotes usam o id)
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    start: Mapped[float] = mapped_column(Float)
    end: Mapped[float] = mapped_column(Float)
    title: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(40), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    score: Mapped[float] = mapped_column(Float, default=0.0)
    signals: Mapped[dict] = mapped_column(JSON, default=dict)
    profile_key: Mapped[str] = mapped_column(String(40), default="")
    profile_reason: Mapped[str] = mapped_column(Text, default="")
    plan: Mapped[dict] = mapped_column(JSON, default=dict)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="candidate", index=True)
    approval: Mapped[str] = mapped_column(String(20), default="pending")  # pending | approved | rejected
    output_path: Mapped[str] = mapped_column(Text, default="")
    cover_path: Mapped[str] = mapped_column(Text, default="")
    srt_path: Mapped[str] = mapped_column(Text, default="")
    output_duration: Mapped[float] = mapped_column(Float, default=0.0)
    render_hash: Mapped[str] = mapped_column(String(64), default="")
    content_hash: Mapped[str] = mapped_column(String(64), default="", index=True)
    variant_of: Mapped[int | None] = mapped_column(ForeignKey("clips.id", ondelete="SET NULL"), nullable=True)
    variant_label: Mapped[str] = mapped_column(String(80), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    rendered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    video: Mapped[Video] = relationship(back_populates="clips")


class ReferenceVideo(Base):
    """Somente dados publicos devolvidos pela API oficial. Nenhum arquivo de video e baixado."""

    __tablename__ = "reference_videos"
    __table_args__ = (UniqueConstraint("platform", "external_id", name="uq_reference_platform_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(20), default="youtube")
    external_id: Mapped[str] = mapped_column(String(40))
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    channel_id: Mapped[str] = mapped_column(String(40), default="")
    channel_title: Mapped[str] = mapped_column(String(200), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    channel_subs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    channel_median_views: Mapped[float | None] = mapped_column(Float, nullable=True)
    views_per_day: Mapped[float | None] = mapped_column(Float, nullable=True)
    engagement_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    outlier_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    score_parts: Mapped[dict] = mapped_column(JSON, default=dict)
    game: Mapped[str] = mapped_column(String(160), default="", index=True)
    language: Mapped[str] = mapped_column(String(12), default="")
    scope: Mapped[str] = mapped_column(String(20), default="game")  # game | similar | genre
    category: Mapped[str] = mapped_column(String(40), default="")
    category_source: Mapped[str] = mapped_column(String(20), default="")
    features: Mapped[dict] = mapped_column(JSON, default=dict)
    thumbnail_url: Mapped[str] = mapped_column(Text, default="")
    query: Mapped[str] = mapped_column(Text, default="")
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class EditingProfile(Base):
    __tablename__ = "editing_profiles"
    __table_args__ = (UniqueConstraint("key", "game", "language", name="uq_profile_scope"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(120))
    game: Mapped[str] = mapped_column(String(160), default="")
    language: Mapped[str] = mapped_column(String(12), default="")
    base: Mapped[dict] = mapped_column(JSON, default=dict)
    derived: Mapped[dict] = mapped_column(JSON, default=dict)
    overrides: Mapped[dict] = mapped_column(JSON, default=dict)
    reference_ids: Mapped[list] = mapped_column(JSON, default=list)
    sample_size: Mapped[int] = mapped_column(Integer, default=0)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("platform", "external_id", name="uq_account_platform_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(20))  # youtube | instagram | tiktok
    label: Mapped[str] = mapped_column(String(160), default="")
    external_id: Mapped[str] = mapped_column(String(120), default="")
    username: Mapped[str] = mapped_column(String(160), default="")
    token_enc: Mapped[str] = mapped_column(Text, default="")
    scopes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="connected")
    status_detail: Mapped[str] = mapped_column(Text, default="")
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    timezone: Mapped[str] = mapped_column(String(60), default="America/Sao_Paulo")
    daily_limit: Mapped[int] = mapped_column(Integer, default=3)
    min_interval_minutes: Mapped[int] = mapped_column(Integer, default=120)
    slots: Mapped[list] = mapped_column(JSON, default=list)  # ["12:00", "18:30"]
    weekdays: Mapped[list] = mapped_column(JSON, default=list)  # 0=segunda ... 6=domingo
    auto_publish: Mapped[bool] = mapped_column(Boolean, default=False)
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Publication(Base):
    __tablename__ = "publications"
    # AUTOINCREMENT: o id de um registro apagado nunca volta (pastas, tarefas e pacotes usam o id)
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_publication_dedupe"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("clips.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True, index=True)
    platform: Mapped[str] = mapped_column(String(20))
    mode: Mapped[str] = mapped_column(String(20), default="api")  # api | manual
    title: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list] = mapped_column(JSON, default=list)
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), default="scheduled", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str] = mapped_column(Text, default="")
    external_id: Mapped[str] = mapped_column(String(160), default="")
    external_url: Mapped[str] = mapped_column(Text, default="")
    remote_state: Mapped[dict] = mapped_column(JSON, default=dict)
    dedupe_key: Mapped[str] = mapped_column(String(160))
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MetricSnapshot(Base):
    __tablename__ = "metric_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    publication_id: Mapped[int] = mapped_column(ForeignKey("publications.id", ondelete="CASCADE"), index=True)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shares: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)


class Job(Base):
    """Fila persistente. O estado vive no banco, entao sobrevive a reinicializacoes."""

    __tablename__ = "jobs"
    # AUTOINCREMENT: o id de um registro apagado nunca volta (pastas, tarefas e pacotes usam o id)
    __table_args__ = (Index("ix_jobs_claim", "status", "run_after", "priority"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(60), index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued|running|succeeded|failed|cancelled
    priority: Mapped[int] = mapped_column(Integer, default=100)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    locked_by: Mapped[str] = mapped_column(String(80), default="")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    stage: Mapped[str] = mapped_column(String(200), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    error_detail: Mapped[str] = mapped_column(Text, default="")
    dedupe_key: Mapped[str] = mapped_column(String(200), default="", index=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    video_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    clip_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    level: Mapped[str] = mapped_column(String(20), default="info")  # info | warning | action
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str] = mapped_column(String(300), default="")
    dedupe_key: Mapped[str] = mapped_column(String(200), default="", index=True)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UsageEvent(Base):
    """Consumo medido (tokens, cota da API, segundos de GPU) para estimar custos e aplicar limites."""

    __tablename__ = "usage_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    provider: Mapped[str] = mapped_column(String(60), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    unit: Mapped[str] = mapped_column(String(20), default="")
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class MusicTrack(Base):
    __tablename__ = "music_tracks"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    path: Mapped[str] = mapped_column(Text)
    license_note: Mapped[str] = mapped_column(Text, default="")
    licensed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class LiveSession(Base):
    """Gravacao de uma live feita pelo programa (tela ou janela + som do computador), em trechos sobrepostos.

    `segments`: [{index, file, start, duration, state (open|processing|closed|discarded), video_id}] com `start` em
    segundos desde o inicio da gravacao. `marks`: veja docs/gravacao-contrato-v2.md, secao 1 ({n, t, before, after,
    label, source, client_id, status, score, video_id, error, at}); o "done" de sessoes antigas vale "extracted".
    """

    __tablename__ = "live_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    source_label: Mapped[str] = mapped_column(String(300), default="")
    # recording | orphan (o backend reiniciou e o programa ainda nao deu sinal) | stopped | interrupted
    status: Mapped[str] = mapped_column(String(20), default="recording", index=True)
    segment_seconds: Mapped[int] = mapped_column(Integer, default=600)
    overlap_seconds: Mapped[int] = mapped_column(Integer, default=90)
    elapsed: Mapped[float] = mapped_column(Float, default=0.0)
    segments: Mapped[list] = mapped_column(JSON, default=list)
    marks: Mapped[list] = mapped_column(JSON, default=list)
    # {"crop": {x, y, w, h} | None, "fps": 30}: area da live dentro da fonte (fracoes) e a taxa pedida. O
    # recorte e feito ao fechar cada parte (live.finalize_segment) e no recorte de cada momento marcado.
    capture: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    rights_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # ultimo sinal do programa (heartbeat, trecho ou marca): decide se uma sessao "orphan" ainda esta viva
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # hora UTC do instante 0 da gravacao (agora - elapsed, a menor estimativa vista); o chat ao vivo usa
    clock_anchor: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # chat ao vivo: {platform, channel, enabled, status (off|connecting|live|error), messages, suggestions, error}
    chat: Mapped[dict | None] = mapped_column(JSON, nullable=True)



class Story(Base):
    """Historia narrada da Fabrica de Historias (trazida do Clipador Pro Mark 3): roteiro escrito pela IA em
    capitulos com memoria narrativa, narracao por voz neural (Kokoro/Piper offline ou Edge-TTS online), video
    completo 16:9 com legenda e cortes verticais 9:16 nos momentos de suspense.

    `params`: o pedido (genero, premissa, voz, velocidade, minutos, cortes, fundo). `outputs`: {"full": {...},
    "cuts": [{n, path, start, end, hook, category, title, description}], "script": caminho do roteiro}."""

    __tablename__ = "stories"
    __table_args__ = ({"sqlite_autoincrement": True},)
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    # queued | running | done | failed | cancelled
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    synopsis: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[str] = mapped_column(Text, default="")
    outputs: Mapped[dict] = mapped_column(JSON, default=dict)
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    words: Mapped[int] = mapped_column(Integer, default=0)
    engine: Mapped[str] = mapped_column(String(120), default="")
    ai_model: Mapped[str] = mapped_column(String(120), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
