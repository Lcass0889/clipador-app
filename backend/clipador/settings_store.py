"""Chaves e ajustes editaveis pelo painel, gravados no arquivo de configuracao (formato .env).

Regras (docs/desktop-contrato.md, secao 4.2):
- so entram as chaves da lista permitida abaixo;
- segredos nunca voltam para o navegador: so se informa se estao configurados;
- a gravacao e atomica e preserva comentarios e linhas que o Clipador nao conhece;
- depois de gravar, as configuracoes sao recarregadas sem reiniciar o programa.
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

from .config import Settings, get_settings

log = logging.getLogger("clipador.settings")

MAX_VALUE_LENGTH = 2000
_SAFE_UNQUOTED = re.compile(r"[A-Za-z0-9_.:/@%+,=~-]+")
_lock = threading.Lock()


class StoreError(Exception):
    """Erro com mensagem pronta para o usuario. `status_code` e o codigo HTTP correspondente."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    help: str = ""
    secret: bool = False
    type: str = "text"  # text | number | select
    options: tuple[tuple[str, str], ...] = ()  # (valor, rotulo), so para select
    minimum: float | None = None
    maximum: float | None = None
    url: bool = False

    @property
    def attr(self) -> str:
        return self.key.removeprefix("CLIPADOR_").lower()


@dataclass(frozen=True)
class GroupSpec:
    key: str
    label: str
    help: str
    doc_anchor: str  # ancora da secao correspondente em docs/integracoes.md ("" quando nao ha secao)
    fields: tuple[FieldSpec, ...]


