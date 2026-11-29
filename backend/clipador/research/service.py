"""Pesquisa de Shorts de games com bom desempenho e derivacao dos perfis de edicao.

O que e medido vem da API publica (visualizacoes, curtidas, comentarios, inscritos, duracao, titulo).
O que e calculado pelo Clipador (visualizacoes por dia, relacao com o historico do canal, nota) e
identificado como metrica propria. Retencao e outros dados privados de terceiros NAO existem aqui.
Padroes visuais sao estimativas feitas sobre a miniatura publica, quando ha modelo de visao disponivel.
"""

from __future__ import annotations

import re
import statistics
import tempfile
import threading
from collections import Counter
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import httpx
from sqlalchemy import delete, select

from ..ai import games, llm
from ..config import get_settings
from ..db import session_scope, utcnow
from ..models import EditingProfile, ReferenceVideo
from ..profiles import BASE_PROFILES, PROFILE_NAMES, ensure_base_profiles
from .youtube import SHORT_MAX_SECONDS, QuotaExceeded, ResearchError, YouTubeData

MIN_REFERENCES = 15
MAX_PER_CHANNEL = 2
MIN_SAMPLE = 4  # abaixo disso o padrao e mostrado, mas nao aplicado

CATEGORY_HINTS: dict[str, tuple[str, ...]] = {
    "funny": ("funny", "engraçado", "engracado", "fail", "fails", "meme", "kkk", "troll", "hilário", "risada",
              "bug", "cômico", "comico", "wtf", "rindo", "zoeira"),
    "horror": ("terror", "horror", "scary", "susto", "jumpscare", "medo", "assustador", "creepy"),
    "tutorial": ("tutorial", "como ", "how to", "dica", "dicas", "tips", "guia", "guide", "truque", "aprenda",
                 "segredo", "configuração", "settings", "sensi"),
    "competitive": ("clutch", "ace", "1v", "highlight", "highlights", "montage", "insano", "insane", "pro",
                    "ranked", "competitivo", "headshot", "jogada", "play", "win", "vitória"),
    "story": ("história", "historia", "aconteceu", "storytime", "inesperado", "plot twist", "nunca", "quando",
              "pov", "o dia em que"),
}
REGION = {"pt": "BR", "en": "US", "es": "MX"}
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")


def _rank(values: list[float | None]) -> list[float | None]:
    """Percentil (0..1) de cada valor dentro do lote; None continua None."""
    present = sorted(v for v in values if v is not None)
    if not present:
        return [None] * len(values)
    n = len(present)
    return [None if v is None else (sum(1 for p in present if p <= v) - 0.5) / n for v in values]


def score_batch(items: list[dict]) -> None:
    """Nota 0..100 do Clipador. Combina velocidade, desempenho relativo ao canal e engajamento,
    para nao favorecer apenas canais grandes. E uma metrica propria, nao um dado do YouTube."""
    vpd = _rank([it.get("views_per_day") for it in items])
    rel = _rank([it.get("outlier_ratio") if it.get("outlier_ratio") is not None else it.get("subs_ratio")
                 for it in items])
    eng = _rank([it.get("engagement_rate") for it in items])
    vol = _rank([float(it["views"]) if it.get("views") else None for it in items])
    for i, it in enumerate(items):
        parts = {"velocidade": (vpd[i], 0.30), "relativo_ao_canal": (rel[i], 0.32),
                 "engajamento": (eng[i], 0.18), "volume": (vol[i], 0.20)}
        total_w = sum(w for v, w in parts.values() if v is not None)
        it["score"] = round(100 * sum(v * w for v, w in parts.values() if v is not None) / total_w, 1) \
            if total_w else 0.0
        it["score_parts"] = {k: (round(v, 3) if v is not None else None) for k, (v, _) in parts.items()}


def classify_heuristic(title: str, description: str, tags: list[str]) -> str:
    hay = f"{title} {' '.join(tags)} {description[:200]}".lower()
    best, hits = "competitive", 0
    for cat, hints in CATEGORY_HINTS.items():
        n = sum(hay.count(h) for h in hints)
        if n > hits:
            best, hits = cat, n
    return best


