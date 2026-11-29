"""Autenticacao, controle de acesso, validacao de upload e o fluxo pela API HTTP."""

from __future__ import annotations

from sqlalchemy import select

from clipador.db import session_scope
from clipador.models import Account, AuthSession, User
from tests.conftest import run_queue


def test_everything_requires_login(client):
    for path in ("/api/projects", "/api/videos", "/api/clips", "/api/dashboard", "/api/accounts",
                 "/api/publications", "/api/settings", "/api/jobs", "/api/references", "/api/metrics",
                 "/api/automation"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/projects", json={"name": "x"}).status_code == 401
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/status").json() == {"needs_setup": True, "user": None}


def test_setup_login_logout_and_password_storage(client):
    assert client.post("/api/auth/setup", json={"username": "admin", "password": "curta"}).status_code == 422
    r = client.post("/api/auth/setup", json={"username": "admin", "password": "senha-forte-123"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert client.post("/api/auth/setup", json={"username": "outro", "password": "senha-forte-123"}).status_code == 409
    assert client.get("/api/projects").status_code == 200
    with session_scope() as db:
        user = db.scalars(select(User)).one()
        assert user.password_hash.startswith("$argon2") and "senha-forte-123" not in user.password_hash
        token_hash = db.scalars(select(AuthSession)).one().token_hash
        assert token_hash not in cookie  # o banco guarda so o hash do token
    client.post("/api/auth/logout")
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "errada-errada"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "senha-forte-123"}).status_code == 200


def test_login_is_throttled(client):
    client.post("/api/auth/setup", json={"username": "admin", "password": "senha-forte-123"})
    client.post("/api/auth/logout")
    codes = [client.post("/api/auth/login", json={"username": "admin", "password": f"errada-{i}-xxxx"}).status_code
             for i in range(8)]
    assert codes[:6] == [401] * 6 and codes[-1] == 429


def test_login_throttle_uses_the_connection_address_not_a_header(monkeypatch):
    """O servidor sobe sem confiar em X-Forwarded-For: senao cada tentativa de senha viria de um "endereco" novo."""
    import uvicorn
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    from clipador import main

    seen: dict = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: seen.update(kwargs))
    main.run()
    assert seen["proxy_headers"] is False
    config = uvicorn.Config(main.app, proxy_headers=seen["proxy_headers"], log_config=None)
    config.load()
    assert not isinstance(config.loaded_app, ProxyHeadersMiddleware)
    default = uvicorn.Config(main.app, log_config=None)  # o padrao do uvicorn, que o Clipador nao usa
    default.load()
    assert isinstance(default.loaded_app, ProxyHeadersMiddleware)


def test_login_throttle_forgets_addresses_without_recent_failures(client, monkeypatch):
    from clipador.api import auth

    client.post("/api/auth/setup", json={"username": "admin", "password": "senha-forte-123"})
    client.post("/api/auth/logout")
    now = auth.time.time()
    monkeypatch.setattr(auth, "_FAILS", {"203.0.113.9": [now - 10], "203.0.113.10": [now - auth.WINDOW - 5]})
    wrong = {"username": "admin", "password": "errada-errada"}
    assert client.post("/api/auth/login", json=wrong).status_code == 401
    assert set(auth._FAILS) == {"203.0.113.9", "testclient"}  # o endereco sem falha recente saiu
    monkeypatch.setattr(auth.time, "time", lambda: now + auth.WINDOW + 60)
    assert client.post("/api/auth/login", json={**wrong, "password": "senha-forte-123"}).status_code == 200
    assert auth._FAILS == {}


def test_cross_origin_writes_are_blocked(logged):
    r = logged.post("/api/projects", json={"name": "x"}, headers={"origin": "https://site-malicioso.example"})
    assert r.status_code == 403
    assert logged.post("/api/projects", json={"name": "x"}, headers={"origin": "http://localhost:8000"}).status_code == 200


def test_secrets_never_leave_the_backend(logged):
    from clipador.security import encrypt_json

    with session_scope() as db:
        db.add(Account(platform="youtube", external_id="UC1", username="canal",
                       token_enc=encrypt_json({"access_token": "SEGREDO-ACCESS", "refresh_token": "SEGREDO-REFRESH"})))
    body = logged.get("/api/accounts").text + logged.get("/api/settings").text + logged.get("/api/dashboard").text
    for secret in ("SEGREDO-ACCESS", "SEGREDO-REFRESH", "csecret", "igsecret", "tksecret", "chave-de-teste"):
        assert secret not in body
    with session_scope() as db:
        assert "SEGREDO" not in db.scalars(select(Account)).one().token_enc  # cifrado em repouso


