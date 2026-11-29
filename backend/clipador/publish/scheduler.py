"""Agendamento e execucao das publicacoes.

- Calendario por conta: horarios (slots), dias da semana, fuso, limite diario e intervalo minimo.
- Duplicidade: a chave unica (plataforma + conta + conteudo) impede publicar o mesmo arquivo duas vezes
  na mesma conta; variacoes do mesmo corte respeitam um intervalo minimo configuravel.
- Falhas: tentativas com backoff; erros que dependem de voce viram notificacao "precisa de acao".
- Nada e marcado como publicado sem a confirmacao da API da plataforma.
- Espera depois da live (preferencia `publish_delay_hours` do projeto): nenhum corte vai ao ar antes de
  video.created_at + espera (ex.: o Gaules so libera cortes 24 h depois do VOD).
- Corte longo horizontal (plan["format"] == "horizontal"): no YouTube e video comum, nao Short.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import storage
from ..config import get_settings
from ..db import session_scope, utcnow
from ..jobs.queue import FAILURE_HOOKS, JobContext, PermanentError, RetryLater, enqueue, handler
from ..media.ffmpeg import probe
from ..models import Account, Clip, MetricSnapshot, Project, Publication, Setting, Video
from ..notify import notify
from ..security import decrypt_json, encrypt_json
from . import instagram, tiktok, youtube
from .base import PLATFORMS, PublishError, PublishRequest, platform_label, validate_for_platform

ACCOUNT_CHECK_EVERY = timedelta(hours=2)

ACTIVE_STATUSES = ("pending_approval", "scheduled", "queued", "publishing", "published", "sent_to_inbox",
                   "needs_action", "ready_manual")
# ainda nao concluidas nem canceladas: podem ser enviadas (ou reenviadas com "Tentar de novo") a qualquer momento
OPEN_STATUSES = ("pending_approval", "scheduled", "queued", "publishing", "needs_action", "failed")


class ScheduleError(ValueError):
    pass


def get_setting(db: Session, key: str, default=None):
    row = db.get(Setting, key)
    return row.value if row is not None else default


def set_setting(db: Session, key: str, value) -> None:
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value


def to_utc(local: datetime, tz: str) -> datetime:
    return local.replace(tzinfo=ZoneInfo(tz)).astimezone(timezone.utc).replace(tzinfo=None)


def to_local(utc_naive: datetime, tz: str) -> datetime:
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tz))


def root_clip_id(clip: Clip) -> int:
    return clip.variant_of or clip.id


def dedupe_key(platform: str, account_id: int | None, clip: Clip) -> str:
    return f"{platform}:{account_id or 'manual'}:{clip.content_hash or f'clip{clip.id}'}"


def clip_format(clip: Clip | None) -> str:
    """'horizontal' para o corte longo 16:9 (video comum no YouTube); 'vertical' para os demais."""
    plan = (clip.plan or {}) if clip is not None else {}
    return "horizontal" if plan.get("format") == "horizontal" else "vertical"


# ----------------------------------------------------------------------------- espera depois da live
def publish_delay_hours(db: Session, clip: Clip) -> float:
    """Espera minima (h) entre a live e a publicacao, da preferencia do projeto (0 a 168; 0 = sem espera)."""
    from ..pipeline import prefs_of  # import tardio: pipeline importa este modulo ao terminar um render

    project = db.get(Project, clip.project_id)
    if project is None:
        return 0.0
    try:
        hours = float(prefs_of(project).get("publish_delay_hours") or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(168.0, hours))


def variant_min_days(project: Project | None) -> int:
    """Intervalo minimo (dias) entre versoes do mesmo corte na mesma conta. Um valor salvo com o tipo errado (antes
    de as preferencias serem conferidas na API) vale o padrao, em vez de impedir qualquer agendamento."""
    raw = ((project.prefs or {}) if project else {}).get("variant_min_days", 7)
    try:
        days = float(raw)
    except (TypeError, ValueError):
        return 7
    if days != days or days in (float("inf"), float("-inf")):
        return 7
    return int(max(0, min(90, days)))


def earliest_publish_at(db: Session, clip: Clip) -> datetime | None:
    """Primeiro horario (UTC) em que o corte pode ir ao ar, ou None se o projeto nao exige espera.

    Conta a partir da entrada da live no Clipador (video.created_at), o momento mais proximo do fim do VOD que o
    programa conhece.
    """
    hours = publish_delay_hours(db, clip)
    if hours <= 0:
        return None
    video = db.get(Video, clip.video_id)
    base = (video.created_at if video is not None else None) or clip.created_at or utcnow()
    return base + timedelta(hours=hours)


def publish_window_problem(db: Session, clip: Clip, when_utc: datetime, tz: str = "America/Sao_Paulo") -> str:
    """'' se o horario respeita a espera do projeto; senao, o motivo em portugues (com a primeira data valida)."""
    earliest = earliest_publish_at(db, clip)
    if earliest is None or when_utc >= earliest:
        return ""
    hours = publish_delay_hours(db, clip)
    return (f"Este projeto só libera cortes {f'{hours:g}'.replace('.', ',')} h depois da live (espera mínima definida nas preferências do "
            f"projeto, para respeitar a regra do streamer). Este corte pode ser publicado a partir de "
            f"{to_local(earliest, tz):%d/%m/%Y às %H:%M}.")


# ----------------------------------------------------------------------------- calendario
def _taken(db: Session, account: Account) -> list[datetime]:
    rows = db.scalars(select(Publication.scheduled_at).where(
        Publication.account_id == account.id, Publication.scheduled_at.is_not(None),
        Publication.status.in_(("pending_approval", "scheduled", "queued", "publishing", "published",
                                "sent_to_inbox", "needs_action")))).all()
    return [r for r in rows if r is not None]


def _day_count(taken: list[datetime], day_local, tz: str) -> int:
    return sum(1 for t in taken if to_local(t, tz).date() == day_local)


def slot_allowed(db: Session, account: Account, when_utc: datetime, *, ignore_id: int | None = None,
                 clip: Clip | None = None) -> str:
    """Devolve '' se o horario respeita as regras da conta, ou o motivo da recusa.

    Com `clip` (ou com `ignore_id`, a publicacao que esta sendo remarcada), tambem confere a espera do projeto
    depois da live.
    """
    tz = account.timezone or "America/Sao_Paulo"
    if clip is None and ignore_id is not None:
        moving = db.get(Publication, ignore_id)
        clip = db.get(Clip, moving.clip_id) if moving is not None else None
    if clip is not None:
        reason = publish_window_problem(db, clip, when_utc, tz)
        if reason:
            return reason
    q = select(Publication).where(
        Publication.account_id == account.id, Publication.scheduled_at.is_not(None),
        Publication.status.in_(("pending_approval", "scheduled", "queued", "publishing", "published",
                                "sent_to_inbox", "needs_action")))
    rows = [p for p in db.scalars(q).all() if p.id != ignore_id]
    day = to_local(when_utc, tz).date()
    same_day = [p for p in rows if to_local(p.scheduled_at, tz).date() == day]
    if account.daily_limit and len(same_day) >= account.daily_limit:
        return f"Limite de {account.daily_limit} {'publicação' if account.daily_limit == 1 else 'publicações'} por dia desta conta já atingido em {day:%d/%m}."
    gap = timedelta(minutes=account.min_interval_minutes or 0)
    for p in rows:
        if abs(p.scheduled_at - when_utc) < gap:
            return (f"Há outra publicação a menos de {account.min_interval_minutes} min "
                    f"({to_local(p.scheduled_at, tz):%d/%m %H:%M}).")
    return ""


def next_slot(db: Session, account: Account, after: datetime | None = None, *, clip: Clip | None = None,
              ignore_id: int | None = None) -> datetime:
    """Proximo horario livre (UTC) segundo os slots, dias, limite diario e intervalo minimo da conta.

    Com `clip`, comeca a procurar so depois da espera do projeto (publish_delay_hours). `ignore_id` e a
    publicacao que esta sendo remarcada: o horario antigo dela nao conta como ocupado.
    """
    tz = account.timezone or "America/Sao_Paulo"
    if clip is not None:
        earliest = earliest_publish_at(db, clip)
        if earliest is not None and (after is None or after < earliest):
            after = earliest
    now = utcnow()
    start = max(after or now, now + timedelta(minutes=3))
    slots = sorted(s for s in (account.slots or []) if isinstance(s, str) and ":" in s) or ["12:00", "18:00"]
    weekdays = set(account.weekdays or range(7))
    base_local = to_local(start, tz)
    for day_offset in range(0, 90):
        day = (base_local + timedelta(days=day_offset)).date()
        if day.weekday() not in weekdays:
            continue
        for s in slots:
            try:
                hh, mm = (int(x) for x in s.split(":")[:2])
            except ValueError:
                continue
            candidate = to_utc(datetime(day.year, day.month, day.day, hh, mm), tz)
            if candidate < start:
                continue
            if not slot_allowed(db, account, candidate, ignore_id=ignore_id):
                return candidate
    raise ScheduleError("Não há horário livre nos próximos 90 dias com as regras desta conta.")


# ----------------------------------------------------------------------------- criacao
def texts_for(clip: Clip, platform: str) -> tuple[str, str, list[str]]:
    meta = (clip.meta or {}).get(platform) or {}
    if platform == "youtube":
        return meta.get("title") or clip.title, meta.get("description", ""), list(meta.get("hashtags", []))
    return clip.title, meta.get("caption") or clip.title, list(meta.get("hashtags", []))


def create_publication(db: Session, clip: Clip, *, platform: str, account: Account | None,
                       when: datetime | None, mode: str = "api", title: str | None = None,
                       description: str | None = None, hashtags: list[str] | None = None,
                       options: dict | None = None, approved: bool = True) -> Publication:
    """Cria a publicacao com todas as verificacoes. `when` em UTC; None = proximo horario livre (ou agora no manual)."""
    if platform not in PLATFORMS:
        raise ScheduleError("Plataforma desconhecida.")
    if clip.status != "rendered" or not clip.output_path or not Path(clip.output_path).exists():
        raise ScheduleError("O corte ainda não foi renderizado.")
    if mode == "api":
        if account is None or account.platform != platform:
            raise ScheduleError("Selecione uma conta conectada desta plataforma.")
        if account.status != "connected":
            raise ScheduleError("A conta precisa ser reconectada antes de agendar.")
        problems = validate_for_platform(platform, probe(clip.output_path), fmt=clip_format(clip))
        if problems:
            raise ScheduleError("O arquivo não atende aos requisitos da plataforma: " + " ".join(problems))

    key = dedupe_key(platform, account.id if account else None, clip)
    if db.scalars(select(Publication).where(Publication.dedupe_key == key)).first():
        raise ScheduleError("Este corte já foi publicado ou está agendado para esta conta (bloqueio de duplicidade).")
    if account is not None:
        # A chave acima usa o conteudo do arquivo, que muda a cada novo render. Enquanto houver uma publicacao
        # deste corte em aberto nesta conta, uma segunda enviaria o mesmo arquivo duas vezes.
        open_same = db.scalars(select(Publication).where(
            Publication.clip_id == clip.id, Publication.account_id == account.id,
            Publication.status.in_(OPEN_STATUSES))).first()
        if open_same:
            raise ScheduleError("Este corte já tem uma publicação em aberto nesta conta. Tente de novo ou cancele "
                                "essa publicação antes de agendar outra.")

    # variacoes do mesmo corte na mesma conta: intervalo minimo para nao parecer repeticao. Um corte ja
    # publicado e renderizado de novo conta como variacao dele mesmo.
    project = db.get(Project, clip.project_id)
    min_days = variant_min_days(project)
    root = root_clip_id(clip)
    family = db.scalars(select(Clip.id).where((Clip.id == root) | (Clip.variant_of == root))).all()
    if account is not None:
        siblings = db.scalars(select(Publication).where(
            Publication.account_id == account.id, Publication.clip_id.in_(family),
            Publication.status.in_(ACTIVE_STATUSES))).all()
    else:
        siblings = []

    if when is None:
        # exportacao manual sem data: fica sem horario (nao entra no calendario); com conta, proximo horario livre
        # depois da espera do projeto
        when = next_slot(db, account, clip=clip) if account is not None else None
    else:
        # data escolhida (inclusive "publicar agora"): a espera depois da live vale tambem na exportacao manual
        reason = publish_window_problem(db, clip, when, (account.timezone if account else "") or "America/Sao_Paulo")
        if reason:
            raise ScheduleError(reason)
        if account is not None and mode == "api":
            reason = slot_allowed(db, account, when)
            if reason:
                raise ScheduleError(reason)
    for sib in siblings:
        ref = sib.published_at or sib.scheduled_at
        if ref and when is not None and abs(when - ref) < timedelta(days=min_days):
            raise ScheduleError(f"Outra versão deste mesmo corte está nesta conta a menos de {min_days} dias "
                                f"({ref:%d/%m/%Y}). Escolha outra data ou outra conta.")

    t, d, tags = texts_for(clip, platform)
    options = dict(options or {})
    search = ((clip.meta or {}).get("youtube") or {}).get("tags") if platform == "youtube" else None
    if search and "tags" not in options:
        # tags de busca do YouTube geradas com os textos (GTA 6: "nome gta 6", "cortes gta 6"...)
        options["tags"] = [str(x) for x in search if str(x).strip()][:30]
    pub = Publication(
        clip_id=clip.id, account_id=account.id if account else None, platform=platform, mode=mode,
        title=(title if title is not None else t)[:300], description=description if description is not None else d,
        hashtags=hashtags if hashtags is not None else tags, options=options or {}, scheduled_at=when,
        status=("ready_manual" if mode == "manual" else ("scheduled" if approved else "pending_approval")),
        dedupe_key=key)
    db.add(pub)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise ScheduleError("Este corte já está agendado para esta conta.") from exc
    if mode == "manual":
        build_manual_package(pub, clip)
    return pub


def build_manual_package(pub: Publication, clip: Clip) -> Path:
    """Pasta pronta para publicacao manual: video, capa e texto. Nao marca nada como publicado."""
    out = get_settings().data_dir / "exports" / f"pub_{pub.id}_{pub.platform}"
    # a pasta e refeita do zero: um pacote antigo (outro render, ou uma publicacao apagada que tinha o mesmo id)
    # nao pode deixar video, capa ou legenda de outro corte no pacote novo
    if out.exists() and not storage.remove_tree(out):
        raise ScheduleError("Não foi possível refazer o pacote de exportação: há um arquivo dele aberto em outro "
                            "programa. Feche-o e tente de novo.")
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(clip.output_path, out / f"clipador_{clip.id}.mp4")
    if clip.cover_path and Path(clip.cover_path).exists():
        shutil.copy(clip.cover_path, out / "capa.jpg")
    if clip.srt_path and Path(clip.srt_path).exists():
        shutil.copy(clip.srt_path, out / "legendas.srt")
    tags = " ".join(f"#{t}" for t in (pub.hashtags or []))
    (out / "texto.txt").write_text(
        f"Plataforma: {platform_label(pub.platform, clip_format(clip))}\n\nTítulo:\n{pub.title}\n\nDescrição/legenda:\n"
        f"{pub.description}\n\nHashtags:\n{tags}\n", encoding="utf-8")
    pub.remote_state = {**(pub.remote_state or {}), "export_dir": str(out)}
    return out


def manual_package_dir(pub: Publication) -> Path | None:
    """Pasta do pacote manual desta publicacao, so se estiver dentro de data/exports (nunca a pasta de trabalho)."""
    raw = str((pub.remote_state or {}).get("export_dir") or "").strip()
    if not raw:
        return None
    folder = Path(raw)
    root = (get_settings().data_dir / "exports").resolve()
    try:
        resolved = folder.resolve()
        resolved.relative_to(root)
    except (ValueError, OSError):
        return None
    if resolved == root or not resolved.is_dir():
        return None
    return resolved


def remove_manual_packages(pubs) -> None:
    """Apaga os pacotes manuais das publicacoes (ao excluir publicacao, corte, video ou projeto)."""
    for pub in pubs:
        folder = manual_package_dir(pub)
        if folder is not None:
            storage.remove_tree(folder)


def autopilot_schedule(db: Session, clip: Clip) -> list[Publication]:
    """Modo automatico: agenda o corte aprovado em todas as contas com publicacao automatica ligada."""
    if get_setting(db, "automation_paused", False):
        return []
    created: list[Publication] = []
    accounts = db.scalars(select(Account).where(Account.auto_publish.is_(True), Account.paused.is_(False),
                                                Account.status == "connected")).all()
    horizontal = (clip.plan or {}).get("format") == "horizontal"
    for acc in accounts:
        if acc.project_id not in (None, clip.project_id):
            continue
        if horizontal and acc.platform != "youtube":
            continue  # corte longo horizontal e video do YouTube; TikTok e Reels ficam so com os verticais
        try:
            created.append(create_publication(db, clip, platform=acc.platform, account=acc, when=None,
                                              options=dict(acc.options or {})))
        except ScheduleError as exc:
            notify(db, "warning", f"Corte não agendado em {acc.label or acc.username}", str(exc),
                   f"/clips/{clip.id}", f"autopilot:{clip.id}:{acc.id}")
    return created


# ----------------------------------------------------------------------------- execucao
def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(60, read=300, write=300), follow_redirects=False)


def load_token(account: Account, http: httpx.Client) -> dict:
    """Decifra e renova o token se preciso. Persiste o token novo."""
    token = decrypt_json(account.token_enc)
    module = {"youtube": youtube, "instagram": instagram, "tiktok": tiktok}[account.platform]
    fresh = module.ensure_token(token, http)
    if fresh != token:
        with session_scope() as db:
            acc = db.get(Account, account.id)
            if acc:
                acc.token_enc = encrypt_json(fresh)
    return fresh


def mark_account_expired(account_id: int, message: str) -> None:
    with session_scope() as db:
        acc = db.get(Account, account_id)
        if acc:
            acc.status, acc.status_detail = "expired", message[:500]
            notify(db, "action", f"Reconecte a conta {acc.label or acc.username} ({PLATFORMS[acc.platform]})",
                   message, "/contas", f"account-expired:{acc.id}")


@handler("publication.publish", lane="light", max_attempts=4)
def publish_job(ctx: JobContext) -> None:
    pub_id = int(ctx.payload["publication_id"])
    early: Exception | None = None  # excecoes sao levantadas fora da transacao para nao desfazer o status
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        if pub is None:
            return
        if pub.status in ("published", "sent_to_inbox", "cancelled", "ready_manual"):
            return  # idempotente: nunca publica duas vezes
        clip = db.get(Clip, pub.clip_id)
        acc = db.get(Account, pub.account_id) if pub.account_id else None
        if clip is None or not clip.output_path or not Path(clip.output_path).exists():
            pub.status, pub.last_error = "failed", "O arquivo do corte não existe mais."
            early = PermanentError(pub.last_error)
        elif acc is None:
            pub.status, pub.last_error = "needs_action", "A conta desta publicação foi desconectada."
            early = PermanentError(pub.last_error, needs_action=True)
        elif get_setting(db, "automation_paused", False) or acc.paused:
            pub.status = "scheduled"
            early = RetryLater("Automação pausada", 300)
        elif (earliest := earliest_publish_at(db, clip)) is not None and utcnow() < earliest:
            # ex.: "Tentar de novo" antes do fim da espera do projeto: o envio aguarda, nao vai antes da hora
            pub.status = "scheduled"
            wait = int((earliest - utcnow()).total_seconds()) + 5
            early = RetryLater("Aguardando a espera mínima do projeto depois da live.", min(wait, 6 * 3600))
        else:
            tz = acc.timezone or "America/Sao_Paulo"
            today = to_local(utcnow(), tz).date()
            done_today = [p for p in db.scalars(select(Publication).where(
                Publication.account_id == acc.id, Publication.status.in_(("published", "sent_to_inbox")),
                Publication.published_at.is_not(None))).all() if to_local(p.published_at, tz).date() == today]
            if acc.daily_limit and len(done_today) >= acc.daily_limit:
                pub.status = "scheduled"
                early = RetryLater(f"Limite diário da conta atingido ({acc.daily_limit}).", 3600)
        if early is None:
            pub.status = "publishing"
            pub.attempts += 1
            platform, account_id, ig_id = pub.platform, acc.id, acc.external_id
            options = {**(acc.options or {}), **(pub.options or {})}
            req = PublishRequest(video_path=Path(clip.output_path),
                                 cover_path=Path(clip.cover_path) if clip.cover_path else None,
                                 title=pub.title, description=pub.description, hashtags=list(pub.hashtags or []),
                                 options=options, duration=clip.output_duration,
                                 cover_offset_s=float((clip.plan or {}).get("cover_t", 1.0)),
                                 fmt=clip_format(clip))
            label = platform_label(platform, req.fmt)
            state = dict(pub.remote_state or {})
            acc_snapshot = Account(id=acc.id, platform=acc.platform, token_enc=acc.token_enc)
            clip_title = clip.title
    if early is not None:
        raise early

    def save_state(new_state: dict) -> None:
        state.clear()
        state.update(new_state)
        with session_scope() as db2:
            p = db2.get(Publication, pub_id)
            if p:
                p.remote_state = dict(new_state)

    def progress(fraction: float, label: str) -> None:
        ctx.progress(fraction, label)

    try:
        problems = validate_for_platform(platform, probe(req.video_path), fmt=req.fmt)
        if problems:
            raise PublishError("Arquivo fora dos requisitos: " + " ".join(problems), needs_action=True)
        with _client() as http:
            token = load_token(acc_snapshot, http)
            ctx.progress(0.02, f"Publicando em {label}", force=True)
            if platform == "youtube":
                from ..ai.llm import record_usage, usage_since

                if usage_since("youtube_upload_calls", 24) >= get_settings().youtube_upload_daily_calls:
                    raise PublishError("Limite diário local de envios ao YouTube atingido.", retryable=True,
                                       retry_after=3 * 3600)
                if not state.get("session_uri") and not state.get("video_id"):
                    record_usage("youtube_upload_calls", "youtube", 1, "chamadas")
                result = youtube.publish(token, req, state, save_state, progress, http)
                if options.get("set_thumbnail") and req.cover_path and req.cover_path.exists():
                    warn = youtube.set_thumbnail(token, result.external_id, req.cover_path, http)
                    if warn:
                        result.detail = (result.detail + " " + warn).strip()
            elif platform == "instagram":
                result = instagram.publish(token, ig_id, req, state, save_state, progress, http)
            else:
                result = tiktok.publish(token, req, state, save_state, progress, http)
    except PublishError as exc:
        _on_publish_error(ctx, pub_id, account_id, clip_title, exc)
        return
    except httpx.HTTPError as exc:
        _on_publish_error(ctx, pub_id, account_id, clip_title,
                          PublishError(f"Falha de conexão: {exc}", retryable=True))
        return

    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        if pub is None:
            return
        pub.status = result.status
        pub.external_id, pub.external_url = result.external_id, result.url
        pub.remote_state = {**state, **result.state, "detail": result.detail}
        pub.published_at, pub.last_error = utcnow(), ""
        if result.status == "sent_to_inbox":
            caption = str(result.state.get("caption") or "")
            notify(db, "action", f"Conclua no app do TikTok: “{clip_title}”",
                   f"{result.detail}\n\nLegenda:\n{caption}" if caption else result.detail,
                   "/publicacoes", f"tiktok-inbox:{pub.id}")
        elif result.state.get("caption_missing"):
            notify(db, "action", f"Instagram publicou sem legenda: “{clip_title}”",
                   f"{result.detail}\n\nLegenda:\n{result.state.get('caption', '')}".strip(), "/publicacoes",
                   f"ig-caption:{pub.id}")
        else:
            notify(db, "info", f"Publicado em {label}: “{clip_title}”",
                   result.url or result.detail, "/publicacoes", f"published:{pub.id}")


def _on_publish_error(ctx: JobContext, pub_id: int, account_id: int, clip_title: str, exc: PublishError) -> None:
    message = str(exc)
    if exc.auth:
        mark_account_expired(account_id, message)
    final = not exc.retryable or ctx.attempts >= ctx.max_attempts
    with session_scope() as db:
        pub = db.get(Publication, pub_id)
        if pub:
            pub.last_error = message[:1000]
            if exc.account:
                # retomada automatica quando a checagem das contas voltar a passar (check_accounts)
                pub.remote_state = {**(pub.remote_state or {}), "account_issue": True}
            if exc.retryable and not final:
                pub.status = "scheduled"
            else:
                pub.status = "needs_action" if (exc.needs_action or exc.auth) else "failed"
                notify(db, "action" if pub.status == "needs_action" else "warning",
                       f"Publicação não concluída: “{clip_title}”",
                       message + " Você pode tentar de novo ou exportar para publicação manual.",
                       "/publicacoes", f"pub-failed:{pub.id}")
    if exc.retryable and not final:
        if exc.retry_after:
            raise RetryLater(message, exc.retry_after)
        raise RuntimeError(message)  # entra no backoff normal da fila


def _publish_failure_hook(ctx: JobContext, status: str, message: str, needs_action: bool) -> None:
    """A tarefa de envio terminou cancelada ou com falha sem deixar o desfecho na publicacao.

    Acontece quando a tarefa e cancelada na lista de tarefas, falha com um erro inesperado na ultima
    tentativa ou e interrompida pelo encerramento do programa. Sem isto a publicacao ficaria "enviando"
    para sempre, com todas as acoes bloqueadas.
    """
    if ctx.type != "publication.publish":
        return
    with session_scope() as db:
        pub = db.get(Publication, int(ctx.payload.get("publication_id") or 0))
        if pub is None or pub.status not in ("queued", "publishing"):
            return  # PublishError e PermanentError ja deixaram o estado certo
        if status == "cancelled" and pub.status == "queued":
            pub.status = "scheduled"  # cancelada antes de comecar: nada foi enviado, volta ao agendador
            return
        # remote_state fica como esta: "Tentar de novo" retoma o mesmo envio em vez de mandar outro
        pub.status = "failed"
        pub.last_error = ("Envio interrompido antes da confirmação da plataforma. Confira na plataforma antes de "
                          "publicar de novo." if status == "cancelled"
                          else (message or "Falha inesperada no envio."))[:1000]
        clip = db.get(Clip, pub.clip_id)
        notify(db, "warning", f"Publicação não concluída: “{clip.title if clip else pub.title}”",
               pub.last_error + " Você pode tentar de novo ou exportar para publicação manual.",
               "/publicacoes", f"pub-failed:{pub.id}")


FAILURE_HOOKS.append(_publish_failure_hook)


# ----------------------------------------------------------------------------- saude das contas
def resume_account_publications(db: Session, account_id: int) -> int:
    """Reagenda as publicacoes que pararam por problema da conta (ja resolvido). Devolve quantas."""
    pubs = db.scalars(select(Publication).where(Publication.account_id == account_id,
                                                Publication.status == "needs_action")).all()
    n = 0
    for p in pubs:
        if (p.remote_state or {}).get("account_issue"):
            p.remote_state = {k: v for k, v in (p.remote_state or {}).items() if k != "account_issue"}
            p.status, p.last_error = "scheduled", ""
            p.scheduled_at = max(p.scheduled_at or utcnow(), utcnow())
            n += 1
    return n


@handler("accounts.check", lane="light", max_attempts=2)
def check_accounts(ctx: JobContext) -> None:
    """Confere cada conta conectada sem publicar nada, para o problema aparecer antes do horario do envio."""
    with session_scope() as db:
        accounts = [Account(id=a.id, platform=a.platform, token_enc=a.token_enc, external_id=a.external_id,
                            label=a.label, username=a.username)
                    for a in db.scalars(select(Account).where(Account.status == "connected")).all()]
    for i, acc in enumerate(accounts):
        name = f"{acc.label or acc.username} ({PLATFORMS[acc.platform]})"
        try:
            with _client() as http:
                token = load_token(acc, http)
                if acc.platform == "youtube":
                    warnings = youtube.check(token, http)
                elif acc.platform == "instagram":
                    warnings = instagram.check(token, acc.external_id, http)
                else:
                    warnings = tiktok.check(token, http)
        except PublishError as exc:
            if exc.auth:
                mark_account_expired(acc.id, str(exc))
            elif exc.needs_action or exc.account:
                with session_scope() as db:
                    row = db.get(Account, acc.id)
                    if row:
                        row.status_detail = str(exc)[:500]
                    notify(db, "action", f"Conta com problema: {name}", str(exc), "/contas",
                           f"account-check:{acc.id}")
            continue  # erro passageiro (rede, limite): a proxima checagem tenta de novo
        except httpx.HTTPError:
            continue
        with session_scope() as db:
            row = db.get(Account, acc.id)
            if row:
                row.status_detail = ""
            resumed = resume_account_publications(db, acc.id)
            if resumed:
                notify(db, "info", f"Conta de volta: {name}",
                       f"{resumed} publicação(ões) parada(s) por causa da conta voltaram para a fila.",
                       "/publicacoes", f"account-ok:{acc.id}:{utcnow():%Y%m%d%H}")
            for w in warnings:
                notify(db, "action", f"Reconecte em breve: {name}", w, "/contas",
                       f"account-warn:{acc.id}:{utcnow():%Y%m%d}")
        ctx.progress((i + 1) / max(1, len(accounts)), "Conferindo as contas")


# ----------------------------------------------------------------------------- metricas
TIKTOK_UNLINKED = ("published", "sent_to_inbox", "ready_manual")


def resolve_tiktok_inbox(since: datetime) -> int:
    """Liga ao post de verdade os envios do TikTok que o Clipador nao publicou sozinho.

    - caixa de entrada: o video so vira post quando a pessoa conclui no app;
    - "pronto para postar manualmente": agendado a mao no TikTok Studio.
    O TikTok nao diz qual post saiu de qual envio; o elo e a legenda (que comeca com o titulo do corte) e o
    horario. Ao achar o post, a publicacao fica como publicada, com o link e as metricas do post, e chega um
    aviso. Devolve quantas publicacoes foram ligadas."""
    now = utcnow()
    with session_scope() as db:
        pubs = db.scalars(select(Publication).where(
            Publication.platform == "tiktok", Publication.status.in_(TIKTOK_UNLINKED),
            Publication.created_at >= since)).all()
        tiktok_accounts = db.scalars(select(Account).where(Account.platform == "tiktok")).all()
        connected = [a for a in tiktok_accounts if a.status == "connected"]
        # postagem manual pode estar sem conta: com uma conta do TikTok so, e ela
        fallback = connected[0].id if len(connected) == 1 else None
        pending: dict[int, list[dict]] = {}
        taken: dict[int, set[str]] = {}
        for p in pubs:
            acc_id = p.account_id or fallback
            if acc_id is None:
                continue
            if (p.external_id or "").isdigit():
                taken.setdefault(acc_id, set()).add(p.external_id)  # post ja ligado a outra publicacao
                continue
            if p.status == "ready_manual" and (p.scheduled_at is None or p.scheduled_at > now + timedelta(minutes=5)):
                continue  # agendado no TikTok Studio: so conferir depois do horario
            pending.setdefault(acc_id, []).append(
                {"id": p.id, "title": p.title, "sent_ts": int(p.created_at.replace(tzinfo=timezone.utc).timestamp())})
        accounts = {a.id: Account(id=a.id, platform=a.platform, token_enc=a.token_enc, status=a.status)
                    for a in tiktok_accounts if a.id in pending}
    linked = 0
    for acc_id, items in pending.items():
        acc = accounts.get(acc_id)
        if acc is None or acc.status != "connected":
            continue
        try:
            with _client() as http:
                token = load_token(acc, http)
                videos = tiktok.list_videos(token, http, min(i["sent_ts"] for i in items) - 600)
        except PublishError as exc:
            if exc.auth:
                mark_account_expired(acc_id, str(exc))
            continue
        except httpx.HTTPError:
            continue
        videos = [v for v in videos if str(v.get("id") or "") not in taken.get(acc_id, set())]
        found = tiktok.match_inbox_posts(items, videos)
        if not found:
            continue
        with session_scope() as db:
            for pid, v in found.items():
                p = db.get(Publication, pid)
                if p is None or p.status not in TIKTOK_UNLINKED or (p.external_id or "").isdigit():
                    continue
                was = p.status
                created = datetime.fromtimestamp(int(v.get("create_time") or 0), tz=timezone.utc).replace(tzinfo=None)
                how = {"sent_to_inbox": "concluído no app do TikTok", "ready_manual": "agendado no TikTok Studio"}
                p.remote_state = {**(p.remote_state or {}), "publish_id": p.external_id or None,
                                  "detail": f"Conferido sozinho: o post {how.get(was, 'do TikTok')} está no ar."}
                p.external_id = str(v["id"])
                p.external_url = tiktok.clean_share_url(v.get("share_url", "")) or p.external_url
                p.account_id = p.account_id or acc_id
                p.status, p.last_error = "published", ""
                if created.year > 2000:
                    p.published_at = created
                elif p.published_at is None:
                    p.published_at = utcnow()
                if was != "published":
                    clip = db.get(Clip, p.clip_id)
                    notify(db, "info", f"Postado no TikTok: “{clip.title if clip else p.title}”",
                           p.external_url, "/metricas", f"published:{p.id}")
                linked += 1
    return linked


def tiktok_waiting(db: Session) -> bool:
    """Ha envio do TikTok cujo horario ja passou e que ainda nao foi achado no perfil?"""
    now = utcnow()
    return db.scalar(select(Publication.id).where(
        Publication.platform == "tiktok", Publication.status.in_(("sent_to_inbox", "ready_manual")),
        Publication.created_at >= now - timedelta(days=7),
        (Publication.scheduled_at.is_(None)) | (Publication.scheduled_at <= now)).limit(1)) is not None


@handler("tiktok.verify", lane="light", max_attempts=1)
def verify_tiktok(ctx: JobContext) -> None:
    """Confere no perfil do TikTok se os posts agendados no Studio ou concluidos da caixa de entrada saíram."""
    if resolve_tiktok_inbox(utcnow() - timedelta(days=60)):
        # achou post novo: numeros ja, sem esperar a proxima rodada
        with session_scope() as db:
            enqueue(db, "metrics.collect", {"recent": True}, dedupe_key="metrics.collect.recent", priority=110)


# posts novos mudam rapido: os das ultimas 48 h sao coletados a cada 15 min; os demais, a cada hora
RECENT_WINDOW, RECENT_EVERY = timedelta(hours=48), timedelta(minutes=15)


@handler("metrics.collect", lane="light", max_attempts=2)
def collect_metrics(ctx: JobContext) -> None:
    """Coleta metricas dos PROPRIOS videos publicados nos ultimos 60 dias (com {"recent": true}, so dos
    publicados nas ultimas 48 h)."""
    since = utcnow() - timedelta(days=60)
    resolve_tiktok_inbox(since)
    if (getattr(ctx, "payload", None) or {}).get("recent"):
        since = utcnow() - RECENT_WINDOW
    with session_scope() as db:
        pubs = db.scalars(select(Publication).where(
            Publication.status == "published", Publication.external_id != "",
            Publication.published_at >= since, Publication.account_id.is_not(None))).all()
        by_account: dict[int, list[tuple[int, str]]] = {}
        for p in pubs:
            by_account.setdefault(p.account_id, []).append((p.id, p.external_id))
        accounts = {a.id: Account(id=a.id, platform=a.platform, token_enc=a.token_enc, status=a.status)
                    for a in db.scalars(select(Account).where(Account.id.in_(list(by_account) or [0]))).all()}
    done = 0
    for acc_id, items in by_account.items():
        acc = accounts.get(acc_id)
        if acc is None or acc.status != "connected":
            continue
        module = {"youtube": youtube, "instagram": instagram, "tiktok": tiktok}[acc.platform]
        try:
            with _client() as http:
                token = load_token(acc, http)
                data = module.fetch_metrics(token, [ext for _, ext in items], http)
        except PublishError as exc:
            if exc.auth:
                mark_account_expired(acc_id, str(exc))
            continue
        except httpx.HTTPError:
            continue
        with session_scope() as db:
            for pid, ext in items:
                m = data.get(ext)
                if not m:
                    continue
                prev = db.scalars(select(MetricSnapshot).where(MetricSnapshot.publication_id == pid)
                                  .order_by(MetricSnapshot.collected_at.desc()).limit(1)).first()
                same = prev is not None and all(getattr(prev, c) == m.get(c)
                                                for c in ("views", "likes", "comments", "shares"))
                if same and utcnow() - prev.collected_at < timedelta(hours=12):
                    continue  # nada mudou: nao repete a mesma coleta a cada hora
                db.add(MetricSnapshot(publication_id=pid, views=m.get("views"), likes=m.get("likes"),
                                      comments=m.get("comments"), shares=m.get("shares"),
                                      extra=m.get("extra") or {}))
        done += 1
        ctx.progress(done / max(1, len(by_account)), "Coletando métricas")


# ----------------------------------------------------------------------------- ciclo do agendador
def _due(db: Session, name: str, every: timedelta) -> bool:
    last = get_setting(db, f"last_run:{name}")
    now = utcnow()
    if last:
        try:
            if now - datetime.fromisoformat(last) < every:
                return False
        except ValueError:
            pass
    set_setting(db, f"last_run:{name}", now.isoformat())
    return True


def tick() -> dict:
    """Chamado periodicamente pelo worker. Tudo aqui e idempotente."""
    from ..jobs.queue import recover_stale

    out = {"recovered": recover_stale(), "queued": 0}
    with session_scope() as db:
        paused = bool(get_setting(db, "automation_paused", False))
        if not paused:
            now = utcnow()
            due = db.scalars(select(Publication).where(
                Publication.status == "scheduled", Publication.mode == "api",
                Publication.scheduled_at <= now).order_by(Publication.scheduled_at)).all()
            sent_now: set[int] = set()  # contas que ja tem uma publicacao saindo nesta rodada
            moved: dict[int, list[datetime]] = {}
            for pub in due:
                acc = db.get(Account, pub.account_id) if pub.account_id else None
                if acc is None or acc.paused:
                    continue
                clip = db.get(Clip, pub.clip_id)
                if clip is None or clip.approval != "approved":
                    continue
                earliest = earliest_publish_at(db, clip)
                if earliest is not None and now < earliest:
                    continue  # a espera do projeto depois da live (ex.: 24 h) ainda nao acabou
                if acc.id in sent_now:
                    # O Clipador ficou fechado (PC desligado) e varias postagens desta conta venceram juntas.
                    # Sai so a mais antiga agora; as outras vao para os proximos horarios livres da conta, em vez
                    # de irem todas ao ar no mesmo minuto.
                    gap = timedelta(minutes=acc.min_interval_minutes or 0)
                    try:
                        pub.scheduled_at = next_slot(db, acc, now + gap, clip=clip, ignore_id=pub.id)
                    except ScheduleError:
                        continue  # sem horario livre: fica vencida e sai numa proxima rodada
                    db.flush()
                    moved.setdefault(acc.id, []).append(pub.scheduled_at)
                    out["rescheduled"] = out.get("rescheduled", 0) + 1
                    continue
                sent_now.add(acc.id)
                pub.status = "queued"
                db.flush()
                enqueue(db, "publication.publish", {"publication_id": pub.id}, dedupe_key=f"publish:{pub.id}",
                        priority=50, clip_id=pub.clip_id)
                out["queued"] += 1
            for acc_id, times in moved.items():
                acc = db.get(Account, acc_id)
                tz = acc.timezone or "America/Sao_Paulo"
                when = ", ".join(f"{to_local(t, tz):%d/%m %H:%M}" for t in sorted(times))
                n = len(times)
                notify(db, "info", f"Postagens atrasadas em {platform_label(acc.platform)} remarcadas",
                       f"O Clipador estava fechado no horário de {n + 1} postagens de {acc.label or acc.username}. "
                       f"Uma está saindo agora e {'a outra foi remarcada' if n == 1 else f'as outras {n} foram remarcadas'}"
                       f" para {when}, para não irem todas ao ar no mesmo minuto.",
                       "/publicacoes", f"catch-up:{acc_id}:{now:%Y%m%d%H%M}")
        if _due(db, "accounts", ACCOUNT_CHECK_EVERY):
            db.commit()
            enqueue(db, "accounts.check", {}, dedupe_key="accounts.check", priority=150)
        if tiktok_waiting(db) and _due(db, "tiktok_verify", timedelta(minutes=10)):
            db.commit()
            enqueue(db, "tiktok.verify", {}, dedupe_key="tiktok.verify", priority=120)
        recent = db.scalar(select(Publication.id).where(
            Publication.status == "published", Publication.published_at >= utcnow() - RECENT_WINDOW).limit(1))
        if recent is not None and _due(db, "metrics_recent", RECENT_EVERY):
            db.commit()
            enqueue(db, "metrics.collect", {"recent": True}, dedupe_key="metrics.collect.recent", priority=190)
        if _due(db, "metrics", timedelta(hours=1)):
            db.commit()
            enqueue(db, "metrics.collect", {}, dedupe_key="metrics.collect", priority=200)
        if _due(db, "cleanup", timedelta(hours=12)):
            db.commit()
            enqueue(db, "maintenance.cleanup", {}, dedupe_key="maintenance.cleanup", priority=250)
        if not paused and _due(db, "references", timedelta(hours=6)):
            db.commit()
            enqueue(db, "references.refresh_all", {}, dedupe_key="references.refresh_all", priority=220)
    return out