def classify_with_llm(items: list[dict]) -> dict[str, str]:
    """Classifica titulos em lote. Devolve {id: categoria}."""
    schema = {"type": "object", "additionalProperties": False, "required": ["items"],
              "properties": {"items": {"type": "array", "items": {
                  "type": "object", "additionalProperties": False, "required": ["id", "category"],
                  "properties": {"id": {"type": "string"},
                                 "category": {"type": "string", "enum": list(BASE_PROFILES)}}}}}}
    out: dict[str, str] = {}
    for i in range(0, len(items), 25):
        batch = items[i:i + 25]
        listing = "\n".join(f"{it['id']} | {it['title'][:110]} | tags: {', '.join(it.get('tags', [])[:6])}"
                            for it in batch)
        user = (
            "Classifique cada Short de game em UMA categoria de edição:\n"
            "- competitive: gameplay competitivo e highlights\n- funny: momentos engraçados e fails\n"
            "- horror: terror, suspense e sustos\n- tutorial: tutoriais e dicas rápidas\n"
            "- story: histórias e acontecimentos inesperados\n\n"
            "Use apenas o título e as tags (texto público). Formato: id | título | tags\n" + listing
        )
        try:
            data = llm.complete_json("Você classifica vídeos curtos de games pelo título.", user, schema,
                                     purpose="classificar_referencias", effort="low", max_tokens=4000)
        except llm.LLMError:
            break
        for row in data.get("items", []) or []:
            if row.get("category") in BASE_PROFILES:
                out[str(row.get("id"))] = row["category"]
    return out


def title_features(title: str) -> dict:
    letters = [c for c in title if c.isalpha()]
    return {
        "title_len": len(title),
        "title_emoji": bool(EMOJI.search(title)),
        "title_caps": (sum(1 for c in letters if c.isupper()) / len(letters) > 0.6) if letters else False,
        "title_question": "?" in title,
        "title_exclaim": "!" in title,
        "title_number": bool(re.search(r"\d", title)),
        "title_hashtags": re.findall(r"#(\w+)", title),
    }


VISION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["layout", "captions_visible", "caption_position", "caption_case", "caption_color",
                 "context_text", "face_visible"],
    "properties": {
        "layout": {"type": "string", "enum": ["tela_cheia", "facecam_em_cima", "facecam_no_canto",
                                              "faixa_com_fundo", "outro"]},
        "captions_visible": {"type": "boolean"},
        "caption_position": {"type": "string", "enum": ["topo", "meio", "base", "nenhuma"]},
        "caption_case": {"type": "string", "enum": ["maiusculas", "misto", "nenhuma"]},
        "caption_color": {"type": "string"},
        "context_text": {"type": "boolean"},
        "face_visible": {"type": "boolean"},
    },
}


def analyze_thumbnail(url: str) -> dict | None:
    """Estimativa visual feita sobre a miniatura publica (a imagem nao e armazenada)."""
    if not url or not llm.available(vision=True):
        return None
    try:
        r = httpx.get(url, timeout=20)
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    with tempfile.TemporaryDirectory(dir=get_settings().temp_dir) as td:
        path = Path(td) / "thumb.jpg"
        path.write_bytes(r.content)
        try:
            return llm.complete_json(
                "Você descreve objetivamente o que aparece em uma miniatura de vídeo curto de game.",
                "Descreva apenas o que é visível na imagem: layout (gameplay em tela cheia, facecam em cima, "
                "facecam no canto, faixa de vídeo com fundo desfocado), se há legenda/texto de fala queimado na "
                "imagem, posição e caixa da legenda, cor principal da legenda (nome simples da cor), se há texto "
                "de contexto/título na tela e se aparece um rosto. Se não der para ver, responda 'nenhuma'/false.",
                VISION_SCHEMA, images=[path], purpose="analisar_miniatura", effort="low", max_tokens=2000)
        except llm.LLMError:
            return None


