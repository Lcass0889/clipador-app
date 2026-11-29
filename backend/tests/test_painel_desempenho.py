"""Painel de desempenho: numeros por video e por rede, e a curva diaria de visualizacoes."""

from __future__ import annotations

from datetime import timedelta

from clipador.db import session_scope, utcnow


def _seed(logged):
    from clipador.models import Account, Clip, MetricSnapshot, Publication, Video

    pid = logged.post("/api/projects", json={"name": "Projeto"}).json()["id"]
    now = utcnow()
    with session_scope() as db:
        accs = {}
        for plat in ("youtube", "instagram", "tiktok"):
            a = Account(platform=plat, label=plat, username=f"@{plat}", external_id=plat)
            db.add(a)
            db.flush()
            accs[plat] = a.id
        v = Video(project_id=pid, title="Live")
        db.add(v)
        db.flush()
        c1 = Clip(video_id=v.id, project_id=pid, start=0, end=30, title="Corte A")
        c2 = Clip(video_id=v.id, project_id=pid, start=40, end=60, title="Corte B")
        db.add_all([c1, c2])
        db.flush()

        def pub(clip, plat, status="published", ext="x", days_ago=2.0):
            p = Publication(clip_id=clip.id, account_id=accs[plat], platform=plat, mode="api", title=clip.title, dedupe_key=f"{clip.id}:{plat}",
                            status=status, external_id=ext, published_at=now - timedelta(days=days_ago)
                            if status != "scheduled" else None,
                            scheduled_at=now + timedelta(hours=3) if status == "scheduled" else None)
            db.add(p)
            db.flush()
            return p

        yt = pub(c1, "youtube", ext="yt1")
        ig = pub(c1, "instagram", ext="ig1")
        pub(c1, "tiktok", status="sent_to_inbox", ext="pub_abc")  # caixa de entrada: sem metricas
        # concluido no app do TikTok e marcado como publicado: o id continua sendo o do envio
        pub(c2, "tiktok", status="published", ext="v_inbox_file~v2.123")
        yt2 = pub(c2, "youtube", ext="yt2", days_ago=1.0)
        pub(c2, "instagram", status="scheduled", ext="")
        # duas coletas do mesmo video: a curva usa a mais recente de cada dia
        db.add_all([
            MetricSnapshot(publication_id=yt.id, collected_at=now - timedelta(days=1, hours=1), views=100, likes=5,
                           comments=1, shares=0, extra={"averageViewPercentage": 60.0}),
            MetricSnapshot(publication_id=yt.id, collected_at=now - timedelta(minutes=30), views=300, likes=20,
                           comments=4, shares=2, extra={"averageViewPercentage": 80.0}),
            MetricSnapshot(publication_id=ig.id, collected_at=now - timedelta(minutes=20), views=50, likes=7,
                           comments=0, shares=1, extra={"reach": 40, "saved": 3}),
            MetricSnapshot(publication_id=yt2.id, collected_at=now - timedelta(minutes=10), views=1000, likes=90,
                           comments=10, shares=5, extra={"averageViewPercentage": 40.0}),
        ])
        return c1.id, c2.id


def test_dashboard_sums_each_network_and_each_video(logged):
    c1, c2 = _seed(logged)
    d = logged.get("/api/metrics/dashboard", params={"days": 7}).json()

    assert d["totals"]["views"] == 1350 and d["totals"]["videos"] == 2 and d["totals"]["scheduled"] == 1
    plat = {p["key"]: p for p in d["platforms"]}
    assert plat["youtube"]["views"] == 1300 and plat["youtube"]["posts"] == 2
    assert plat["youtube"]["extra"]["averageViewPercentage"] == 60.0  # media entre os videos, nao soma
    assert plat["instagram"]["views"] == 50 and plat["instagram"]["extra"]["reach"] == 40
    assert plat["tiktok"]["inbox"] == 2 and plat["tiktok"]["with_metrics"] == 0

    vids = {v["clip_id"]: v for v in d["videos"]}
    assert [v["clip_id"] for v in d["videos"]] == [c2, c1]  # mais visto primeiro
    assert vids[c1]["views"] == 350
    assert vids[c1]["platforms"]["tiktok"]["status"] == "sent_to_inbox"
    assert vids[c1]["platforms"]["tiktok"]["views"] is None
    assert vids[c2]["platforms"]["instagram"]["status"] == "scheduled"  # ainda vai sair nessa rede
    assert vids[c2]["platforms"]["tiktok"]["status"] == "sent_to_inbox"
    assert len(vids[c1]["platforms"]["youtube"]["history"]) == 2
    assert d["updated_at"].endswith("Z")


def test_dashboard_curve_carries_the_last_value_forward(logged):
    _seed(logged)
    d = logged.get("/api/metrics/dashboard", params={"days": 7}).json()
    yt = d["series"]["youtube"]
    assert len(yt) == len(d["series"]["dates"])
    assert yt[-1] == 1300  # ultimo dia: 300 + 1000
    assert yt == sorted(yt)  # acumulado: nunca cai
    assert max(d["series"]["tiktok"]) == 0