def test_upload_validation(logged, tiny_video):
    pid = logged.post("/api/projects", json={"name": "Projeto"}).json()["id"]
    data = tiny_video.read_bytes()
    base = {"project_id": pid, "filename": "jogo.mp4"}
    assert logged.post("/api/videos/upload", params=base, content=data).status_code == 400  # sem confirmar direitos
    ok = {**base, "rights_confirmed": "true"}
    assert logged.post("/api/videos/upload", params={**ok, "filename": "virus.exe"}, content=data).status_code == 400
    r = logged.post("/api/videos/upload", params=ok, content=b"nao sou um video" * 500)
    assert r.status_code == 400 and "vídeo" in r.json()["detail"]
    assert logged.post("/api/videos/upload", params={**ok, "project_id": 999}, content=data).status_code == 404
    r = logged.post("/api/videos/upload", params=ok, content=data)
    assert r.status_code == 200 and r.json()["status"] == "processing"
    dup = logged.post("/api/videos/upload", params=ok, content=data)
    assert dup.status_code == 409 and "já foi enviado" in dup.json()["detail"]


def test_platform_page_links_are_refused(logged):
    pid = logged.post("/api/projects", json={"name": "Projeto"}).json()["id"]
    r = logged.post("/api/videos/import", json={"project_id": pid, "rights_confirmed": True,
                                                "url": "https://www.youtube.com/watch?v=abc"})
    assert r.status_code == 400 and "plataformas" in r.json()["detail"]
    r = logged.post("/api/videos/import", json={"project_id": pid, "url": "https://exemplo.com/v.mp4"})
    assert r.status_code == 400  # sem confirmar direitos


def test_full_flow_through_http(logged, tiny_video, monkeypatch):
    """upload -> analise -> selecao -> render -> pre-visualizacao -> edicao -> aprovacao -> exportacao manual."""
    from clipador import pipeline
    from clipador.ai.transcribe import Transcript

    def fake_transcribe(src, **kw):  # a transcricao real (GPU) e validada a parte, com o video de teste
        return Transcript(language="pt", language_probability=0.99, duration=14.0, model="teste", device="cpu",
                          segments=[{"id": 0, "start": 4.6, "end": 6.4, "text": "Olha isso, que jogada!",
                                     "words": [{"t0": 4.6, "t1": 5.0, "text": "Olha", "p": 1},
                                               {"t0": 5.0, "t1": 5.4, "text": "isso,", "p": 1},
                                               {"t0": 5.4, "t1": 5.8, "text": "que", "p": 1},
                                               {"t0": 5.8, "t1": 6.4, "text": "jogada!", "p": 1}]}])

    monkeypatch.setattr(pipeline, "transcribe", fake_transcribe)
    monkeypatch.setattr(pipeline, "unload_model", lambda: None)
    pid = logged.post("/api/projects", json={"name": "Projeto", "game": "Valorant", "prefs": {
        "min_duration": 6, "max_duration": 12, "clips_per_video": 2}, "brand": {"cta_text": "Segue!"}}).json()["id"]
    video = logged.post("/api/videos/upload", content=tiny_video.read_bytes(), params={
        "project_id": pid, "filename": "partida.mp4", "rights_confirmed": "true"}).json()
    results = run_queue()
    assert all(status == "succeeded" for _, status in results), results
    assert [name for name, _ in results][:4] == ["video.ingest", "video.transcribe", "video.analyze", "video.select"]

    v = logged.get(f"/api/videos/{video['id']}").json()
    assert v["status"] == "ready" and v["language"] == "pt" and v["game"] == "Valorant"
    assert "heurísticas" in v["summary"]["selection"]["aviso"]  # sem IA, isso e dito ao usuario
    clips = logged.get("/api/clips", params={"video_id": video["id"]}).json()
    assert 1 <= len(clips) <= 2
    clip = clips[0]
    assert clip["status"] == "rendered" and clip["reason"] and clip["profile_key"] and clip["layout_reason"]
    assert 6 <= clip["duration"] <= 12.5

    preview = logged.get(f"/api/clips/{clip['id']}/file", headers={"range": "bytes=0-1023"})
    assert preview.status_code == 206 and len(preview.content) == 1024
    assert logged.get(f"/api/clips/{clip['id']}/cover").headers["content-type"] == "image/jpeg"
    assert clip["meta"]["youtube"]["title"] and "heurística" in clip["meta"]["source"]

    # editar exige novo render antes de aprovar
    full = logged.get(f"/api/clips/{clip['id']}").json()
    plan = full["plan"]
    plan["captions"]["style"] = "karaoke"
    plan["layout"] = "fit"
    edited = logged.patch(f"/api/clips/{clip['id']}", json={"plan": plan, "title": "Novo título"}).json()
    assert edited["dirty"] and edited["title"] == "Novo título" and edited["plan"]["layout_manual"]
    assert logged.post(f"/api/clips/{clip['id']}/approve").status_code == 409
    logged.post(f"/api/clips/{clip['id']}/render")
    assert run_queue() == [("clip.render", "succeeded")]
    assert logged.post(f"/api/clips/{clip['id']}/approve").json()["approval"] == "approved"

    # exportacao pronta para publicacao manual (nunca marcada como publicada sozinha)
    pub = logged.post("/api/publications", json={"clip_id": clip["id"], "platform": "tiktok", "mode": "manual"}).json()
    assert pub["status"] == "ready_manual" and pub["has_export"]
    assert pub["scheduled_at"] is None  # sem data marcada: nao aparece no calendario com um horario inventado
    z = logged.get(f"/api/publications/{pub['id']}/export")
    assert z.status_code == 200 and z.content[:2] == b"PK"
    # data vazia e um pedido invalido com mensagem clara, nao um erro interno
    emptied = logged.patch(f"/api/publications/{pub['id']}", json={"scheduled_at": ""})
    assert emptied.status_code == 400 and emptied.json()["detail"] == "Escolha a data e a hora."
    assert logged.patch(f"/api/publications/{pub['id']}", json={"title": "Outro título"}).json()["title"] == "Outro título"
    again = logged.post("/api/publications", json={"clip_id": clip["id"], "platform": "tiktok", "mode": "manual"})
    assert again.status_code == 409 and "duplicidade" in again.json()["detail"]
    posted = logged.post(f"/api/publications/{pub['id']}/mark-posted", json={"url": "https://tiktok.com/x"}).json()
    assert posted["status"] == "published" and "manualmente" in posted["detail"]

    # excluir o video apaga os arquivos gerados
    from clipador.config import get_settings

    assert logged.delete(f"/api/videos/{video['id']}").status_code == 200
    assert not (get_settings().videos_dir / str(video["id"])).exists()
    assert not (get_settings().clips_dir / str(clip["id"])).exists()