GROUPS: tuple[GroupSpec, ...] = (
    GroupSpec(
        "youtube_research", "Pesquisa de referências (YouTube)",
        "Chave de API do Google usada só para pesquisar vídeos públicos de referência; ela não publica nada.",
        "1-pesquisa-de-referências--youtube-data-api-v3-chave-de-api",
        (
            FieldSpec("CLIPADOR_YOUTUBE_API_KEY", "Chave da API", secret=True,
                      help="Criada no Google Cloud Console, com a YouTube Data API v3 ativada no projeto."),
        ),
    ),
    GroupSpec(
        "twitch_clips", "Clipes dos espectadores (Twitch)",
        "App da Twitch usado só para ler os clipes públicos que o público fez de uma VOD; ele não baixa nem publica nada.",
        "8-clipes-dos-espectadores--twitch-api-helix",
        (
            FieldSpec("CLIPADOR_TWITCH_CLIENT_ID", "ID do cliente (client ID)",
                      help="Criado em dev.twitch.tv/console, em Aplicativos → Registrar seu aplicativo."),
            FieldSpec("CLIPADOR_TWITCH_CLIENT_SECRET", "Chave secreta do cliente", secret=True),
        ),
    ),
    GroupSpec(
        "youtube_oauth", "Publicação no YouTube Shorts",
        "Cliente OAuth do Google que permite conectar seus canais e publicar Shorts.",
        "2-youtube-shorts--publicação",
        (
            FieldSpec("CLIPADOR_GOOGLE_CLIENT_ID", "ID do cliente",
                      help="Cliente OAuth do tipo “Aplicativo da Web”; termina em .apps.googleusercontent.com."),
            FieldSpec("CLIPADOR_GOOGLE_CLIENT_SECRET", "Chave secreta do cliente", secret=True),
        ),
    ),
    GroupSpec(
        "instagram_oauth", "Publicação no Instagram Reels",
        "App da Meta que permite conectar contas profissionais do Instagram e publicar Reels.",
        "3-instagram-reels--publicação",
        (
            FieldSpec("CLIPADOR_INSTAGRAM_APP_ID", "ID do app"),
            FieldSpec("CLIPADOR_INSTAGRAM_APP_SECRET", "Chave secreta do app", secret=True),
        ),
    ),
    GroupSpec(
        "tiktok_oauth", "Publicação no TikTok",
        "App do TikTok for Developers que permite enviar vídeos para a sua conta.",
        "4-tiktok--publicação-leia-as-limitações",
        (
            FieldSpec("CLIPADOR_TIKTOK_CLIENT_KEY", "Chave do cliente (client key)", secret=True,
                      help="Identificador do app no TikTok for Developers."),
            FieldSpec("CLIPADOR_TIKTOK_CLIENT_SECRET", "Chave secreta do cliente", secret=True),
        ),
    ),
    GroupSpec(
        "ai", "Inteligência artificial",
        "Define qual IA escolhe os cortes e escreve os títulos; sem nenhuma, o Clipador usa regras locais.",
        "6-inteligência-artificial",
        (
            FieldSpec("CLIPADOR_LLM_PROVIDER", "Provedor de IA", type="select", options=(
                ("auto", "Automático (Claude se houver chave; senão, Ollama)"),
                ("anthropic", "Claude (API da Anthropic)"),
                ("ollama", "Ollama (local, sem custo por uso)"),
                ("none", "Nenhum (regras locais)"),
            )),
            FieldSpec("CLIPADOR_ANTHROPIC_API_KEY", "Chave da API da Anthropic", secret=True,
                      help="Criada em console.anthropic.com. O uso é cobrado pela Anthropic."),
            FieldSpec("CLIPADOR_ANTHROPIC_MODEL", "Modelo do Claude"),
            FieldSpec("CLIPADOR_OLLAMA_URL", "Endereço do Ollama", url=True),
            FieldSpec("CLIPADOR_OLLAMA_MODEL", "Modelo do Ollama para texto",
                      help="Deixe vazio para o Clipador escolher entre os modelos instalados."),
            FieldSpec("CLIPADOR_OLLAMA_VISION_MODEL", "Modelo do Ollama para imagens",
                      help="Deixe vazio para o Clipador escolher entre os modelos instalados."),
        ),
    ),
    GroupSpec(
        "processing", "Processamento",
        "Como o Clipador transcreve a fala e codifica os vídeos na sua máquina.",
        "6-inteligência-artificial",
        (
            FieldSpec("CLIPADOR_WHISPER_MODEL", "Modelo de transcrição",
                      help="Modelo do Whisper. Os maiores acertam mais e demoram mais."),
            FieldSpec("CLIPADOR_WHISPER_DEVICE", "Onde transcrever", type="select", options=(
                ("auto", "Automático (placa NVIDIA quando disponível)"),
                ("cuda", "Placa de vídeo NVIDIA"),
                ("cpu", "Processador"),
            )),
            FieldSpec("CLIPADOR_VIDEO_ENCODER", "Codificador de vídeo", type="select", options=(
                ("auto", "Automático (NVENC quando funciona)"),
                ("h264_nvenc", "NVENC (placa NVIDIA)"),
                ("libx264", "libx264 (processador)"),
            )),
            FieldSpec("CLIPADOR_RENDER_FPS", "Quadros por segundo dos cortes", type="select", options=(
                ("30", "30 quadros por segundo"),
                ("60", "60 quadros por segundo"),
            )),
        ),
    ),
    GroupSpec(
        "watermark", "Marca d'água anti-roubo",
        "Seu @ escrito por cima dos cortes e das histórias, para quem repostar sem crédito não conseguir "
        "esconder a origem. Vale para os próximos vídeos renderizados.",
        "",
        (
            FieldSpec("CLIPADOR_WATERMARK_TEXT", "Texto da marca d'água",
                      help="Ex.: @seucanal. Vazio desliga a marca d'água."),
            FieldSpec("CLIPADOR_WATERMARK_MODE", "Comportamento", type="select", options=(
                ("off", "Desligada"),
                ("static", "Fixa num canto ou no centro"),
                ("moving", "Flutuante (muda de lugar a cada 8 s, mais difícil de cortar fora)"),
            )),
            FieldSpec("CLIPADOR_WATERMARK_POSITION", "Posição da marca fixa", type="select", options=(
                ("center", "Centro, sobre o vídeo"),
                ("lower", "Centro, mais para baixo"),
                ("top_right", "Alto, à direita"),
                ("bottom_left", "Embaixo, à esquerda"),
            )),
        ),
    ),
    GroupSpec(
        "limits", "Limites",
        "Tetos de gasto com IA paga, de espaço em disco e de tamanho dos vídeos.",
        "",
        (
            FieldSpec("CLIPADOR_MONTHLY_BUDGET_USD", "Gasto mensal máximo com IA (US$)", type="number",
                      minimum=0, maximum=10000,
                      help="Ao atingir o valor, o Clipador volta para as regras locais. Use 0 para não limitar."),
            FieldSpec("CLIPADOR_STORAGE_LIMIT_GB", "Espaço máximo em disco (GB)", type="number",
                      minimum=1, maximum=100000, help="Soma dos vídeos, cortes e arquivos temporários."),
            FieldSpec("CLIPADOR_MAX_UPLOAD_GB", "Tamanho máximo de cada vídeo (GB)", type="number",
                      minimum=1, maximum=1000),
            FieldSpec("CLIPADOR_MAX_VIDEO_HOURS", "Duração máxima de cada vídeo (horas)", type="number",
                      minimum=1, maximum=48),
        ),
    ),
)

FIELDS: dict[str, FieldSpec] = {f.key: f for g in GROUPS for f in g.fields}