def test_dashboard_without_posts_is_empty_not_an_error(logged):
    d = logged.get("/api/metrics/dashboard").json()
    assert d["totals"]["views"] == 0 and d["videos"] == [] and len(d["platforms"]) == 3


def test_collect_skips_unchanged_numbers(logged, monkeypatch):
    from sqlalchemy import func, select

    from clipador.models import MetricSnapshot
    from clipador.publish import scheduler, youtube

    _seed(logged)
    monkeypatch.setattr(scheduler, "load_token", lambda acc, http: {"access_token": "t"})
    fake = {"yt1": {"views": 300, "likes": 20, "comments": 4, "shares": 2},
            "yt2": {"views": 1200, "likes": 95, "comments": 10, "shares": 5}}
    monkeypatch.setattr(youtube, "fetch_metrics", lambda token, ids, http: {i: fake[i] for i in ids if i in fake})
    from clipador.publish import instagram

    monkeypatch.setattr(instagram, "fetch_metrics", lambda token, ids, http: {})

    class Ctx:
        def progress(self, *a, **k):
            pass

    with session_scope() as db:
        before = db.scalar(select(func.count()).select_from(MetricSnapshot))
    scheduler.collect_metrics(Ctx())
    with session_scope() as db:
        after = db.scalar(select(func.count()).select_from(MetricSnapshot))
    assert after == before + 1  # so o yt2 mudou


def test_match_inbox_posts_uses_caption_and_time():
    from clipador.publish import tiktok

    pending = [{"id": 1, "title": "SERÁ QUE ESSE É O PAI DO TOMMY VERCETTI NO GTA 6? ", "sent_ts": 1000},
               {"id": 2, "title": "ELE VIROU PEDREIRO NO GTA 6 😂", "sent_ts": 5000},
               {"id": 3, "title": "ELE VIROU PEDREIRO NO GTA 6 😂", "sent_ts": 9000}]
    videos = [
        {"id": "900", "create_time": 100, "title": "SERÁ QUE ESSE É O PAI DO TOMMY VERCETTI NO GTA 6? antigo"},  # antes
        {"id": "901", "create_time": 1500, "title": "SERÁ QUE ESSE É O PAI DO TOMMY VERCETTI NO GTA 6? 🤔 Achou..."},
        {"id": "902", "create_time": 9500, "title": "Ele virou pedreiro no GTA 6 😂 #GTA6"},
        {"id": "903", "create_time": 6000, "title": "ELE VIROU PEDREIRO NO GTA 6 😂 #fyp"},
        {"id": "904", "create_time": 7000, "title": "Outro vídeo qualquer"},
    ]
    found = tiktok.match_inbox_posts(pending, videos)
    assert {k: v["id"] for k, v in found.items()} == {1: "901", 2: "903", 3: "902"}


def test_collect_links_tiktok_inbox_upload_to_the_real_post(logged, monkeypatch):
    from clipador.models import MetricSnapshot, Notification, Publication
    from clipador.publish import instagram, scheduler, tiktok, youtube

    _seed(logged)
    with session_scope() as db:
        pending = db.scalars(select_tiktok()).all()
        for p in pending:
            p.title = p.title + " do teste longo"
        assert all(not p.external_id.isdigit() for p in pending)
        ts = int(max(p.created_at for p in pending).timestamp()) + 4 * 3600
    monkeypatch.setattr(scheduler, "load_token", lambda acc, http: {"access_token": "t"})
    monkeypatch.setattr(youtube, "fetch_metrics", lambda token, ids, http: {})
    monkeypatch.setattr(instagram, "fetch_metrics", lambda token, ids, http: {})
    monkeypatch.setattr(tiktok, "list_videos", lambda token, http, since: [
        {"id": "7712563349510262036", "create_time": ts, "share_url": "https://www.tiktok.com/@x/video/7712563349510262036?utm=1",
         "title": "Corte A do teste longo 🤔 legenda #fyp"}])
    monkeypatch.setattr(tiktok, "fetch_metrics", lambda token, ids, http: {
        i: {"views": 6, "likes": 1, "comments": 0, "shares": 0} for i in ids if i == "7712563349510262036"})

    class Ctx:
        def progress(self, *a, **k):
            pass

    scheduler.collect_metrics(Ctx())
    with session_scope() as db:
        p = db.scalars(select_tiktok().where(Publication.title == "Corte A do teste longo")).one()
        assert p.status == "published" and p.external_id == "7712563349510262036"
        assert p.external_url == "https://www.tiktok.com/@x/video/7712563349510262036"
        assert p.remote_state["publish_id"] == "pub_abc"
        snap = db.scalars(sqla_select(MetricSnapshot).where(MetricSnapshot.publication_id == p.id)).one()
        assert snap.views == 6
        assert db.scalars(sqla_select(Notification).where(Notification.title.like("Postado no TikTok%"))).first()
    d = logged.get("/api/metrics/dashboard", params={"days": 7}).json()
    tt = {pl["key"]: pl for pl in d["platforms"]}["tiktok"]
    assert tt["views"] == 6 and tt["inbox"] == 1  # o outro envio (Corte B) ainda nao virou post