def _processed_video(logged, tiny_video, monkeypatch) -> tuple[dict, dict]:
    from clipador import pipeline
    from clipador.ai.transcribe import Transcript

    words = [{"t0": 4.6 + i * 0.4, "t1": 5.0 + i * 0.4, "text": w, "p": 1}
             for i, w in enumerate(["Olha", "isso,", "que", "jogada!"])]
    monkeypatch.setattr(pipeline, "transcribe", lambda src, **kw: Transcript(
        language="pt", language_probability=0.99, duration=14.0, model="teste", device="cpu",
        segments=[{"id": 0, "start": 4.6, "end": 6.4, "text": "Olha isso, que jogada!", "words": words}]))
    monkeypatch.setattr(pipeline, "unload_model", lambda: None)
    pid = logged.post("/api/projects", json={"name": "Projeto", "game": "Valorant", "prefs": {
        "min_duration": 6, "max_duration": 12, "clips_per_video": 1}}).json()["id"]
    video = logged.post("/api/videos/upload", content=tiny_video.read_bytes(), params={
        "project_id": pid, "filename": "partida.mp4", "rights_confirmed": "true"}).json()
    assert all(status == "succeeded" for _, status in run_queue())
    clip = logged.get("/api/clips", params={"video_id": video["id"]}).json()[0]
    return video, clip