# ----------------------------------------------------------------------------- leitura
def _to_text(value: object) -> str:
    """Valor de configuracao como texto, do jeito que vai para o arquivo e para o formulario."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _target() -> Path | None:
    path = get_settings().env_file
    return Path(path) if path else None


def _writable(target: Path | None) -> bool:
    if target is None:
        return False
    try:
        if target.exists():
            return target.is_file() and os.access(target, os.W_OK)
        parent = target.parent
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        return parent.is_dir() and os.access(parent, os.W_OK)
    except OSError:
        return False


def _read_text(target: Path) -> str | None:
    """Conteudo atual do arquivo (None se ainda nao existe). Mantem as quebras de linha originais."""
    try:
        return target.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        raise StoreError(409, "O arquivo de configurações não está em UTF-8. Salve-o em UTF-8 e tente de "
                              "novo.") from exc
    except OSError as exc:
        raise StoreError(409, "Não foi possível ler o arquivo de configurações.") from exc


def _parse(text: str) -> dict[str, str]:
    """Chaves do arquivo (em maiusculas) lidas do mesmo jeito que o carregador de configuracoes le."""
    return {k.upper(): v or "" for k, v in dotenv_values(stream=io.StringIO(text)).items() if k}


def _file_values(target: Path | None) -> dict[str, str]:
    if target is None:
        return {}
    try:
        return _parse(_read_text(target) or "")
    except Exception:  # noqa: BLE001  (arquivo ilegivel: o formulario so nao marca o que esta salvo)
        return {}


def _field_out(spec: FieldSpec, settings: Settings, in_file: bool, in_env: bool) -> dict:
    current = _to_text(getattr(settings, spec.attr))
    default = Settings.model_fields[spec.attr].default
    out: dict = {
        "key": spec.key, "label": spec.label, "help": spec.help, "secret": spec.secret,
        "configured": bool(current), "value": None if spec.secret else current,
        "placeholder": "" if spec.secret else _to_text(default), "type": spec.type,
        "in_file": in_file,
        # Uma variavel real do ambiente vence o arquivo: o que for salvo aqui nao teria efeito.
        # `overridden` e o mesmo dado com o nome que o painel le.
        "overridden_by_env": in_env, "overridden": in_env,
        "notice": (f"A variável de ambiente {spec.key} está definida no sistema e tem prioridade sobre o valor "
                   "salvo aqui.") if in_env else "",
    }
    if spec.type == "select":
        out["options"] = [{"value": value, "label": label} for value, label in spec.options]
    if spec.type == "number":
        out["min"], out["max"] = spec.minimum, spec.maximum
    return out


def describe() -> dict:
    """Formulario completo: grupos, campos e estado atual. Segredos saem sempre com value = None."""
    settings = get_settings()
    target = _target()
    saved = _file_values(target)
    env_keys = {k.upper() for k in os.environ}
    return {
        "env_file": str(target) if target else "",
        "writable": _writable(target),
        "groups": [
            {"key": g.key, "label": g.label, "help": g.help, "doc_anchor": g.doc_anchor,
             "fields": [_field_out(f, settings, f.key in saved, f.key in env_keys) for f in g.fields]}
            for g in GROUPS
        ],
    }


# ----------------------------------------------------------------------------- validacao
def _clean(spec: FieldSpec, raw: object) -> str | None:
    """Valor pronto para gravar, ou None para remover a chave. As mensagens nunca repetem o valor recebido."""
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (str, int, float)):
        raise StoreError(400, f"{spec.label}: valor inválido.")
    text = raw if isinstance(raw, str) else _to_text(raw)
    if "\n" in text or "\r" in text:
        raise StoreError(400, f"{spec.label}: o valor não pode ter quebra de linha.")
    text = text.strip()
    if not text:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise StoreError(400, f"{spec.label}: o valor tem caracteres inválidos.")
    if len(text) > MAX_VALUE_LENGTH:
        raise StoreError(400, f"{spec.label}: o valor é longo demais.")
    if "${" in text:
        raise StoreError(400, f"{spec.label}: o valor não pode conter a sequência “${{”.")
    if spec.type == "select":
        if text not in {value for value, _ in spec.options}:
            raise StoreError(400, f"{spec.label}: escolha uma das opções disponíveis.")
    elif spec.type == "number":
        text = _clean_number(spec, text)
    elif spec.url and not re.fullmatch(r"https?://[^\s/]+.*", text):
        raise StoreError(400, f"{spec.label}: informe um endereço começando com http:// ou https://.")
    return text


def _clean_number(spec: FieldSpec, text: str) -> str:
    low, high = _to_text(spec.minimum), _to_text(spec.maximum)
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        number = math.nan
    if not math.isfinite(number) or not (spec.minimum <= number <= spec.maximum):
        raise StoreError(400, f"{spec.label}: informe um número entre {low} e {high}.")
    return _to_text(number)


# ----------------------------------------------------------------------------- gravacao
def _encode(value: str) -> str:
    """Valor no formato .env: sem aspas quando e seguro; senao entre aspas simples, com escape."""
    if _SAFE_UNQUOTED.fullmatch(value):
        return value
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _render(old_text: str, changes: Mapping[str, str | None]) -> str:
    """Aplica as mudancas ao texto do arquivo, mantendo comentarios, ordem e linhas desconhecidas."""
    newline = "\r\n" if "\r\n" in old_text else "\n"
    pending = {key: value for key, value in changes.items() if value is not None}
    out: list[str] = []
    for binding in parse_stream(io.StringIO(old_text)):
        original = binding.original.string
        key = (binding.key or "").upper()
        if binding.error or key not in changes:
            out.append(original)
            continue
        # Linhas em branco antes da chave continuam no arquivo; a linha da chave e trocada ou removida.
        body = original.lstrip()
        lead = original[:len(original) - len(body)]
        out.append(lead[:max(lead.rfind("\n"), lead.rfind("\r")) + 1])
        if key in pending:  # a primeira ocorrencia recebe o valor novo; repeticoes somem
            ending = newline if body.endswith(("\n", "\r")) else ""
            out.append(f"{key}={_encode(pending.pop(key))}{ending}")
    text = "".join(out)
    if pending:
        if not text.strip():
            text = f"# Chaves e ajustes salvos pelo formulário de configurações do Clipador.{newline}"
        elif not text.endswith(("\n", "\r")):
            text += newline
        text += "".join(f"{key}={_encode(value)}{newline}" for key, value in pending.items())
    return text


def _check_roundtrip(text: str, changes: Mapping[str, str | None]) -> None:
    """Garante que o arquivo novo sera lido de volta exatamente com os valores pedidos."""
    parsed = _parse(text)
    for key, value in changes.items():
        if (value is None and key in parsed) or (value is not None and parsed.get(key) != value):
            raise StoreError(400, f"{FIELDS[key].label}: o valor tem caracteres que não podem ser gravados.")


def _atomic_write(target: Path, text: str) -> None:
    """Grava em um arquivo temporario na mesma pasta e troca de uma vez (nunca deixa o arquivo pela metade)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp, target)
                break
            except PermissionError:  # no Windows, antivirus ou editor podem segurar o arquivo por um instante
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def reload_settings() -> None:
    """Descarta as configuracoes em cache e tudo o que foi calculado a partir delas."""
    from .ai import llm
    from .media import ffmpeg

    get_settings.cache_clear()
    llm._ollama_models.cache_clear()
    ffmpeg.pick_video_encoder.cache_clear()


