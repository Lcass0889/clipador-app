"""Integracoes oficiais exercitadas contra respostas HTTP simuladas (o formato segue a documentacao oficial).

Estes testes validam o protocolo que o Clipador fala; a publicacao real depende de credenciais.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import httpx
import pytest
import respx

from clipador.publish import instagram, tiktok, youtube
from clipador.publish.base import PublishError, PublishRequest, compose_caption, validate_for_platform


@pytest.fixture
def req(tmp_path) -> PublishRequest:
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"\x00" * (20 * 1024 * 1024 + 123))  # 20 MB: forca varios blocos
    return PublishRequest(video_path=video, cover_path=None, title="Clutch 1v3", description="Que jogada",
                          hashtags=["valorant", "clutch"], options={"privacy": "public"}, duration=24.0)


def _noop(*_a, **_k):
    return None


# ----------------------------------------------------------------------------- YouTube
@respx.mock
def test_youtube_resumable_upload_and_resume(req):
    size = req.video_path.stat().st_size
    init = respx.post(youtube.UPLOAD_URL).mock(return_value=httpx.Response(
        200, headers={"Location": "https://upload.example/sessao-1"}))
    state: dict = {}
    saved: list[dict] = []
    seen_ranges: list[str] = []

    def upload(request: httpx.Request) -> httpx.Response:
        rng = request.headers["Content-Range"]
        seen_ranges.append(rng)
        end = int(rng.split(" ")[1].split("/")[0].split("-")[1])
        if end + 1 >= size:
            return httpx.Response(201, json={"id": "VID999"})
        return httpx.Response(308, headers={"Range": f"bytes=0-{end}"})

    respx.put("https://upload.example/sessao-1").mock(side_effect=upload)
    with httpx.Client() as http:
        result = youtube.publish({"access_token": "tok"}, req, state, saved.append, _noop, http)
    assert result.external_id == "VID999" and result.url == "https://www.youtube.com/shorts/VID999"
    body = json.loads(init.calls[0].request.content)
    assert body["snippet"]["title"] == "Clutch 1v3" and body["snippet"]["categoryId"] == "20"
    assert body["status"]["privacyStatus"] == "public" and "#valorant" in body["snippet"]["description"]
    assert init.calls[0].request.headers["X-Upload-Content-Length"] == str(size)
    assert seen_ranges[0] == f"bytes 0-{youtube.CHUNK - 1}/{size}" and len(seen_ranges) == 3
    assert saved[0] == {"session_uri": "https://upload.example/sessao-1"} and saved[-1]["video_id"] == "VID999"


@respx.mock
def test_youtube_resumes_from_saved_session_without_new_insert(req):
    size = req.video_path.stat().st_size
    respx.post(youtube.UPLOAD_URL).mock(side_effect=AssertionError("não deveria abrir outra sessão"))
    calls = []

    def put(request: httpx.Request) -> httpx.Response:
        rng = request.headers["Content-Range"]
        calls.append(rng)
        if rng == f"bytes */{size}":
            return httpx.Response(308, headers={"Range": f"bytes=0-{youtube.CHUNK - 1}"})
        return httpx.Response(200, json={"id": "VID1"})

    respx.put("https://upload.example/s").mock(side_effect=put)
    with httpx.Client() as http:
        r = youtube.publish({"access_token": "t"}, PublishRequest(**{**req.__dict__}),
                            {"session_uri": "https://upload.example/s"}, _noop, _noop, http)
    assert r.external_id == "VID1"
    assert calls[1].startswith(f"bytes {youtube.CHUNK}-")  # continuou do ponto em que parou
    # se o video ja foi confirmado antes, nada e enviado de novo
    with httpx.Client() as http:
        again = youtube.publish({"access_token": "t"}, req, {"video_id": "VID1"}, _noop, _noop, http)
    assert again.external_id == "VID1" and len(calls) == 2  # nenhuma chamada nova


@respx.mock
def test_youtube_token_refresh_and_error_mapping(req):
    respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(400, json={"error": "invalid_grant"}))
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        youtube.ensure_token({"access_token": "velho", "refresh_token": "r", "expires_at": 0}, http)
    assert exc.value.auth and exc.value.needs_action and "7 dias" in str(exc.value)

    respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(200, json={"access_token": "novo", "expires_in": 3600}))
    with httpx.Client() as http:
        tok = youtube.ensure_token({"access_token": "velho", "refresh_token": "r", "expires_at": 0}, http)
    assert tok["access_token"] == "novo" and tok["refresh_token"] == "r"

    respx.post(youtube.UPLOAD_URL).mock(return_value=httpx.Response(403, json={"error": {
        "message": "quota", "errors": [{"reason": "quotaExceeded"}]}}))
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        youtube.publish({"access_token": "t"}, req, {}, _noop, _noop, http)
    assert exc.value.retryable and exc.value.retry_after and "cota" in str(exc.value)


@respx.mock
@pytest.mark.parametrize("status", [500, 502, 503, 429])
def test_token_endpoint_hiccup_is_retryable_and_never_an_auth_failure(status):
    """Um 5xx/429 do servidor de tokens e passageiro: a autorizacao continua valida. Se virasse falha de
    autorizacao, a conta seria marcada como expirada e o usuario teria de reconectar sem necessidade."""
    def refused(call) -> PublishError:
        with httpx.Client() as http, pytest.raises(PublishError) as exc:
            call(http)
        return exc.value

    def assert_transient(error: PublishError, who: str) -> None:
        assert error.retryable and not error.auth and not error.needs_action
        assert "Erro temporário" in str(error) and who in str(error) and str(status) in str(error)
        assert "Reconecte" not in str(error)

    old_google = {"access_token": "velho", "refresh_token": "r", "expires_at": 0}
    old_tiktok = {**old_google, "refresh_expires_at": time.time() + 86400}
    google = respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(status, text="<html>erro</html>"))
    assert_transient(refused(lambda http: youtube.ensure_token(old_google, http)), "Google")
    assert_transient(refused(lambda http: youtube.exchange_code("codigo", http)), "Google")  # ao conectar tambem
    assert google.call_count == 2
    tik = respx.post(f"{tiktok.API}/oauth/token/").mock(return_value=httpx.Response(
        status, json={"error": "server_error", "error_description": "tente mais tarde"}))
    assert_transient(refused(lambda http: tiktok.ensure_token(old_tiktok, http)), "TikTok")
    assert_transient(refused(lambda http: tiktok.exchange_code("codigo", "verificador", http)), "TikTok")
    assert tik.call_count == 2

    # recusa de verdade (4xx, ou erro no corpo de um 200 no TikTok) continua pedindo para reconectar
    respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(401, json={"error": "invalid_client"}))
    error = refused(lambda http: youtube.ensure_token(old_google, http))
    assert error.auth and error.needs_action and not error.retryable and "invalid_client" in str(error)
    for response in (httpx.Response(400, json={"error": "invalid_grant", "error_description": "token revogado"}),
                     httpx.Response(200, json={"error": "invalid_grant", "error_description": "token revogado"})):
        respx.post(f"{tiktok.API}/oauth/token/").mock(return_value=response)
        error = refused(lambda http: tiktok.ensure_token(old_tiktok, http))
        assert error.auth and error.needs_action and not error.retryable and "Reconecte" in str(error)


def test_youtube_auth_url_requests_offline_access():
    url = youtube.auth_url("estado")
    assert "access_type=offline" in url and "prompt=consent" in url and "youtube.upload" in url
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A8000%2Fapi%2Foauth%2Fyoutube%2Fcallback" in url
    assert "csecret" not in url


# ----------------------------------------------------------------------------- Instagram
@respx.mock
def test_instagram_reel_local_upload_flow(req, monkeypatch):
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    g = instagram.graph
    respx.get(g("IG1/content_publishing_limit")).mock(return_value=httpx.Response(
        200, json={"data": [{"quota_usage": 3, "config": {"quota_total": 50}}]}))
    create = respx.post(g("IG1/media")).mock(return_value=httpx.Response(
        200, json={"id": "CONT1", "uri": "https://rupload.facebook.com/ig-api-upload/v27.0/CONT1"}))
    upload = respx.post("https://rupload.facebook.com/ig-api-upload/v27.0/CONT1").mock(
        return_value=httpx.Response(200, json={"success": True}))
    statuses = iter(["IN_PROGRESS", "FINISHED"])
    respx.get(g("CONT1")).mock(side_effect=lambda r: httpx.Response(200, json={"status_code": next(statuses)}))
    publish = respx.post(g("IG1/media_publish")).mock(return_value=httpx.Response(200, json={"id": "MEDIA1"}))
    respx.get(g("MEDIA1")).mock(return_value=httpx.Response(
        200, json={"permalink": "https://instagram.com/reel/x", "caption": "legenda #valorant"}))
    saved: list[dict] = []
    with httpx.Client() as http:
        r = instagram.publish({"page_token": "PT"}, "IG1", req, {}, saved.append, _noop, http)
    assert r.status == "published" and r.external_id == "MEDIA1" and r.url.endswith("/reel/x")
    assert r.detail == "" and not r.state.get("caption_missing")
    form = dict(httpx.QueryParams(create.calls[0].request.content.decode()))
    assert form["media_type"] == "REELS" and form["upload_type"] == "resumable" and "video_url" not in form
    assert "#valorant" in form["caption"]
    up = upload.calls[0].request
    assert up.headers["Authorization"] == "OAuth PT" and up.headers["offset"] == "0"
    assert up.headers["file_size"] == str(req.video_path.stat().st_size)
    assert dict(httpx.QueryParams(publish.calls[0].request.content.decode()))["creation_id"] == "CONT1"
    assert saved[0] == {"container_id": "CONT1"}


def _ig_publish_mocks(publish_json: dict, media_json: dict):
    g = instagram.graph
    respx.get(g("IG1/content_publishing_limit")).mock(return_value=httpx.Response(
        200, json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]}))
    respx.post(g("IG1/media")).mock(return_value=httpx.Response(
        200, json={"id": "CONT1", "uri": "https://rupload.facebook.com/ig-api-upload/v27.0/CONT1"}))
    respx.post("https://rupload.facebook.com/ig-api-upload/v27.0/CONT1").mock(
        return_value=httpx.Response(200, json={"success": True}))
    respx.get(g("CONT1")).mock(return_value=httpx.Response(200, json={"status_code": "FINISHED"}))
    respx.post(g("IG1/media_publish")).mock(return_value=httpx.Response(200, json=publish_json))
    respx.get(g("MEDIA1")).mock(return_value=httpx.Response(200, json=media_json))


@respx.mock
@pytest.mark.parametrize("publish_json", [{"id": "MEDIA1", "config_issue": "CAPTION_NOT_ATTACHED"}, {"id": "MEDIA1"}])
def test_instagram_caption_dropped_by_meta_is_reported(req, monkeypatch, publish_json):
    sleeps: list[float] = []
    monkeypatch.setattr(instagram.time, "sleep", sleeps.append)
    _ig_publish_mocks(publish_json, {"permalink": "https://instagram.com/reel/x"})
    saved: list[dict] = []
    with httpx.Client() as http:
        r = instagram.publish({"page_token": "PT"}, "IG1", req, {}, saved.append, _noop, http)
    assert r.status == "published" and r.url.endswith("/reel/x")
    assert r.state["caption_missing"] is True and "#valorant" in r.state["caption"]
    assert "sem a legenda" in r.detail
    # so avisa depois de esperar a Meta anexar a legenda
    assert sleeps.count(instagram.CAPTION_RECHECK_S) == instagram.CAPTION_RECHECKS
    # retomada depois de publicado: continua avisando, sem publicar de novo
    with httpx.Client() as http:
        again = instagram.publish({"page_token": "PT"}, "IG1", req, dict(saved[-1]), _noop, _noop, http)
    assert again.external_id == "MEDIA1" and again.state.get("caption_missing") is True


@respx.mock
def test_instagram_caption_that_arrives_late_is_not_reported(req, monkeypatch):
    # 26/11/2026: CAPTION_NOT_ATTACHED no media_publish, post sem caption, e a legenda apareceu minutos depois
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    _ig_publish_mocks({"id": "MEDIA1", "config_issue": "CAPTION_NOT_ATTACHED"}, {})
    answers = iter([{"permalink": "https://instagram.com/reel/x"}, {"permalink": "https://instagram.com/reel/x"},
                    {"permalink": "https://instagram.com/reel/x", "caption": "legenda #valorant"}])
    media = respx.get(instagram.graph("MEDIA1")).mock(side_effect=lambda r: httpx.Response(200, json=next(answers)))
    with httpx.Client() as http:
        r = instagram.publish({"page_token": "PT"}, "IG1", req, {}, _noop, _noop, http)
    assert r.status == "published" and r.url.endswith("/reel/x") and media.call_count == 3
    assert r.detail == "" and not r.state.get("caption_missing")


@respx.mock
def test_instagram_never_publishes_twice_and_respects_quota(req, monkeypatch):
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    g = instagram.graph
    publish = respx.post(g("IG1/media_publish")).mock(return_value=httpx.Response(200, json={"id": "X"}))
    # tentativa anterior publicou, mas a resposta se perdeu: o container consta como PUBLISHED
    respx.get(g("CONT9")).mock(return_value=httpx.Response(200, json={"status_code": "PUBLISHED"}))
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        instagram.publish({"page_token": "PT"}, "IG1", req, {"container_id": "CONT9"}, _noop, _noop, http)
    assert exc.value.needs_action and not publish.called

    respx.get(g("IG1/content_publishing_limit")).mock(return_value=httpx.Response(
        200, json={"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]}))
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        instagram.publish({"page_token": "PT"}, "IG1", req, {}, _noop, _noop, http)
    assert exc.value.retryable and "Limite de 50" in str(exc.value)

    respx.get(g("me/accounts")).mock(return_value=httpx.Response(400, json={"error": {"code": 190, "message": "x"}}))
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        instagram.list_accounts("token-velho", http)
    assert exc.value.auth


@respx.mock
def test_instagram_interrupted_upload_is_sent_again_instead_of_waiting_for_expiry(req, monkeypatch):
    """O container e salvo antes do envio. Se o envio cai no meio, o container fica IN_PROGRESS e vazio ate
    expirar (24 h): a nova tentativa tem de refazer o envio, e nao ficar so consultando o status."""
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    g = instagram.graph
    respx.get(g("IG1/content_publishing_limit")).mock(return_value=httpx.Response(
        200, json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]}))
    ids = iter(["CONT1", "CONT2"])

    def new_container(request: httpx.Request) -> httpx.Response:
        cid = next(ids)
        return httpx.Response(200, json={"id": cid, "uri": f"https://rupload.facebook.com/ig-api-upload/v27.0/{cid}"})

    create = respx.post(g("IG1/media")).mock(side_effect=new_container)
    broken = respx.post("https://rupload.facebook.com/ig-api-upload/v27.0/CONT1").mock(
        side_effect=httpx.ReadError("conexão caiu"))
    upload = respx.post("https://rupload.facebook.com/ig-api-upload/v27.0/CONT2").mock(
        return_value=httpx.Response(200, json={"success": True}))
    respx.get(g("CONT1")).mock(return_value=httpx.Response(200, json={"status_code": "IN_PROGRESS"}))
    statuses = iter(["IN_PROGRESS", "FINISHED"])
    respx.get(g("CONT2")).mock(side_effect=lambda r: httpx.Response(200, json={"status_code": next(statuses)}))
    publish = respx.post(g("IG1/media_publish")).mock(return_value=httpx.Response(200, json={"id": "MEDIA1"}))
    respx.get(g("MEDIA1")).mock(return_value=httpx.Response(200, json={"permalink": "https://instagram.com/reel/x"}))

    saved: list[dict] = []
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        instagram.publish({"page_token": "PT"}, "IG1", req, {}, saved.append, _noop, http)
    assert exc.value.retryable and broken.call_count == 1
    assert saved == [{"container_id": "CONT1"}]  # sem a marca de envio confirmado

    with httpx.Client() as http:  # nova tentativa, com o estado que ficou salvo
        r = instagram.publish({"page_token": "PT"}, "IG1", req, dict(saved[-1]), saved.append, _noop, http)
    assert r.status == "published" and r.external_id == "MEDIA1"
    assert create.call_count == 2 and upload.call_count == 1  # container novo, arquivo enviado de novo
    assert publish.call_count == 1
    assert dict(httpx.QueryParams(publish.calls[0].request.content.decode()))["creation_id"] == "CONT2"
    assert saved[-3:] == [{"container_id": "CONT2"}, {"container_id": "CONT2", "uploaded": True},
                          {"container_id": "CONT2", "uploaded": True, "media_id": "MEDIA1"}]


@respx.mock
def test_instagram_confirmed_upload_still_processing_is_not_sent_again(req, monkeypatch):
    monkeypatch.setattr(instagram.time, "sleep", lambda s: None)
    g = instagram.graph
    create = respx.post(g("IG1/media")).mock(side_effect=AssertionError("não deveria criar outro container"))
    statuses = iter(["IN_PROGRESS", "IN_PROGRESS", "FINISHED"])
    respx.get(g("CONT1")).mock(side_effect=lambda r: httpx.Response(200, json={"status_code": next(statuses)}))
    publish = respx.post(g("IG1/media_publish")).mock(return_value=httpx.Response(200, json={"id": "MEDIA1"}))
    respx.get(g("MEDIA1")).mock(return_value=httpx.Response(200, json={"permalink": "https://instagram.com/reel/x"}))
    with httpx.Client() as http:
        r = instagram.publish({"page_token": "PT"}, "IG1", req, {"container_id": "CONT1", "uploaded": True},
                              _noop, _noop, http)
    assert r.external_id == "MEDIA1" and not create.called and publish.call_count == 1


# ----------------------------------------------------------------------------- TikTok
def test_tiktok_pkce_and_chunk_rules():
    verifier, challenge = tiktok.new_pkce()
    assert 43 <= len(verifier) <= 128
    assert challenge == hashlib.sha256(verifier.encode()).hexdigest()  # hexadecimal, como o TikTok exige
    url = tiktok.auth_url("estado", challenge)
    assert "code_challenge_method=S256" in url and "video.publish" in url and "tksecret" not in url
    mb = 1024 * 1024
    assert tiktok.chunk_plan(3 * mb) == (3 * mb, 1)
    assert tiktok.chunk_plan(64 * mb) == (64 * mb, 1)
    chunk, count = tiktok.chunk_plan(50_000_123 + 30 * mb)
    assert chunk == 10 * mb and count == (50_000_123 + 30 * mb) // chunk
    assert tiktok.MIN_CHUNK <= chunk <= tiktok.MAX_CHUNK


@respx.mock
def test_tiktok_inbox_upload_in_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(tiktok.time, "sleep", lambda s: None)
    video = tmp_path / "grande.mp4"
    size = 75 * 1024 * 1024 + 77
    with video.open("wb") as f:
        f.truncate(size)
    request = PublishRequest(video_path=video, cover_path=None, title="t", description="d", hashtags=[],
                             options={"tiktok_mode": "inbox"}, duration=20)
    init = respx.post(f"{tiktok.API}/post/publish/inbox/video/init/").mock(return_value=httpx.Response(
        200, json={"data": {"publish_id": "PUB1", "upload_url": "https://upload.tiktok.example/u"},
                   "error": {"code": "ok"}}))
    ranges: list[str] = []

    def put(r: httpx.Request) -> httpx.Response:
        ranges.append(r.headers["Content-Range"])
        return httpx.Response(206 if len(ranges) < 7 else 201)

    respx.put("https://upload.tiktok.example/u").mock(side_effect=put)
    respx.post(f"{tiktok.API}/post/publish/status/fetch/").mock(return_value=httpx.Response(
        200, json={"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}}))
    with httpx.Client() as http:
        r = tiktok.publish({"access_token": "t"}, request, {}, _noop, _noop, http)
    assert r.status == "sent_to_inbox" and "caixa de entrada" in r.detail
    src = json.loads(init.calls[0].request.content)["source_info"]
    assert src == {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": 10 * 1024 * 1024,
                   "total_chunk_count": 7}
    assert len(ranges) == 7 and ranges[0] == f"bytes 0-{10 * 1024 * 1024 - 1}/{size}"
    assert ranges[-1].endswith(f"-{size - 1}/{size}")  # o ultimo bloco leva o resto


@respx.mock
def test_tiktok_direct_post_rules_and_unaudited_limit(req, monkeypatch):
    monkeypatch.setattr(tiktok.time, "sleep", lambda s: None)
    respx.post(f"{tiktok.API}/post/publish/creator_info/query/").mock(return_value=httpx.Response(200, json={
        "data": {"privacy_level_options": ["SELF_ONLY"], "max_video_post_duration_sec": 600},
        "error": {"code": "ok"}}))
    direct = PublishRequest(**{**req.__dict__, "options": {"tiktok_mode": "direct"}})
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        tiktok.publish({"access_token": "t"}, direct, {}, _noop, _noop, http)
    assert exc.value.needs_action and "privacidade" in str(exc.value)  # nao existe privacidade padrao

    direct.options["privacy_level"] = "PUBLIC_TO_EVERYONE"
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        tiktok.publish({"access_token": "t"}, direct, {}, _noop, _noop, http)
    assert "indisponível" in str(exc.value)

    direct.options["privacy_level"] = "SELF_ONLY"
    respx.post(f"{tiktok.API}/post/publish/video/init/").mock(return_value=httpx.Response(403, json={
        "error": {"code": "unaudited_client_can_only_post_to_private_accounts", "message": "x"}}))
    with httpx.Client() as http, pytest.raises(PublishError) as exc:
        tiktok.publish({"access_token": "t"}, direct, {}, _noop, _noop, http)
    assert exc.value.needs_action and "não é auditado" in str(exc.value)


# ----------------------------------------------------------------------------- requisitos de arquivo
def test_platform_requirements(tiny_video, tmp_path):
    from clipador.media.ffmpeg import probe
    from clipador.media.render import render_clip

    out = render_clip(tiny_video, 0.0, 6.0, {"layout": "fill", "words": []}, tmp_path / "r", basename="c").output
    info = probe(out)
    for platform in ("youtube", "instagram", "tiktok"):
        assert validate_for_platform(platform, info) == []
    horizontal = probe(tiny_video)
    assert any("horizontal" in p for p in validate_for_platform("youtube", horizontal))
    info.duration = 2.0
    assert validate_for_platform("instagram", info) and validate_for_platform("tiktok", info)
    info.duration = 200.0
    assert any("limite" in p for p in validate_for_platform("youtube", info))


def test_caption_composition_respects_limits():
    text = compose_caption("a" * 3000, ["um", "dois"], 2200)
    assert len(text) <= 2200 and text.endswith("#um #dois")
    assert compose_caption("Oi", [], 100) == "Oi"


def test_hashtags_respect_each_platform_cap():
    """Instagram e TikTok aceitam no maximo 5 hashtags por post (contando as que estao no texto); no YouTube so
    3 aparecem junto do titulo."""
    import re

    from clipador.ai.metadata import clean_hashtags, heuristic_metadata, sanitize

    many = [f"tag{i}" for i in range(9)]
    caption = compose_caption("Clutch no #valorant com o #time", many, 2200, max_tags=5)
    assert re.findall(r"#(\w+)", caption) == ["valorant", "time", "tag0", "tag1", "tag2"]
    stuffed = compose_caption(" ".join(f"#t{i}" for i in range(7)), ["extra"], 2200, max_tags=5)
    assert len(re.findall(r"#\w+", stuffed)) == 5 and "t5 t6" in stuffed  # as excedentes viram palavras
    assert compose_caption("Sem tags", ["a", "a2"], 2200, max_tags=3).endswith("#a #a2")
    assert compose_caption("Cor &#35; e e-mail a#b", ["x"], 2200, max_tags=1).count("#x") == 1

    assert clean_hashtags(["fyp", "Valorant", "viral", "shorts", "clutch", "ace", "rank"], "youtube", 30) == [
        "Valorant", "clutch", "ace"]
    assert len(clean_hashtags(many, "instagram", 30)) == 5 and len(clean_hashtags(many, "tiktok", 30)) == 5
    meta = sanitize({"youtube": {"title": "t", "description": "d", "hashtags": many},
                     "instagram": {"caption": "c", "hashtags": many}, "tiktok": {"caption": "c", "hashtags": many}})
    assert [len(meta[p]["hashtags"]) for p in ("youtube", "instagram", "tiktok")] == [3, 5, 5]
    heur = heuristic_metadata(title="Ace no último round", transcript="", game="Valorant",
                              kind_label="Jogada impressionante", language="pt", channel="Canal Teste")
    assert heur["youtube"]["hashtags"] == ["Valorant", "CanalTeste", "Jogada"]  # especificas primeiro, sem #shorts


@respx.mock
def test_instagram_diagnosis_names_pages_without_instagram():
    from clipador.publish import instagram

    base = instagram.graph("")
    respx.get(base + "me/permissions").mock(return_value=httpx.Response(200, json={"data": [
        {"permission": "pages_show_list", "status": "granted"}, {"permission": "instagram_basic", "status": "granted"}]}))
    respx.get(base + "me/accounts").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "1", "name": "Cortes do Lucas"}]}))
    with httpx.Client() as http:
        msg = instagram.diagnose_no_account("tok", http)
    assert "Cortes do Lucas" in msg and "Contas vinculadas" in msg


@respx.mock
def test_instagram_diagnosis_without_pages_or_with_declined_permission():
    from clipador.publish import instagram

    base = instagram.graph("")
    perms = respx.get(base + "me/permissions")
    respx.get(base + "me/accounts").mock(return_value=httpx.Response(200, json={"data": []}))
    perms.mock(return_value=httpx.Response(200, json={"data": [{"permission": "pages_show_list", "status": "granted"}]}))
    with httpx.Client() as http:
        assert "nenhuma Página" in instagram.diagnose_no_account("tok", http)
    perms.mock(return_value=httpx.Response(200, json={"data": [{"permission": "pages_show_list", "status": "declined"}]}))
    with httpx.Client() as http:
        assert "pages_show_list" in instagram.diagnose_no_account("tok", http)


# ----------------------------------------------------------------------------- erros de conta e texto
def test_instagram_blocked_developer_account_is_an_account_problem_not_a_reconnect():
    r = httpx.Response(400, json={"error": {"message": "Cannot call API for app 1234567890123456 on behalf of user "
                                                       "1234567890123456", "type": "OAuthException", "code": 200}})
    exc = instagram._err(r)
    assert exc.needs_action and exc.account and not exc.auth and not exc.retryable
    assert "developers.facebook.com" in str(exc)


def test_youtube_text_is_made_safe_for_the_api():
    assert youtube.safe_text("GTA <6> chegou", 100) == "GTA ‹6› chegou"
    long = "😂" * 2000  # 4 bytes cada: o limite do YouTube e em bytes
    out = youtube.safe_text(long, 4900)
    assert len(out.encode("utf-8")) <= 4900 and out == "😂" * 1225


@respx.mock
def test_youtube_check_warns_before_testing_mode_authorization_ends():
    import time as _t

    respx.get(f"{youtube.API}/channels").mock(return_value=httpx.Response(200, json={"items": [{"id": "UC1"}]}))
    with httpx.Client() as http:
        assert youtube.check({"access_token": "a", "refresh_expires_at": _t.time() + 30 * 24 * 3600}, http) == []
        warn = youtube.check({"access_token": "a", "refresh_expires_at": _t.time() + 5 * 3600}, http)
    assert warn and "Reconecte" in warn[0]


@respx.mock
def test_youtube_token_records_when_a_testing_mode_authorization_ends():
    import time as _t

    respx.post(youtube.TOKEN_URL).mock(return_value=httpx.Response(200, json={
        "access_token": "a", "expires_in": 3599, "refresh_token": "r", "refresh_token_expires_in": 604799}))
    with httpx.Client() as http:
        tok = youtube.exchange_code("c", http)
    assert 6 * 24 * 3600 < tok["refresh_expires_at"] - _t.time() <= 604799


def test_instagram_caption_goes_without_emoji():
    # 26/11/2026: a Meta descartava a legenda inteira (CAPTION_NOT_ATTACHED) quando havia emojis
    from clipador.publish.instagram import strip_emoji

    assert strip_emoji("Ação top 😂\nComenta aí 👇\n\n🎮 Live: x\n\n#GTA6") == "Ação top\nComenta aí\n\nLive: x\n\n#GTA6"
    assert strip_emoji("Sem emoji nenhum, ção") == "Sem emoji nenhum, ção"


def test_instagram_drops_hashtags_that_lose_the_caption():
    # 26/11/2026: com #cortesdelive/#gamerbr a Meta publicava o Reel sem legenda (CAPTION_NOT_ATTACHED)
    from clipador.publish.instagram import drop_flagged_tags, safe_hashtags

    assert safe_hashtags(["GTA6", "cortesdelive", "#GamerBR", "reels"]) == ["GTA6", "reels"]
    assert drop_flagged_tags("Corte top #cortesdelive da live #GTA6") == "Corte top da live #GTA6"
    assert drop_flagged_tags("cortesdelive sem cerquilha fica") == "cortesdelive sem cerquilha fica"