def test_variants_manual_clips_and_every_read_endpoint(logged, tiny_video, monkeypatch):
    video, clip = _processed_video(logged, tiny_video, monkeypatch)
    vid, cid = video["id"], clip["id"]

    # variacao do mesmo corte (legenda diferente) vira um corte ligado ao original
    assert logged.post(f"/api/clips/{cid}/variant", json={}).status_code == 400  # precisa de uma diferenca
    variant = logged.post(f"/api/clips/{cid}/variant", json={"caption_style": "single_word", "hook_text": "Olha só"})
    assert variant.status_code == 200, variant.text
    v = variant.json()
    assert v["variant_of"] == cid and "legenda" in v["variant_label"] and v["plan"]["hook"]["text"] == "Olha só"
    assert run_queue() == [("clip.render", "succeeded")]
    assert logged.get(f"/api/clips/{cid}").json()["variants"][0]["id"] == v["id"]
    faster = logged.post(f"/api/clips/{cid}/variant", json={"intensity": 1.0, "label": "ritmo forte"})
    assert faster.status_code == 200 and faster.json()["plan"]["intensity"] == 1.0

    # corte manual
    assert logged.post(f"/api/videos/{vid}/clips", json={"start": 1, "end": 2}).status_code == 400
    manual = logged.post(f"/api/videos/{vid}/clips", json={"start": 1.0, "end": 9.0, "title": "Meu corte",
                                                           "kind": "dica", "render": False})
    assert manual.status_code == 200 and manual.json()["profile_key"] == "tutorial"

    # mudar inicio/fim recalcula legendas e enquadramento
    moved = logged.patch(f"/api/clips/{cid}", json={"start": clip["start"] + 0.5, "end": clip["end"]}).json()
    assert moved["dirty"] and moved["start"] == round(clip["start"] + 0.5, 2)
    assert all(0 <= w["t0"] <= moved["duration"] for w in moved["plan"]["words"])
    sil = logged.patch(f"/api/clips/{cid}", json={"plan": {"silence": {"enabled": True, "max_pause": 0.4}}}).json()
    assert sil["plan"]["silence"]["enabled"] and isinstance(sil["plan"]["silence"]["keep"], list)
    assert logged.patch(f"/api/clips/{cid}", json={"plan": {"layout": "inexistente"}}).status_code == 400
    assert logged.patch(f"/api/clips/{cid}", json={"plan": {"layout": "facecam_split"}}).status_code == 400

    # enquadramento manual e "voltar ao automatico" (recalcula na hora, sem truques no cliente)
    manual_crop = logged.patch(f"/api/clips/{cid}", json={"plan": {"crop": {"keyframes": [[0, 0.9]]},
                                                                    "crop_manual": True}}).json()
    assert manual_crop["plan"]["crop"]["keyframes"] == [[0, 0.9]] and manual_crop["plan"]["crop_manual"]
    auto = logged.patch(f"/api/clips/{cid}", json={"plan": {"crop_manual": False}}).json()
    assert auto["plan"]["crop_manual"] is False and auto["plan"]["crop"]["keyframes"] != [[0, 0.9]]
    fixed = logged.patch(f"/api/clips/{cid}", json={"plan": {"layout": "fit"}}).json()
    assert fixed["plan"]["layout"] == "fit" and fixed["plan"]["layout_manual"]
    back = logged.patch(f"/api/clips/{cid}", json={"plan": {"layout_manual": False}}).json()
    assert back["plan"]["layout_manual"] is False and back["plan"]["layout"] == "fill"  # o objeto cruza a tela
    patched_video = logged.patch(f"/api/videos/{vid}", json={"title": "Novo nome"}).json()
    assert patched_video["title"] == "Novo nome" and patched_video["clip_count"] >= 1 and "jobs" in patched_video
    assert logged.get(f"/api/clips/{cid}").json()["video"]["has_file"] is True

    # correcao manual do jogo e nova selecao
    assert logged.patch(f"/api/videos/{vid}", json={"game": "cs2"}).json()["game"] == "Counter-Strike 2"
    assert logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "select"}).status_code == 200
    assert logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "select"}).status_code == 409  # ja em andamento
    assert logged.post(f"/api/videos/{vid}/cancel").json()["cancelled_jobs"] >= 1

    for path in ("/api/meta", "/api/dashboard", "/api/jobs", "/api/jobs?active=true", "/api/notifications",
                 "/api/settings", "/api/usage", "/api/metrics", "/api/references", "/api/profiles", "/api/music",
                 "/api/accounts", "/api/publications", "/api/projects", "/api/videos", f"/api/videos/{vid}",
                 f"/api/videos/{vid}/transcript", f"/api/videos/{vid}/signals", f"/api/videos/{vid}/poster",
                 f"/api/clips/{cid}/srt", "/api/clips?approval=pending"):
        r = logged.get(path)
        assert r.status_code == 200, (path, r.status_code, r.text[:200])
    profiles = logged.get("/api/profiles").json()
    assert {p["key"] for p in profiles} == {"competitive", "funny", "horror", "tutorial", "story"}
    detail = logged.get(f"/api/profiles/{profiles[0]['id']}").json()
    assert detail["features"] and "métricas calculadas pelo Clipador" in detail["disclosure"]
    assert logged.post("/api/references/refresh", json={"game": "Valorant"}).status_code == 400  # sem chave
    signals = logged.get(f"/api/videos/{vid}/signals").json()
    assert signals["curve"] and signals["peaks"]
    metrics = logged.get("/api/metrics").json()
    assert metrics["total"] == 0 and "tendências" in metrics["disclaimer"]
    assert logged.patch("/api/settings", json={"automation_paused": True}).json()["automation_paused"] is True
    # rota leve da bandeja: le e altera o mesmo interruptor
    assert logged.get("/api/automation").json() == {"paused": True}
    assert logged.put("/api/automation", json={"paused": False}).json() == {"paused": False}
    assert logged.get("/api/settings").json()["automation_paused"] is False
    assert logged.put("/api/automation", json={"paused": "talvez"}).status_code == 422
    assert logged.post("/api/oauth/youtube/start").json()["url"].startswith("https://accounts.google.com/")
    assert logged.get("/api/oauth/youtube/callback", params={"code": "x", "state": "forjado.assinatura"},
                      follow_redirects=False).headers["location"].startswith("/contas?erro=")