def select_tiktok():
    from clipador.models import Publication

    return sqla_select(Publication).where(Publication.platform == "tiktok")


from sqlalchemy import select as sqla_select  # noqa: E402


def test_studio_scheduled_tiktok_posts_are_checked_after_their_time(logged, monkeypatch):
    from datetime import timezone

    from clipador.models import Account, Clip, Notification, Project, Publication, Video
    from clipador.publish import scheduler, tiktok

    now = utcnow()
    with session_scope() as db:
        pr = Project(name="P")
        db.add(pr)
        db.flush()
        db.add(Account(platform="tiktok", label="tt", username="tt", external_id="tt"))
        v = Video(project_id=pr.id, title="Live")
        db.add(v)
        db.flush()
        ids = {}
        for name, when in (("ELE VIROU PEDREIRO NO GTA 6 😂", now - timedelta(minutes=20)),
                           ("DANIEL TU TEM 2 PLAY 5 EMPRESTA UM 😂", now + timedelta(hours=2))):
            c = Clip(video_id=v.id, project_id=pr.id, start=0, end=30, title=name)
            db.add(c)
            db.flush()
            # agendado a mao no TikTok Studio: sem conta e sem id
            p = Publication(clip_id=c.id, account_id=None, platform="tiktok", mode="manual", title=name,
                            status="ready_manual", dedupe_key=f"m{c.id}", scheduled_at=when,
                            created_at=now - timedelta(hours=3))
            db.add(p)
            db.flush()
            ids[name] = p.id
        assert scheduler.tiktok_waiting(db)
    ts = int((now - timedelta(minutes=19)).replace(tzinfo=timezone.utc).timestamp())
    monkeypatch.setattr(scheduler, "load_token", lambda acc, http: {"access_token": "t"})
    monkeypatch.setattr(tiktok, "list_videos", lambda token, http, since: [
        {"id": "111", "create_time": ts, "share_url": "https://www.tiktok.com/@tt/video/111?x=1",
         "title": "ELE VIROU PEDREIRO NO GTA 6 😂 Em vez de sair dando tiro… #fyp"},
        # o do horario futuro ja aparece na lista, mas so e conferido depois do horario
        {"id": "222", "create_time": ts, "title": "DANIEL TU TEM 2 PLAY 5 EMPRESTA UM 😂 marca"}])

    assert scheduler.resolve_tiktok_inbox(now - timedelta(days=60)) == 1
    with session_scope() as db:
        done = db.get(Publication, ids["ELE VIROU PEDREIRO NO GTA 6 😂"])
        later = db.get(Publication, ids["DANIEL TU TEM 2 PLAY 5 EMPRESTA UM 😂"])
        assert done.status == "published" and done.external_id == "111" and done.account_id is not None
        assert done.external_url == "https://www.tiktok.com/@tt/video/111"
        assert later.status == "ready_manual" and later.external_id == ""
        assert db.scalars(sqla_select(Notification).where(Notification.title.like("Postado no TikTok%"))).first()
        assert not scheduler.tiktok_waiting(db)  # o que passou do horario ja foi achado
    # rodar de novo nao liga o mesmo post a outra publicacao nem repete
    assert scheduler.resolve_tiktok_inbox(now - timedelta(days=60)) == 0


def test_recent_collection_only_asks_for_posts_from_the_last_48h(logged, monkeypatch):
    from clipador.publish import instagram, scheduler, tiktok, youtube

    _seed(logged)  # yt1 saiu ha 2 dias; yt2 ha 1 dia
    asked: list[str] = []
    monkeypatch.setattr(scheduler, "load_token", lambda acc, http: {"access_token": "t"})
    monkeypatch.setattr(scheduler, "resolve_tiktok_inbox", lambda since: 0)
    monkeypatch.setattr(youtube, "fetch_metrics", lambda token, ids, http: asked.extend(ids) or {})
    monkeypatch.setattr(instagram, "fetch_metrics", lambda token, ids, http: asked.extend(ids) or {})
    monkeypatch.setattr(tiktok, "fetch_metrics", lambda token, ids, http: asked.extend(ids) or {})

    class Ctx:
        payload = {"recent": True}

        def progress(self, *a, **k):
            pass

    scheduler.collect_metrics(Ctx())
    assert asked == ["yt2"]


def test_tick_schedules_the_quick_collection_while_there_are_recent_posts(logged):
    from clipador.models import Job
    from clipador.publish import scheduler

    _seed(logged)
    scheduler.tick()
    with session_scope() as db:
        jobs = db.scalars(sqla_select(Job).where(Job.type == "metrics.collect")).all()
        assert any((j.payload or {}).get("recent") for j in jobs)
