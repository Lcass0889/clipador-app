"""Identificacao do jogo (com correcao manual sempre possivel) e mapa de jogos/generos semelhantes."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from . import llm

# nome canonico -> (genero, apelidos)
GAMES: dict[str, tuple[str, tuple[str, ...]]] = {
    "Fortnite": ("battle_royale", ("fortnite",)),
    "Free Fire": ("battle_royale", ("free fire", "freefire", "ff")),
    "Call of Duty: Warzone": ("battle_royale", ("warzone", "call of duty", "cod")),
    "Apex Legends": ("battle_royale", ("apex legends", "apex")),
    "PUBG": ("battle_royale", ("pubg", "battlegrounds")),
    "Valorant": ("fps", ("valorant", "valo")),
    "Counter-Strike 2": ("fps", ("counter-strike", "counter strike", "cs2", "csgo", "cs go")),
    "Overwatch 2": ("fps", ("overwatch",)),
    "Rainbow Six Siege": ("fps", ("rainbow six", "r6")),
    "Escape from Tarkov": ("fps", ("tarkov",)),
    "Helldivers 2": ("fps", ("helldivers",)),
    "League of Legends": ("moba", ("league of legends", "lol")),
    "Dota 2": ("moba", ("dota",)),
    "Minecraft": ("sandbox", ("minecraft", "mine")),
    "Roblox": ("sandbox", ("roblox",)),
    "Terraria": ("sandbox", ("terraria",)),
    # antes do GTA V: "GTA 6" no titulo da live virava GTA V (playbook GTA 6, 5B item 1)
    "GTA VI": ("open_world", ("gta 6", "gta vi", "gta6", "gtavi", "gta-6", "gta-vi", "grand theft auto vi",
                          "grand theft auto 6")),
    "GTA V": ("open_world", ("gta", "grand theft auto", "gta rp", "fivem")),
    "Red Dead Redemption 2": ("open_world", ("red dead",)),
    "Cyberpunk 2077": ("open_world", ("cyberpunk",)),
    "Elden Ring": ("soulslike", ("elden ring",)),
    "Dark Souls": ("soulslike", ("dark souls",)),
    "Hollow Knight": ("soulslike", ("hollow knight", "silksong")),
    "Resident Evil": ("horror", ("resident evil",)),
    "Phasmophobia": ("horror", ("phasmophobia", "phasmo")),
    "Lethal Company": ("horror", ("lethal company",)),
    "Dead by Daylight": ("horror", ("dead by daylight", "dbd")),
    "Five Nights at Freddy's": ("horror", ("five nights", "fnaf")),
    "Poppy Playtime": ("horror", ("poppy playtime",)),
    "Outlast": ("horror", ("outlast",)),
    "EA Sports FC": ("sports", ("ea fc", "ea sports fc", "fifa", "fc 25", "fc 26")),
    "eFootball": ("sports", ("efootball", "pes")),
    "NBA 2K": ("sports", ("nba 2k",)),
    "Rocket League": ("sports", ("rocket league",)),
    "Forza Horizon": ("racing", ("forza",)),
    "Gran Turismo": ("racing", ("gran turismo",)),
    "F1": ("racing", ("f1 2", "formula 1")),
    "Euro Truck Simulator 2": ("sim", ("euro truck", "ets2")),
    "The Sims 4": ("sim", ("the sims", "sims 4")),
    "Stardew Valley": ("sim", ("stardew",)),
    "Among Us": ("party", ("among us",)),
    "Fall Guys": ("party", ("fall guys",)),
    "Mortal Kombat": ("fighting", ("mortal kombat",)),
    "Street Fighter 6": ("fighting", ("street fighter",)),
    "Tekken 8": ("fighting", ("tekken",)),
    "Genshin Impact": ("rpg", ("genshin",)),
    "Baldur's Gate 3": ("rpg", ("baldur", "baldurs")),
    "God of War": ("rpg", ("god of war",)),
    "The Legend of Zelda": ("rpg", ("zelda",)),
    "Pokémon": ("rpg", ("pokemon",)),
    "Palworld": ("survival", ("palworld",)),
    "Rust": ("survival", ("rust",)),
    "DayZ": ("survival", ("dayz",)),
    "ARK": ("survival", ("ark survival", "ark ascended")),
    "Subnautica": ("survival", ("subnautica",)),
    "Clash Royale": ("mobile", ("clash royale",)),
    "Brawl Stars": ("mobile", ("brawl stars",)),
}

GENRE_NAMES = {
    "battle_royale": "battle royale", "fps": "FPS", "moba": "MOBA", "sandbox": "sandbox",
    "open_world": "mundo aberto", "soulslike": "soulslike", "horror": "terror", "sports": "esportes",
    "racing": "corrida", "sim": "simulação", "party": "party game", "fighting": "luta", "rpg": "RPG",
    "survival": "sobrevivência", "mobile": "mobile",
}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def canonical(name: str) -> str:
    """Normaliza um nome digitado para o nome canonico, quando conhecido."""
    n = _norm(name).strip()
    if not n:
        return ""
    for game, (_, aliases) in GAMES.items():
        if n == _norm(game) or n in aliases:
            return game
    return name.strip()


def genre_of(game: str) -> str:
    return GAMES.get(canonical(game), ("", ()))[0]


def similar_games(game: str, limit: int = 4) -> list[str]:
    genre = genre_of(game)
    if not genre:
        return []
    return [g for g, (gen, _) in GAMES.items() if gen == genre and g != canonical(game)][:limit]


# Apelidos que tambem sao palavras ou siglas comuns ("mine" em ingles, "pés", "lol"): valem para o nome
# digitado pelo usuario (canonical), mas nao para procurar o jogo em texto livre.
AMBIGUOUS = frozenset({"mine", "valo", "lol", "pes", "ff", "cod"})
# apelido que nao vale quando vem seguido de outra edicao: "gta" seguido de 6/vi e o GTA VI, nunca o GTA V
NOT_FOLLOWED_BY: dict[str, str] = {
    "gta": r"\s*-?\s*(?:6|vi)(?![a-z0-9])",
    "grand theft auto": r"\s*-?\s*(?:6|vi)(?![a-z0-9])",
}
# apelidos que, achados no texto, identificam o jogo sem duvida (nome com a edicao): confianca alta ja na 1a mencao
STRONG_ALIASES = frozenset({"gta 6", "gta vi", "gta6", "gtavi", "gta-6", "gta-vi", "grand theft auto vi",
                            "grand theft auto 6"})


def _count_known(text: str) -> tuple[str, int]:
    """(jogo, mencoes) do jogo conhecido mais citado no texto. Um nome so conta como palavra inteira:
    "eliminei" nao e "mine", "frustrante" nao e "rust", "valor" nao e "valo"."""
    hay = f" {_norm(text)} "
    best, best_hits = "", 0
    for game, (_, aliases) in GAMES.items():
        hits = 0
        for alias in {_norm(game), *aliases} - AMBIGUOUS:  # conjunto: nome e apelido iguais contam uma vez
            # depois de um nome longo aceita numero colado ("nba 2k25", "fifa23"); letra, nunca
            after = "(?![a-z0-9])" if len(alias) <= 3 else "(?![a-z])"
            if alias in NOT_FOLLOWED_BY:
                after += f"(?!{NOT_FOLLOWED_BY[alias]})"
            hits += len(re.findall(rf"(?<![a-z0-9]){re.escape(alias)}{after}", hay))
        if hits > best_hits:
            best, best_hits = game, hits
    return best, best_hits


def match_known(text: str) -> tuple[str, float]:
    """Procura nomes conhecidos no texto. Devolve (jogo, confianca)."""
    best, best_hits = _count_known(text)
    if not best:
        return "", 0.0
    conf = min(0.9, 0.45 + 0.15 * best_hits)
    hay = f" {_norm(text)} "
    if any(re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", hay)
           for a in GAMES[best][1] if a in STRONG_ALIASES):
        conf = max(conf, 0.85)  # "GTA 6" no titulo nao deixa duvida
    return best, conf


# titulo de gravacao de live ("Cellbit ao vivo na Twitch", "Gaules - live de hoje"): o nome antes de "ao vivo" e o
# streamer, nunca o jogo
LIVE_TITLE_RE = re.compile(r"^\s*(.+?)\s+(?:ao vivo|live|em live|na live)\b", re.I)
# a IA diz que "viu" algo na imagem: so vale quando quadros com imagem foram enviados
VISUAL_CLAIM_RE = re.compile(r"(imagem|tela|quadro|frame|arte|logo|logotipo|interface|hud|cen[áa]rio|visual|"
                             r"aparece|mostra|vis[íi]vel|brilhando|personagem|mapa)", re.I)


def _not_a_game(game: str, title: str, not_games: list[str]) -> bool:
    """O "jogo" e o nome do streamer, do canal ou o sujeito do titulo da live (TS-03: jogo "Cellbit")."""
    g = _norm(game).strip()
    if not g:
        return True
    names = [_norm(n).strip() for n in not_games if n and n.strip()]
    m = LIVE_TITLE_RE.match(title or "")
    if m and _count_known(m.group(1))[0] != canonical(game):  # "GTA VI ao vivo": o sujeito do titulo e o jogo
        names.append(_norm(m.group(1)).strip())
    return any(n and (g == n or g in n.split() or n in g.split()) for n in names)


def _said(game: str, text: str) -> bool:
    """Alguma palavra do nome do jogo (ou um apelido conhecido) aparece no texto."""
    hay = f" {_norm(text)} "
    aliases = {_norm(game)} | set(GAMES.get(canonical(game), ("", ()))[1])
    words = {w for w in re.findall(r"[a-z0-9]{4,}", _norm(game)) if w not in {"the", "game", "legend", "with"}}
    return any(f" {a} " in hay for a in aliases if a) or any(re.search(rf"(?<![a-z0-9]){re.escape(w)}", hay)
                                                           for w in words)


def identify_game(*, filename: str, title: str, transcript_text: str, project_game: str = "",
                  frames: list[Path] | None = None, not_games: list[str] | None = None,
                  title_trusted: bool = True) -> dict:
    """Devolve {game, confidence, source, evidence}. A correcao manual prevalece (tratada por quem chama).

    `not_games`: nomes que nunca sao jogo (streamer, canal). Sem quadros com imagem, a resposta da IA so vale se o
    nome do jogo estiver no texto (a IA nao "ve" nada numa tela preta); com quadros, ela nao pode ser o streamer."""
    not_games = list(not_games or [])
    if project_game.strip():
        return {"game": canonical(project_game), "confidence": 1.0, "source": "project",
                "evidence": "Jogo definido no projeto."}
    known, conf = match_known(f"{filename} {title}")
    # Titulo de live nao prova o jogo: streamer deixa "JOGANDO GTA 6" no titulo e joga outra coisa. Ai o nome so
    # vale se aparecer tambem na fala; senao segue para a IA (que olha os quadros) ou fica sem jogo.
    if known and not title_trusted and not _said(known, transcript_text):
        known = ""
    if known and conf >= 0.45 and not _not_a_game(known, title, not_games):
        return {"game": known, "confidence": max(conf, 0.7), "source": "heuristic",
                "evidence": "Nome do jogo encontrado no título ou no nome do arquivo."}

    if llm.available(vision=bool(frames)) or llm.available():
        use_frames = frames if frames and llm.available(vision=True) else None
        schema = {"type": "object", "additionalProperties": False,
                  "required": ["game", "confidence", "evidence"],
                  "properties": {"game": {"type": "string"},
                                 "confidence": {"type": "number"},
                                 "evidence": {"type": "string"}}}
        prompt = (
            "Identifique qual jogo aparece neste vídeo de gameplay.\n"
            f"Nome do arquivo: {filename}\nTítulo: {title}\n"
            f"Trecho da transcrição:\n{transcript_text[:2500]}\n\n"
            "Responda com o nome oficial do jogo SOMENTE se houver evidência direta: o nome do jogo dito ou "
            "escrito, ou elementos inconfundíveis (logotipo, personagem, mapa ou interface exclusivos). Termos "
            "genéricos como placar, vida, mapa, patente, inimigo ou baú NÃO identificam um jogo. Sem evidência "
            "direta, devolva game vazio e confidence 0. confidence vai de 0 a 1. evidence: uma frase curta em "
            "português dizendo o que indicou o jogo."
        )
        try:
            data = llm.complete_json(
                "Você identifica jogos a partir de evidências. Nunca chute: sem evidência, responda vazio.",
                prompt, schema, images=use_frames, purpose="identificar_jogo", effort="low", max_tokens=2000)
            game = canonical(str(data.get("game", "")).strip())
            conf_ai = float(data.get("confidence", 0) or 0)
            evidence = str(data.get("evidence", ""))
            if game and _not_a_game(game, title, not_games):
                game = ""  # o nome do streamer (do titulo "X ao vivo na Twitch") nao e jogo
            if game and not use_frames and not _said(game, f"{filename} {title} {transcript_text}"):
                game = ""  # sem imagem enviada, so vale o jogo nomeado no texto ("Triforce" nao e "Zelda" dito)
            if game and not use_frames and VISUAL_CLAIM_RE.search(evidence) \
                    and not _said(game, f"{filename} {title} {transcript_text}"):
                game = ""
            # Modelos pequenos tendem a "chutar": so aceita com confianca alta, e o painel pede confirmacao.
            if game and conf_ai >= 0.8:
                return {"game": game, "confidence": round(min(1.0, conf_ai), 2), "source": "ai",
                        "evidence": str(data.get("evidence", ""))[:300] + " (sugestão da IA: confirme)"}
        except llm.LLMError:
            pass

    # Na fala, uma mencao isolada e fraca demais (pode ser comparacao ou erro da transcricao): so vale a partir
    # de duas, e sai como sugestao ("ai"), que o painel pede para confirmar antes de tratar como certa.
    known_t, hits_t = _count_known(transcript_text[:6000])
    if known_t and hits_t >= 2 and not _not_a_game(known_t, title, not_games):
        return {"game": known_t, "confidence": round(min(0.9, 0.45 + 0.15 * hits_t) * 0.8, 2), "source": "ai",
                "evidence": "Nome do jogo mencionado na fala (sugestão automática: confirme)."}
    return {"game": "", "confidence": 0.0, "source": "",
            "evidence": "Não foi possível identificar o jogo; informe manualmente."}