# ----------------------------------------------------------------------------- salvar durante o render
def _save_in_the_middle_of_the_render(logged, monkeypatch, clip_id: int, body: dict) -> None:
    """O editor aceita "Salvar" enquanto o FFmpeg roda: aqui o PATCH chega com o render em andamento."""
    from clipador import pipeline

    real = pipeline.render_clip

    def render_then_save(*args, **kwargs):
        result = real(*args, **kwargs)
        assert logged.get(f"/api/clips/{clip_id}").json()["status"] == "rendering"
        assert logged.patch(f"/api/clips/{clip_id}", json=body).status_code == 200
        return result

    monkeypatch.setattr(pipeline, "render_clip", render_then_save)


def test_edit_saved_during_render_keeps_the_clip_outdated(logged, tiny_video, monkeypatch):
    from clipador import pipeline

    _, clip = _processed_video(logged, tiny_video, monkeypatch)
    cid = clip["id"]
    real_render = pipeline.render_clip
    hook = {"text": "Corrigido agora", "start": 0.0, "end": 2.0}
    _save_in_the_middle_of_the_render(logged, monkeypatch, cid, {"plan": {"hook": hook}})
    logged.post(f"/api/clips/{cid}/render")
    assert run_queue() == [("clip.render", "succeeded")]
    after = logged.get(f"/api/clips/{cid}").json()
    assert after["status"] == "rendered" and after["plan"]["hook"]["text"] == "Corrigido agora"
    assert after["dirty"] is True  # o arquivo gerado nao tem a alteracao: continua "renderize de novo"
    assert logged.post(f"/api/clips/{cid}/approve").status_code == 409
    monkeypatch.setattr(pipeline, "render_clip", real_render)  # um render sem interferencia deixa o corte em dia
    logged.post(f"/api/clips/{cid}/render")
    assert run_queue() == [("clip.render", "succeeded")]
    assert logged.get(f"/api/clips/{cid}").json()["dirty"] is False
    assert logged.post(f"/api/clips/{cid}/approve").status_code == 200


def test_auto_mode_does_not_approve_a_render_that_missed_saved_edits(logged, tiny_video, monkeypatch):
    from clipador import pipeline

    video, clip = _processed_video(logged, tiny_video, monkeypatch)
    cid = clip["id"]
    real_render = pipeline.render_clip
    project = logged.get(f"/api/projects/{video['project_id']}").json()
    assert logged.put(f"/api/projects/{project['id']}", json={**project, "mode": "auto"}).status_code == 200
    _save_in_the_middle_of_the_render(logged, monkeypatch, cid, {"start": clip["start"] + 0.5})
    logged.post(f"/api/clips/{cid}/render")
    assert run_queue() == [("clip.render", "succeeded")]
    after = logged.get(f"/api/clips/{cid}").json()
    assert after["dirty"] is True and after["approval"] == "pending"  # nada e aprovado nem agendado sozinho
    monkeypatch.setattr(pipeline, "render_clip", real_render)
    logged.post(f"/api/clips/{cid}/render")
    assert run_queue() == [("clip.render", "succeeded")]
    after = logged.get(f"/api/clips/{cid}").json()
    assert after["dirty"] is False and after["approval"] == "approved"


def test_texts_saved_during_render_are_not_replaced_by_generated_ones(logged, tiny_video, monkeypatch):
    from clipador import pipeline

    _, clip = _processed_video(logged, tiny_video, monkeypatch)
    cid = clip["id"]
    real_render = pipeline.render_clip
    mine = {"youtube": {"title": "Meu título escrito à mão", "description": "Minha descrição", "hashtags": ["meu"]}}
    _save_in_the_middle_of_the_render(logged, monkeypatch, cid, {"meta": mine})
    logged.post(f"/api/clips/{cid}/render", json={"refresh_meta": True})  # "Gerar de novo"
    assert run_queue() == [("clip.render", "succeeded")]
    after = logged.get(f"/api/clips/{cid}").json()
    assert after["meta"]["youtube"]["title"] == "Meu título escrito à mão"
    assert after["meta"]["source"] == "editado manualmente"
    assert after["dirty"] is False  # so os textos mudaram: o arquivo renderizado continua valendo
    monkeypatch.setattr(pipeline, "render_clip", real_render)
    logged.post(f"/api/clips/{cid}/render", json={"refresh_meta": True})  # sem edicao no meio, gera de novo
    assert run_queue() == [("clip.render", "succeeded")]
    assert "heurística" in logged.get(f"/api/clips/{cid}").json()["meta"]["source"]


