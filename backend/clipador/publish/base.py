"""Contrato comum das integracoes de publicacao e validacao dos arquivos por plataforma.

Nenhuma integracao devolve sucesso sem confirmacao da API da plataforma. Quando a publicacao
automatica nao e possivel, o erro explica o motivo e a exportacao manual continua disponivel.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..media.ffmpeg import MediaInfo

PLATFORMS = {"youtube": "YouTube Shorts", "instagram": "Instagram Reels", "tiktok": "TikTok"}

# Hashtags por post. Instagram: teto de 5 desde dez/2025 (antes 30). TikTok: aviso no app limita a 5 desde
# ago/2025. YouTube: so as 3 primeiras aparecem junto do titulo (docs/edicao-profissional.md).
HASHTAG_MAX = {"youtube": 3, "instagram": 5, "tiktok": 5}

# Requisitos conferidos na documentacao oficial em 12/11/2026 (ver docs/integracoes.md).
SPECS: dict[str, dict[str, Any]] = {
    "youtube": {"min_s": 1, "max_s": 180, "max_bytes": 256 * 1024 ** 3, "min_fps": 1, "max_fps": 60,
                "codecs": ("h264", "hevc", "vp9", "av1"), "note": "Vertical ou quadrado com até 3 min vira Short."},
    "instagram": {"min_s": 3, "max_s": 900, "max_bytes": 300 * 1024 ** 2, "min_fps": 23, "max_fps": 60,
                  "codecs": ("h264", "hevc"), "max_width": 1920, "note": "MP4/MOV, AAC até 48 kHz, 9:16 recomendado."},
    "tiktok": {"min_s": 3, "max_s": 600, "max_bytes": 4 * 1024 ** 3, "min_fps": 23, "max_fps": 60,
               "codecs": ("h264", "hevc", "vp8", "vp9"), "min_side": 360, "max_side": 4096,
               "note": "MP4 H.264 recomendado; o limite real depende da conta."},
}
# Corte longo horizontal (plan["format"] == "horizontal"): no YouTube e um video comum, nao um Short, entao o
# limite de 3 min e a regra "vertical ou quadrado" nao valem. Video comum: ate 12 h ou 256 GB (contas sem
# verificacao ficam em 15 min, e o proprio YouTube avisa). Instagram e TikTok seguem com os limites de SPECS.
LONG_FORM_SPECS: dict[str, dict[str, Any]] = {
    "youtube": {"max_s": 12 * 3600, "note": "Corte longo horizontal: vídeo comum do YouTube (não é Short)."},
}
FORMATS = ("vertical", "horizontal")


def platform_label(platform: str, fmt: str = "vertical") -> str:
    """Nome para mostrar ao usuario: o corte longo vai para o YouTube como video comum, nao como Short."""
    if fmt == "horizontal" and platform == "youtube":
        return "YouTube"
    return PLATFORMS.get(platform, platform)


class PublishError(Exception):
    """Falha de publicacao. `retryable`: vale tentar de novo. `needs_action`: o usuario precisa agir."""

    def __init__(self, message: str, *, retryable: bool = False, needs_action: bool = False,
                 retry_after: int | None = None, auth: bool = False, account: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.needs_action = needs_action
        self.retry_after = retry_after
        self.auth = auth
        # `account`: o problema e da conta (bloqueio, confirmacao pendente), nao do video. Quando a checagem das
        # contas voltar a passar, as publicacoes paradas por isso sao reagendadas sozinhas.
        self.account = account or auth


@dataclass
class PublishRequest:
    video_path: Path
    cover_path: Path | None
    title: str
    description: str
    hashtags: list[str]
    options: dict[str, Any]
    duration: float
    cover_offset_s: float = 1.0
    fmt: str = "vertical"  # "horizontal" = corte longo 16:9 (no YouTube, video comum)


@dataclass
class PublishResult:
    status: str  # published | sent_to_inbox
    external_id: str = ""
    url: str = ""
    detail: str = ""
    state: dict[str, Any] = field(default_factory=dict)


StateSaver = Callable[[dict[str, Any]], None]
Progress = Callable[[float, str], None]


def validate_for_platform(platform: str, info: MediaInfo, fmt: str = "vertical") -> list[str]:
    """Lista de problemas que impedem a publicacao nessa plataforma (vazia = ok).

    `fmt` = "horizontal" e o corte longo: no YouTube ele e um video comum (as regras de Short nao valem); no
    TikTok (10 min) e no Instagram (15 min) a duracao continua sendo conferida.
    """
    long_form = fmt == "horizontal"
    spec = {**SPECS[platform], **(LONG_FORM_SPECS.get(platform, {}) if long_form else {})}
    problems: list[str] = []
    w, h = info.display_size
    if info.duration < spec["min_s"]:
        problems.append(f"Duração menor que o mínimo de {spec['min_s']} s.")
    if info.duration > spec["max_s"]:
        problem = f"Duração de {info.duration:.0f} s passa do limite de {spec['max_s']} s."
        if long_form:
            # no YouTube o corte longo e video comum: "YouTube", nunca "YouTube Shorts", e nao manda publicar la
            where = "divida em partes" if platform == "youtube" else "publique no YouTube ou divida em partes"
            problem += (f" Corte longo ({info.duration / 60:.0f} min): no {platform_label(platform, fmt)} o máximo "
                        f"é {spec['max_s'] // 60} min; {where}.")
        problems.append(problem)
    if info.size_bytes > spec["max_bytes"]:
        problems.append(f"Arquivo de {info.size_bytes / 1024 ** 2:.0f} MB passa do limite da plataforma.")
    if info.fps and not (spec["min_fps"] - 0.5 <= info.fps <= spec["max_fps"] + 0.5):
        problems.append(f"Taxa de quadros {info.fps:.0f} fora da faixa {spec['min_fps']}–{spec['max_fps']}.")
    if info.video_codec and info.video_codec not in spec["codecs"]:
        problems.append(f"Codec de vídeo {info.video_codec} não é aceito.")
    if spec.get("max_width") and w > spec["max_width"]:
        problems.append(f"Largura {w}px passa do máximo de {spec['max_width']}px.")
    if spec.get("min_side") and min(w, h) < spec["min_side"]:
        problems.append("Resolução abaixo do mínimo da plataforma.")
    if platform == "youtube" and w > h and not long_form:
        problems.append("O vídeo é horizontal: o YouTube não o classificaria como Short.")
    if not info.has_audio and platform in ("instagram", "tiktok"):
        problems.append("O arquivo não tem faixa de áudio.")
    return problems


HASHTAG_RE = re.compile(r"(?<![\w#&])#(\w+)")


def compose_caption(text: str, hashtags: list[str], limit: int, max_tags: int | None = None) -> str:
    """Texto + hashtags no fim. Com `max_tags`, o total (as do texto mais as da lista) respeita o teto da
    plataforma: Instagram e TikTok aceitam no maximo 5 por post desde 2025."""
    body = text.strip()
    tag_list = [t for t in hashtags if t]
    if max_tags is not None:
        inline = HASHTAG_RE.findall(body)
        if len(inline) > max_tags:
            seen_inline = 0

            def keep(match: re.Match) -> str:
                nonlocal seen_inline
                seen_inline += 1
                return match.group(0) if seen_inline <= max_tags else match.group(1)

            body = HASHTAG_RE.sub(keep, body)  # as excedentes viram palavras comuns
            inline = inline[:max_tags]
        used = {t.lower() for t in inline}
        tag_list = [t for t in tag_list if t.lower() not in used][:max(0, max_tags - len(inline))]
    tags = " ".join(f"#{t}" for t in tag_list)
    full = f"{body}\n\n{tags}".strip() if tags else body
    if len(full) <= limit:
        return full
    room = max(0, limit - len(tags) - 3)
    return (body[:room].rstrip() + "…\n\n" + tags).strip()[:limit]
