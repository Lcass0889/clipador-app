"""Configuracao central. Segredos vem somente do ambiente/.env e nunca sao enviados ao navegador."""

from __future__ import annotations

import os
import secrets
import shutil
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]
# Chaves dos apps (Google, Meta, TikTok) embutidas no programa. Vai junto no instalador; quem usa nao mexe.
BUILTIN_APPS_FILE = Path(__file__).resolve().parent / "apps_integrados.env"
_TRUE = {"1", "true", "yes", "on", "sim"}


def root_env_ignored() -> bool:
    """CLIPADOR_IGNORE_ROOT_ENV=1 pula o .env da raiz (os testes usam para nao herdar o .env de quem desenvolve)."""
    return os.environ.get("CLIPADOR_IGNORE_ROOT_ENV", "").strip().lower() in _TRUE


def env_files() -> tuple[str, ...]:
    """Arquivos de configuracao na ordem de leitura: o ultimo vence, e variaveis reais do ambiente vencem todos.

    1. ROOT_DIR/.env (modo web; ignorado com CLIPADOR_IGNORE_ROOT_ENV=1)
    2. CLIPADOR_ENV_FILE, quando definido (no app desktop: <pasta de dados>/config.env)
    """
    files: list[str] = []
    if not root_env_ignored():
        # 0. Apps das plataformas que ja vem dentro do programa (o primeiro, o de menor prioridade): com ele
        #    preenchido, conectar uma conta e so entrar nela, sem criar app nem colar chave.
        if BUILTIN_APPS_FILE.is_file():
            files.append(str(BUILTIN_APPS_FILE))
        files.append(str(ROOT_DIR / ".env"))
    extra = os.environ.get("CLIPADOR_ENV_FILE", "").strip()
    if extra and extra not in files:
        files.append(extra)
    return tuple(files)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CLIPADOR_",
        env_file=None,  # os arquivos sao montados em get_settings(), a cada carga (veja env_files)
        env_file_encoding="utf-8-sig",  # aceita arquivo salvo com BOM pelo Bloco de Notas
        extra="ignore",
    )

    # Servidor
    host: str = "127.0.0.1"
    port: int = 8000
    base_url: str = "http://localhost:8000"
    data_dir: Path = ROOT_DIR / "data"
    embed_worker: bool = True
    worker_concurrency: int = 2
    session_days: int = 30
    cookie_secure: bool = False

    # Limites
    max_upload_gb: float = 20.0
    storage_limit_gb: float = 80.0
    max_video_hours: float = 8.0
    monthly_budget_usd: float = 20.0
    youtube_daily_quota: int = 10000
    youtube_quota_reserve: int = 2000
    youtube_search_daily_calls: int = 60
    youtube_upload_daily_calls: int = 90
    reference_max_age_days: int = 30
    temp_max_age_hours: int = 24

    # Midia
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    video_encoder: str = "auto"  # auto | h264_nvenc | libx264
    render_fps: int = 30

    # Transcricao
    whisper_model: str = "large-v3-turbo"
    whisper_device: str = "auto"  # auto | cuda | cpu
    whisper_compute_type: str = "auto"

    # IA
    llm_provider: str = "auto"  # auto | anthropic | ollama | none
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = ""
    ollama_vision_model: str = ""

    # Pesquisa de referencias (YouTube Data API v3, somente dados publicos)
    youtube_api_key: str = ""

    # Clipes dos espectadores na Twitch (Helix, token de app; somente dados publicos dos clipes)
    twitch_client_id: str = ""
    twitch_client_secret: str = ""

    # OAuth das plataformas
    google_client_id: str = ""
    google_client_secret: str = ""
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    meta_graph_version: str = "v27.0"
    tiktok_client_key: str = ""
    tiktok_client_secret: str = ""

    # Pasta onde cada corte pronto e salvo sozinho (video, capa e texto para postar). O Clipador.exe passa
    # Videos\Clipador; vazio = <pasta do usuario>\Videos\Clipador. auto_export=0 desliga.
    export_dir: str = ""
    auto_export: bool = True

    # Marca d'agua anti-roubo (do Clipador Pro Mark 3) em cortes e historias: off | static | moving
    watermark_text: str = ""
    watermark_mode: str = "off"
    watermark_position: str = "center"  # center | lower | top_right | bottom_left

    secret_key: str = Field(default="", description="Chave mestra; se vazia, e gerada em data/secret.key")

    # Aplicativo desktop (docs/desktop-contrato.md)
    desktop: bool = False  # CLIPADOR_DESKTOP=1: o backend foi iniciado pelo Clipador.exe
    # Segredo gerado pelo Clipador.exe a cada abertura; com ele, painel e API so respondem a janela do programa.
    desktop_token: str = ""
    debug: bool = False  # CLIPADOR_DEBUG=1: liga a documentacao interativa da API (/docs)
    env_file: str = ""  # arquivo onde o formulario de configuracoes grava (preenchido por get_settings)
    gpu_dir: Path | None = None  # CLIPADOR_GPU_DIR: pacote opcional com as DLLs do CUDA (pastas nvidia/*/bin)

    @field_validator("desktop", "debug", mode="before")
    @classmethod
    def _empty_flag_is_off(cls, value: object) -> object:
        return False if isinstance(value, str) and not value.strip() else value

    @field_validator("gpu_dir", mode="before")
    @classmethod
    def _empty_path_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    # ------------------------------------------------------------------ paths
    @property
    def db_path(self) -> Path:
        return self.data_dir / "clipador.db"

    @property
    def videos_dir(self) -> Path:
        return self.data_dir / "videos"

    @property
    def clips_dir(self) -> Path:
        return self.data_dir / "clips"

    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def assets_dir(self) -> Path:
        return self.data_dir / "assets"

    @property
    def fonts_dir(self) -> Path:
        return ROOT_DIR / "backend" / "assets" / "fonts"

    @property
    def sfx_dir(self) -> Path:
        return self.data_dir / "assets" / "sfx"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def stories_dir(self) -> Path:
        """Historias da Fabrica de Historias: uma pasta por historia (roteiro, narracao, videos)."""
        return self.data_dir / "stories"

    @property
    def story_backgrounds_dir(self) -> Path:
        """Videos de fundo das historias (gameplay, ASMR...): enviados pelo painel."""
        return self.data_dir / "assets" / "story_backgrounds"

    @property
    def tts_models_dir(self) -> Path:
        """Modelos das vozes locais (Kokoro e Piper), baixados no primeiro uso de cada voz."""
        return self.data_dir / "models" / "tts"

    def ensure_dirs(self) -> None:
        for d in (
            self.data_dir,
            self.videos_dir,
            self.clips_dir,
            self.temp_dir,
            self.assets_dir,
            self.sfx_dir,
            self.logs_dir,
            self.assets_dir / "brand",
            self.assets_dir / "music",
            self.stories_dir,
            self.story_backgrounds_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def master_secret(self) -> str:
        """Chave mestra usada para cifrar tokens OAuth e assinar o estado do OAuth."""
        if self.secret_key:
            return self.secret_key
        self.data_dir.mkdir(parents=True, exist_ok=True)
        key_file = self.data_dir / "secret.key"
        if not key_file.exists():
            key_file.write_text(secrets.token_urlsafe(48), encoding="utf-8")
        return key_file.read_text(encoding="utf-8").strip()

    def ffmpeg(self) -> str:
        return self.ffmpeg_path or shutil.which("ffmpeg") or "ffmpeg"

    def ffprobe(self) -> str:
        return self.ffprobe_path or shutil.which("ffprobe") or "ffprobe"

    def redirect_uri(self, platform: str) -> str:
        return f"{self.base_url.rstrip('/')}/api/oauth/{platform}/callback"


@lru_cache
def get_settings() -> Settings:
    files = env_files()
    # O arquivo de maior prioridade e tambem o destino do formulario de configuracoes.
    s = Settings(_env_file=files or None, env_file=files[-1] if files else "")
    s.ensure_dirs()
    return s