# ----------------------------------------------------------------------------- pesquisa
def refresh_references(game: str, language: str = "pt", *, is_cancelled: Callable[[], bool] | None = None,
                       client: YouTubeData | None = None, vision_limit: int = 12) -> dict:
    """Pesquisa, pontua, classifica e grava as referencias de um jogo; depois recalcula os perfis."""
    game = games.canonical(game)
    if not game:
        raise ResearchError("Informe o jogo para pesquisar referências.")
    yt = client or YouTubeData()
    now = utcnow()
    region = REGION.get(language, "")
    found: dict[str, dict] = {}

    def run(q: str, scope: str, order: str, days: int) -> None:
        if is_cancelled and is_cancelled():
            return
        ids = yt.search(q, order=order, published_after=now - timedelta(days=days), language=language,
                        region=region)
        for vid in ids:
            found.setdefault(vid, {"scope": scope, "query": q})

    quota_note = ""
    try:
        run(f"{game} shorts", "game", "viewCount", 30)    # sucessos recentes
        run(f"{game} shorts", "game", "viewCount", 180)   # desempenho mantido por mais tempo
        run(f"{game} #shorts", "game", "relevance", 365)
        if len(found) < MIN_REFERENCES:
            for other in games.similar_games(game, 2):
                run(f"{other} shorts", "similar", "viewCount", 90)
        if len(found) < MIN_REFERENCES:
            genre = games.GENRE_NAMES.get(games.genre_of(game), "")
            run(f"{genre} gameplay shorts".strip(), "genre", "viewCount", 90)
    except QuotaExceeded as exc:
        if not found:
            raise
        quota_note = str(exc)

    details = yt.videos(list(found))
    items: list[dict] = []
    for d in details:
        if not d["duration"] or d["duration"] > SHORT_MAX_SECONDS or not d["views"]:
            continue
        if language and d["language"] and d["language"] != language:
            continue
        age_days = max(1.0, (now - d["published_at"]).total_seconds() / 86400) if d["published_at"] else None
        d.update(found[d["id"]])
        d["views_per_day"] = round(d["views"] / age_days, 2) if age_days else None
        d["engagement_rate"] = round(((d["likes"] or 0) + (d["comments"] or 0)) / d["views"], 5) \
            if d["likes"] is not None or d["comments"] is not None else None
        items.append(d)
    if not items:
        raise ResearchError("A pesquisa não retornou Shorts com dados suficientes para este jogo e idioma.")

    channels = yt.channels([it["channel_id"] for it in items])
    for it in items:
        ch = channels.get(it["channel_id"], {})
        it["channel_subs"] = ch.get("subs")
        it["subs_ratio"] = round(it["views"] / ch["subs"], 3) if ch.get("subs") else None
        it["outlier_ratio"] = None
        it["channel_median_views"] = None

    # desempenho relativo ao historico publico do proprio canal (para os candidatos mais promissores)
    score_batch(items)
    by_score = sorted(items, key=lambda x: x["score"], reverse=True)
    checked: set[str] = set()
    try:
        for it in by_score[:40]:
            cid = it["channel_id"]
            if cid in checked or len(checked) >= 14 or (is_cancelled and is_cancelled()):
                continue
            checked.add(cid)
            recent = yt.recent_upload_ids(channels.get(cid, {}).get("uploads", ""), 30)
            stats = [v["views"] for v in yt.videos(recent) if v["views"] and 0 < v["duration"] <= SHORT_MAX_SECONDS]
            if len(stats) >= 5:
                med = float(statistics.median(stats))
                for other in items:
                    if other["channel_id"] == cid and med > 0:
                        other["channel_median_views"] = med
                        other["outlier_ratio"] = round(other["views"] / med, 2)
    except QuotaExceeded as exc:
        quota_note = str(exc)
    score_batch(items)

    # no maximo N videos por canal: evita que um unico canal grande domine as referencias
    items.sort(key=lambda x: x["score"], reverse=True)
    per_channel: Counter = Counter()
    kept: list[dict] = []
    for it in items:
        if per_channel[it["channel_id"]] >= MAX_PER_CHANNEL:
            continue
        per_channel[it["channel_id"]] += 1
        kept.append(it)
    kept = kept[:60]

    ai_cats = classify_with_llm(kept) if llm.available() else {}
    vision_done = 0
    for it in kept:
        it["category"] = ai_cats.get(it["id"]) or classify_heuristic(it["title"], it["description"], it["tags"])
        it["category_source"] = "ia" if it["id"] in ai_cats else "heurística"
        feats = title_features(it["title"])
        feats["is_short_basis"] = "duração ≤ 3 min (a API não informa o formato vertical)"
        if vision_done < vision_limit and not (is_cancelled and is_cancelled()):
            visual = analyze_thumbnail(it["thumbnail"])
            if visual:
                feats["visual"] = visual
                feats["visual_basis"] = "estimado pela miniatura pública"
                vision_done += 1
        it["features"] = feats

    with session_scope() as db:
        for it in kept:
            row = db.scalars(select(ReferenceVideo).where(
                ReferenceVideo.platform == "youtube", ReferenceVideo.external_id == it["id"])).first()
            if row is None:
                row = ReferenceVideo(platform="youtube", external_id=it["id"],
                                     url=f"https://www.youtube.com/shorts/{it['id']}")
                db.add(row)
            row.title, row.description, row.tags = it["title"], it["description"][:1500], it["tags"]
            row.channel_id, row.channel_title = it["channel_id"], it["channel_title"]
            row.published_at, row.duration = it["published_at"], it["duration"]
            row.views, row.likes, row.comments = it["views"], it["likes"], it["comments"]
            row.channel_subs, row.channel_median_views = it["channel_subs"], it["channel_median_views"]
            row.views_per_day, row.engagement_rate = it["views_per_day"], it["engagement_rate"]
            row.outlier_ratio, row.score, row.score_parts = it["outlier_ratio"], it["score"], it["score_parts"]
            row.game, row.language, row.scope = game, language, it["scope"]
            row.category, row.category_source = it["category"], it["category_source"]
            row.features, row.thumbnail_url, row.query = it["features"], it["thumbnail"], it["query"]
            row.fetched_at = row.analyzed_at = now
    purge_old_references()  # antes de recalcular: os perfis saem so do que continua gravado
    derived = rebuild_profiles(game, language)
    return {"game": game, "language": language, "found": len(found), "kept": len(kept),
            "vision_analyzed": vision_done, "profiles": derived, "note": quota_note,
            "analyzed_at": now.isoformat()}