def apply(values: Mapping[str, object]) -> dict:
    """Valida tudo antes de tocar no arquivo; grava; recarrega. Devolve o mesmo formato de describe()."""
    changes: dict[str, str | None] = {}
    for key, raw in values.items():
        spec = FIELDS.get(key)
        if spec is None:
            raise StoreError(400, f"Configuração não permitida: {str(key)[:80]}.")
        changes[key] = _clean(spec, raw)
    if not changes:
        return describe()
    target = _target()
    if target is None:
        raise StoreError(409, "Não há arquivo de configurações definido para gravar (CLIPADOR_ENV_FILE).")
    with _lock:
        old_text = _read_text(target)
        new_text = _render(old_text or "", changes)
        _check_roundtrip(new_text, changes)
        if new_text != (old_text or ""):
            try:
                _atomic_write(target, new_text)
            except OSError as exc:
                log.error("não foi possível gravar %s: %s", target, exc.strerror or type(exc).__name__)
                raise StoreError(409, "Não foi possível gravar o arquivo de configurações. Confira se a pasta "
                                      "permite escrita e se o arquivo não está aberto em outro programa.") from exc
        reload_settings()
        try:
            get_settings()
        except Exception as exc:  # noqa: BLE001  (o arquivo novo nao carrega: volta ao anterior)
            log.error("configurações recusadas ao recarregar (%s); arquivo anterior restaurado", type(exc).__name__)
            try:
                if old_text is None:
                    target.unlink(missing_ok=True)
                else:
                    _atomic_write(target, old_text)
            except OSError:
                log.error("não foi possível restaurar %s", target)
            reload_settings()
            raise StoreError(400, "As configurações não puderam ser aplicadas e nada foi alterado.") from exc
    log.info("configurações atualizadas pelo painel: %s", ", ".join(sorted(changes)))
    return describe()