def test_approving_a_publication_requires_an_up_to_date_render(logged, tiny_video, monkeypatch):
    from clipador.models import Publication
    from clipador.security import encrypt_json

    _, clip = _processed_video(logged, tiny_video, monkeypatch)
    cid = clip["id"]
    with session_scope() as db:
        acc = Account(platform="youtube", external_id="UC1", username="canal", slots=["12:00"],
                      weekdays=[0, 1, 2, 3, 4, 5, 6], token_enc=encrypt_json({"access_token": "t"}))
        db.add(acc)
        db.flush()
        account_id = acc.id
    pub = logged.post("/api/publications", json={"clip_id": cid, "platform": "youtube", "account_id": account_id})
    assert pub.status_code == 200 and pub.json()["status"] == "pending_approval"
    pub_id = pub.json()["id"]
    edited = logged.patch(f"/api/clips/{cid}", json={"start": clip["start"] + 0.5}).json()
    assert edited["dirty"] is True
    r = logged.post(f"/api/publications/{pub_id}/approve")  # "Aprovar" na lista de publicacoes
    assert r.status_code == 409 and "Renderize" in r.json()["detail"]
    with session_scope() as db:
        assert db.get(Publication, pub_id).status == "pending_approval"
    assert logged.get(f"/api/clips/{cid}").json()["approval"] == "pending"
    logged.post(f"/api/clips/{cid}/render")
    assert run_queue() == [("clip.render", "succeeded")]
    assert logged.post(f"/api/publications/{pub_id}/approve").json()["status"] == "scheduled"
    assert logged.get(f"/api/clips/{cid}").json()["approval"] == "approved"


# ----------------------------------------------------------------------------- exclusao de arquivos
def _hold_open(path, seconds: float, then=None):
    """Mantem o arquivo aberto por um tempo, como o FFmpeg ate ser encerrado (no Windows isso impede apagar)."""
    import threading
    import time

    ready = threading.Event()

    def run():
        with path.open("rb"):
            ready.set()
            time.sleep(seconds)
        if then:
            then()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    return thread


def test_remove_tree_retries_while_a_file_is_still_open_and_stays_inside_data_dir(tmp_path):
    from clipador import storage
    from clipador.config import get_settings

    folder = get_settings().videos_dir / "41"
    folder.mkdir(parents=True)
    (folder / "gameplay.mp4").write_bytes(b"x" * 1000)
    thread = _hold_open(folder / "gameplay.mp4", 0.5)
    assert storage.remove_tree(folder) is True and not folder.exists()
    thread.join()
    outside = tmp_path / "do_usuario"
    outside.mkdir()
    (outside / "video.mp4").write_bytes(b"x")
    assert storage.remove_tree(outside) is False and (outside / "video.mp4").exists()
    assert storage.remove_tree(get_settings().data_dir) is False and get_settings().data_dir.exists()


def test_deleting_a_video_waits_for_its_running_job_before_removing_files(logged):
    from clipador import storage
    from clipador.config import get_settings
    from clipador.jobs.queue import enqueue
    from clipador.models import Job, Video

    pid = logged.post("/api/projects", json={"name": "Projeto"}).json()["id"]
    with session_scope() as db:
        v = Video(project_id=pid, title="Partida", status="processing", stage="analyze")
        db.add(v)
        db.flush()
        video_id = v.id
        source = storage.video_dir(video_id) / "gameplay.mp4"
        source.write_bytes(b"x" * 1000)
        v.path = str(source)
        job_id = enqueue(db, "video.analyze", {"video_id": video_id}, video_id=video_id).id
    with session_scope() as db:  # a analise esta rodando, com o arquivo aberto pelo FFmpeg
        db.get(Job, job_id).status = "running"

    seen = {}

    def job_ends():  # o worker percebe o cancelamento, encerra o FFmpeg e grava o desfecho
        with session_scope() as db:
            job = db.get(Job, job_id)
            seen["cancel_requested"] = job.cancel_requested
            job.status = "cancelled"

    thread = _hold_open(source, 0.6, job_ends)
    assert logged.delete(f"/api/videos/{video_id}").json() == {"ok": True}
    thread.join()
    assert seen == {"cancel_requested": True}
    assert not (get_settings().videos_dir / str(video_id)).exists()  # nada fica para tras no disco
    assert storage.storage_usage()["videos_bytes"] == 0
    assert logged.get(f"/api/videos/{video_id}").status_code == 404


def test_cleanup_sweeps_folders_that_have_no_record(logged):
    import os
    import time

    from clipador import maintenance
    from clipador.config import get_settings
    from clipador.models import Clip, Video

    s = get_settings()
    pid = logged.post("/api/projects", json={"name": "Projeto"}).json()["id"]
    with session_scope() as db:
        v = Video(project_id=pid, title="Partida")
        db.add(v)
        db.flush()
        c = Clip(video_id=v.id, project_id=pid, start=0, end=8)
        db.add(c)
        db.flush()
        video_id, clip_id = v.id, c.id
    old = time.time() - 2 * 3600
    made = {}
    for name, root in (("video", s.videos_dir / str(video_id)), ("clip", s.clips_dir / str(clip_id)),
                       ("orphan_video", s.videos_dir / "9001"), ("orphan_clip", s.clips_dir / "9002"),
                       ("fresh", s.videos_dir / "9003"), ("other", s.videos_dir / "anotacoes")):
        root.mkdir(parents=True)
        (root / "arquivo.bin").write_bytes(b"x" * 100)
        if name != "fresh":  # pasta recem-criada: pode ser um envio cujo registro ainda nao foi gravado
            os.utime(root, (old, old))
        made[name] = root
    assert maintenance.sweep_orphans() == 2
    assert not made["orphan_video"].exists() and not made["orphan_clip"].exists()
    assert all(made[name].exists() for name in ("video", "clip", "fresh", "other"))