def purge_old_references() -> int:
    """Apaga dados publicos nao atualizados ha mais de 30 dias (exigencia das politicas da API).

    O que foi calculado a partir deles sai junto: todo perfil de jogo que ainda aponta para uma referencia que
    nao existe mais e refeito so com as que sobraram (sem nenhuma, volta a valer a base editorial)."""
    cutoff = utcnow() - timedelta(days=min(30, get_settings().reference_max_age_days))
    with session_scope() as db:
        result = db.execute(delete(ReferenceVideo).where(ReferenceVideo.fetched_at < cutoff))
        removed = int(result.rowcount or 0)
        left_ids: set[int] = set()
        left_pairs: set[tuple[str, str]] = set()
        for ref_id, game, language in db.execute(
                select(ReferenceVideo.id, ReferenceVideo.game, ReferenceVideo.language)).all():
            left_ids.add(ref_id)
            left_pairs.add((game, language))
        # Os cinco perfis genericos (jogo "") nao vem de referencias e ficam de fora. A conferencia vale mesmo
        # sem nada apagado agora: conserta perfis que ficaram orfaos em limpezas anteriores.
        stale = {(p.game, p.language) for p in db.scalars(select(EditingProfile).where(
            EditingProfile.game != "", EditingProfile.sample_size > 0)).all()
            if (p.game, p.language) not in left_pairs or not set(p.reference_ids or []) <= left_ids}
    for game, language in sorted(stale):  # fora da transacao acima: rebuild_profiles abre a propria
        rebuild_profiles(game, language)
    return removed


def _majority(values: list, min_share: float = 0.6):
    if not values:
        return None, 0.0
    val, count = Counter(values).most_common(1)[0]
    share = count / len(values)
    return (val if share >= min_share else None), share


INFORMATIVE_PATHS = ("captions.enabled_share", "layout.observed")  # mostrados, nunca aplicados ao plano

# Um recalculo de perfis por vez (ler as referencias, calcular, gravar). A limpeza e a pesquisa rodam em threads
# diferentes: sem isto, a limpeza podia ler as referencias de um jogo antes de a pesquisa gravar as novas e gravar
# o perfil vazio depois dela, e o jogo ficava na base editorial, com referencias novas, ate a pesquisa seguinte.
_REBUILD_LOCK = threading.Lock()


def rebuild_profiles(game: str, language: str) -> dict:
    """Recalcula os ajustes de cada perfil a partir das referencias gravadas. Devolve {perfil: n}."""
    out: dict[str, int] = {}
    with _REBUILD_LOCK, session_scope() as db:
        ensure_base_profiles(db)
        refs = db.scalars(select(ReferenceVideo).where(
            ReferenceVideo.game == game, ReferenceVideo.language == language)
            .order_by(ReferenceVideo.score.desc())).all()
        for key, base in BASE_PROFILES.items():
            group = [r for r in refs if r.category == key][:20]
            n = len(group)
            derived: dict[str, dict] = {}
            enough = n >= MIN_SAMPLE
            conf = f"hipótese (n={n})" if enough else f"amostra insuficiente (n={n})"
            if n:
                durs = sorted(r.duration for r in group if r.duration)
                if durs:
                    med = statistics.median(durs)
                    q1 = durs[max(0, len(durs) // 4)]
                    q3 = durs[min(len(durs) - 1, (3 * len(durs)) // 4)]
                    lo = max(8.0, min(base["duration"]["min"], q1))
                    hi = min(float(SHORT_MAX_SECONDS), max(q3, lo + 6))
                    for path, val, label in (("duration.target", round(med), "Duração-alvo"),
                                             ("duration.min", round(lo), "Duração mínima"),
                                             ("duration.max", round(hi), "Duração máxima")):
                        derived[path] = {"value": val, "display": f"{val} s", "label": label, "n": len(durs),
                                         "apply": enough, "confidence": conf,
                                         "evidence": f"Mediana {med:.0f} s (quartis {q1:.0f}–{q3:.0f} s) nas referências."}
                lens = [r.features.get("title_len", 0) for r in group if r.features]
                emoji = sum(1 for r in group if (r.features or {}).get("title_emoji")) / n
                caps = sum(1 for r in group if (r.features or {}).get("title_caps")) / n
                quest = sum(1 for r in group if (r.features or {}).get("title_question")) / n
                tags = Counter(t.lower() for r in group for t in (r.features or {}).get("title_hashtags", []))
                # chaves fixas por tipo de padrao: a escolha de ligar/desligar feita pelo usuario acompanha o
                # mesmo padrao entre uma atualizacao e outra (uma chave por posicao mudaria de significado)
                patterns = [("title.length", f"Títulos com mediana de {statistics.median(lens):.0f} caracteres")] \
                    if lens else []
                if emoji >= 0.4:
                    patterns.append(("title.emoji", f"{emoji:.0%} usam emoji no título"))
                if caps >= 0.4:
                    patterns.append(("title.caps", f"{caps:.0%} escrevem o título em maiúsculas"))
                if quest >= 0.3:
                    patterns.append(("title.question", f"{quest:.0%} usam pergunta no título"))
                if tags:
                    patterns.append(("title.hashtags", "Hashtags frequentes: "
                                     + ", ".join(f"#{t}" for t, _ in tags.most_common(4))))
                for path, ptxt in patterns:
                    derived[path] = {"value": ptxt, "display": ptxt, "label": "Título (padrão)",
                                     "n": n, "apply": enough, "confidence": conf,
                                     "evidence": "Contagem sobre os títulos públicos das referências."}
                visuals = [r.features["visual"] for r in group if (r.features or {}).get("visual")]
                nv = len(visuals)
                if nv:
                    vconf = f"hipótese (n={nv}, estimado por miniatura)" if nv >= MIN_SAMPLE \
                        else f"amostra insuficiente (n={nv})"
                    with_caps = [v for v in visuals if v.get("captions_visible")]
                    share_caps = len(with_caps) / nv
                    derived["captions.enabled_share"] = {
                        "value": round(share_caps, 2), "display": f"{share_caps:.0%} mostram legenda na miniatura",
                        "label": "Uso de legendas", "n": nv, "apply": False, "confidence": vconf,
                        "evidence": "Presença de legenda visível na miniatura pública (informativo)."}
                    case, share = _majority([v.get("caption_case") for v in with_caps
                                             if v.get("caption_case") in ("maiusculas", "misto")])
                    if case and len(with_caps) >= MIN_SAMPLE:
                        derived["captions.uppercase"] = {
                            "value": case == "maiusculas", "label": "Legenda em maiúsculas",
                            "display": "sim" if case == "maiusculas" else "não", "n": len(with_caps), "apply": True,
                            "confidence": vconf, "evidence": f"{share:.0%} das legendas visíveis usam esse padrão."}
                    pos, share = _majority([v.get("caption_position") for v in with_caps
                                            if v.get("caption_position") in ("topo", "meio", "base")])
                    if pos and len(with_caps) >= MIN_SAMPLE:
                        value = {"topo": 0.22, "meio": 0.55, "base": 0.70}[pos]
                        derived["captions.position"] = {
                            "value": value, "label": "Posição da legenda", "display": pos, "n": len(with_caps),
                            "apply": True, "confidence": vconf,
                            "evidence": f"{share:.0%} das legendas visíveis ficam nessa faixa (dentro da área segura)."}
                    layout, share = _majority([v.get("layout") for v in visuals], 0.5)
                    if layout:
                        derived["layout.observed"] = {
                            "value": layout, "label": "Layout mais comum", "display": layout.replace("_", " "),
                            "n": nv, "apply": False, "confidence": vconf,
                            "evidence": f"{share:.0%} das miniaturas (informativo: o layout é escolhido pelo seu vídeo)."}
                    ctx_share = sum(1 for v in visuals if v.get("context_text")) / nv
                    if nv >= MIN_SAMPLE:
                        derived["hook.enabled"] = {
                            "value": ctx_share >= 0.35, "label": "Texto de contexto na tela",
                            "display": f"{ctx_share:.0%} usam", "n": nv, "apply": True, "confidence": vconf,
                            "evidence": "Presença de texto de contexto/título nas miniaturas."}
            row = db.scalars(select(EditingProfile).where(
                EditingProfile.key == key, EditingProfile.game == game,
                EditingProfile.language == language)).first()
            if row is None:
                row = EditingProfile(key=key, name=f"{PROFILE_NAMES[key]} · {game}", game=game, language=language,
                                     base=base)
                db.add(row)
            row.base = base
            # O que o usuario ligou ou desligou na tela de referencias (api/research.patch_profile) vale mais
            # que o padrao recalculado pelo tamanho da amostra. Os dois itens informativos nunca sao aplicados.
            previous = row.derived or {}
            for path, item in derived.items():
                old = previous.get(path)
                if path not in INFORMATIVE_PATHS and isinstance(old, dict) \
                        and isinstance(old.get("user_apply"), bool):
                    item["apply"] = item["user_apply"] = old["user_apply"]
            row.derived = derived
            row.reference_ids = [r.id for r in group]
            row.sample_size = n
            row.analyzed_at = utcnow()
            out[key] = n
    return out


def ensure_fresh_references(game: str, language: str, *, max_age_days: int = 7,
                            is_cancelled: Callable[[], bool] | None = None) -> str:
    """Atualiza as referencias do jogo se estiverem ausentes ou antigas. Devolve uma nota para o usuario."""
    if not get_settings().youtube_api_key:
        return ("Pesquisa de referências desativada: configure CLIPADOR_YOUTUBE_API_KEY. "
                "Os perfis usam a base editorial padrão.")
    game = games.canonical(game)
    if not game:
        return "Jogo não identificado: informe o jogo para pesquisar referências específicas."
    with session_scope() as db:
        newest = db.scalar(select(ReferenceVideo.fetched_at).where(
            ReferenceVideo.game == game, ReferenceVideo.language == language)
            .order_by(ReferenceVideo.fetched_at.desc()).limit(1))
    if newest and newest > utcnow() - timedelta(days=max(1, min(30, max_age_days))):
        return f"Referências de {game} atualizadas em {newest:%d/%m/%Y}."
    result = refresh_references(game, language, is_cancelled=is_cancelled)
    note = f"{result['kept']} referências de {game} analisadas em {utcnow():%d/%m/%Y}."
    return note + (f" Aviso: {result['note']}" if result["note"] else "")