def test_cancelling_a_queued_video_keeps_its_stage_and_message(logged, tiny_video, monkeypatch):
    from clipador.models import Video

    video, clip = _processed_video(logged, tiny_video, monkeypatch)
    vid = video["id"]
    assert logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "select"}).status_code == 200
    assert logged.post(f"/api/videos/{vid}/cancel").json()["cancelled_jobs"] == 1
    v = logged.get(f"/api/videos/{vid}").json()
    assert (v["status"], v["stage"], v["error"]) == ("cancelled", "select", "Processamento cancelado.")
    # o mesmo pela lista de tarefas ("Cancelar" numa tarefa ainda na fila)
    assert logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "select"}).status_code == 200
    job = logged.get("/api/jobs", params={"active": "true"}).json()[0]
    assert logged.post(f"/api/jobs/{job['id']}/cancel").json()["status"] == "cancelled"
    v = logged.get(f"/api/videos/{vid}").json()
    assert (v["status"], v["error"]) == ("cancelled", "Processamento cancelado.")
    # cancelar o video com renders so na fila: o video para onde estava, sem virar "concluido"
    with session_scope() as db:
        row = db.get(Video, vid)
        row.status, row.stage, row.progress, row.error = "processing", "render", 0.86, ""
    logged.post(f"/api/clips/{clip['id']}/render")
    assert logged.post(f"/api/videos/{vid}/cancel").json()["cancelled_jobs"] == 1
    v = logged.get(f"/api/videos/{vid}").json()
    assert (v["status"], v["stage"], v["progress"]) == ("cancelled", "render", 0.86)


def test_retrying_after_a_cancelled_render_only_resumes_the_renders(logged, tiny_video, monkeypatch):
    """ "Tentar de novo" num video cancelado durante o render nao refaz a selecao (que apagaria os cortes
    ja editados): so volta para a fila o render que foi interrompido."""
    from clipador.models import Clip, Job, Video

    video, clip = _processed_video(logged, tiny_video, monkeypatch)
    vid = video["id"]
    waiting = logged.post(f"/api/videos/{vid}/clips", json={"start": 1.0, "end": 9.0, "title": "Interrompido"}).json()
    with session_scope() as db:
        row = db.get(Video, vid)
        row.status, row.stage, row.progress, row.error = "processing", "render", 0.86, ""
    assert logged.post(f"/api/videos/{vid}/cancel").json()["cancelled_jobs"] == 1
    # editado depois do cancelamento, e um corte manual que o usuario pediu para nao renderizar agora
    edited = logged.patch(f"/api/clips/{waiting['id']}", json={"title": "Editado à mão"}).json()
    assert edited["status"] == "candidate"
    later = logged.post(f"/api/videos/{vid}/clips", json={"start": 2.0, "end": 10.0, "title": "Depois",
                                                          "render": False}).json()

    assert logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "inexistente"}).status_code == 422
    v = logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "render"})
    assert v.status_code == 200, v.text
    assert (v.json()["status"], v.json()["stage"], v.json()["error"]) == ("processing", "render", "")
    with session_scope() as db:
        active = db.scalars(select(Job).where(Job.video_id == vid, Job.status == "queued")).all()
        assert [(j.type, j.clip_id) for j in active] == [("clip.render", waiting["id"])]
        assert not db.scalars(select(Job).where(Job.video_id == vid, Job.type == "video.select",
                                                Job.status.in_(("queued", "running")))).first()
        assert {c.id for c in db.scalars(select(Clip).where(Clip.video_id == vid))} == {
            clip["id"], waiting["id"], later["id"]}  # nenhum corte foi apagado
    assert run_queue() == [("clip.render", "succeeded")]
    done = logged.get(f"/api/clips/{waiting['id']}").json()
    assert (done["title"], done["status"]) == ("Editado à mão", "rendered")
    assert logged.get(f"/api/clips/{later['id']}").json()["status"] == "candidate"  # continua sem render
    v = logged.get(f"/api/videos/{vid}").json()
    assert (v["status"], v["stage"], v["progress"]) == ("ready", "done", 1.0)

    # nada interrompido para retomar: o video volta a "pronto" sem criar tarefa
    with session_scope() as db:
        row = db.get(Video, vid)
        row.status, row.stage, row.error = "cancelled", "render", "Processamento cancelado."
        before = len(db.scalars(select(Job.id)).all())
    v = logged.post(f"/api/videos/{vid}/reprocess", json={"stage": "render"}).json()
    assert (v["status"], v["stage"], v["progress"], v["error"]) == ("ready", "done", 1.0, "")
    with session_scope() as db:
        assert len(db.scalars(select(Job.id)).all()) == before


# ----------------------------------------------------------------------------- contas do Instagram
def _instagram_account(db, external_id: str, token: dict) -> int:
    from clipador.security import encrypt_json

    acc = Account(platform="instagram", external_id=external_id, username=f"canal_{external_id}",
                  token_enc=encrypt_json(token))
    db.add(acc)
    db.flush()
    return acc.id


def test_disconnecting_one_instagram_account_keeps_the_others_authorized(logged):
    import httpx
    import respx

    from clipador.publish import instagram

    with session_scope() as db:
        shared = {"user_token": "TOKEN-LOGIN-1", "fb_user_id": "FB1"}
        a = _instagram_account(db, "IG_A", {**shared, "page_token": "PA"})
        b = _instagram_account(db, "IG_B", {**shared, "user_token": "TOKEN-LOGIN-1-RENOVADO", "page_token": "PB"})
        other_login = _instagram_account(db, "IG_C", {"user_token": "TOKEN-LOGIN-2", "fb_user_id": "FB2"})
    with respx.mock(assert_all_called=False) as mock:
        revoke = mock.delete(instagram.graph("me/permissions")).mock(return_value=httpx.Response(200, json={}))
        # a outra conta do mesmo login do Facebook continua conectada: a autorizacao na Meta fica como esta
        assert logged.delete(f"/api/accounts/{a}").json() == {"ok": True}
        assert not revoke.called
        # ultima conta daquele login: agora sim o acesso e revogado na Meta (a do outro login nao interfere)
        assert logged.delete(f"/api/accounts/{b}").json() == {"ok": True}
        assert revoke.call_count == 1 and "TOKEN-LOGIN-1-RENOVADO" in str(revoke.calls[0].request.url)
        assert logged.delete(f"/api/accounts/{other_login}").json() == {"ok": True}
        assert revoke.call_count == 2
    assert logged.get("/api/accounts").json()["accounts"] == []


def test_instagram_accounts_without_login_id_are_never_revoked_while_another_remains(logged):
    import httpx
    import respx

    from clipador.publish import instagram

    with session_scope() as db:  # contas conectadas antes de o ID do login ser gravado
        a = _instagram_account(db, "IG_A", {"user_token": "ANTIGO-1"})
        b = _instagram_account(db, "IG_B", {"user_token": "ANTIGO-2"})
    with respx.mock(assert_all_called=False) as mock:
        revoke = mock.delete(instagram.graph("me/permissions")).mock(return_value=httpx.Response(200, json={}))
        logged.delete(f"/api/accounts/{a}")
        assert not revoke.called  # na duvida, nao derruba a conta que continua conectada
        logged.delete(f"/api/accounts/{b}")
        assert revoke.call_count == 1


def test_connecting_instagram_records_which_login_each_account_came_from(logged):
    import httpx
    import respx

    from clipador.publish import instagram
    from clipador.security import decrypt_json

    g = instagram.graph
    with respx.mock(assert_all_called=True) as mock:
        mock.get(g("oauth/access_token")).mock(return_value=httpx.Response(
            200, json={"access_token": "LONGO", "expires_in": 5_000_000}))
        mock.get(g("me/accounts")).mock(return_value=httpx.Response(200, json={"data": [
            {"id": "P1", "name": "Página A", "access_token": "PA",
             "instagram_business_account": {"id": "IG_A", "username": "canal_a"}},
            {"id": "P2", "name": "Página B", "access_token": "PB",
             "instagram_business_account": {"id": "IG_B", "username": "canal_b"}}]}))
        mock.get(g("me")).mock(return_value=httpx.Response(200, json={"id": "FB1"}))
        r = logged.post("/api/accounts/instagram/token", json={"token": "token-curto-gerado-no-painel-da-meta"})
    assert r.status_code == 200 and r.json() == {"connected": "@canal_a, @canal_b"}
    with session_scope() as db:
        tokens = [decrypt_json(acc.token_enc) for acc in db.scalars(select(Account)).all()]
    assert [t["fb_user_id"] for t in tokens] == ["FB1", "FB1"] and {t["page_token"] for t in tokens} == {"PA", "PB"}
    listing = logged.get("/api/accounts").text
    assert "FB1" not in listing and "LONGO" not in listing  # nada disso chega ao navegador
