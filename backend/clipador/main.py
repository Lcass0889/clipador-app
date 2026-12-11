"""Servidor HTTP do Clipador (API + painel)."""

from __future__ import annotations

import logging
import math
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import __version__
from .config import ROOT_DIR, get_settings
from .db import init_db, session_scope
from .profiles import ensure_base_profiles

log = logging.getLogger("clipador")
FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"

# Politica de conteudo das paginas HTML (docs/desktop-contrato.md, secao 4.5). O painel so carrega codigo da
# propria origem; imagens externas ficam restritas as miniaturas do YouTube.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://i.ytimg.com https://*.ggpht.com; media-src 'self' blob:; "
    "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
DOCS_PATHS = ("/docs", "/redoc")


def docs_config(debug: bool) -> dict:
    """A documentacao interativa da API (/docs, /redoc, /openapi.json) so existe com CLIPADOR_DEBUG=1."""
    if debug:
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    if not any(isinstance(h, logging.FileHandler) for h in root.handlers):
        from logging.handlers import RotatingFileHandler

        fh = RotatingFileHandler(settings.logs_dir / "clipador.log", maxBytes=2_000_000, backupCount=3,
                                 encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        root.addHandler(fh)
    for noisy in ("httpx", "httpx2", "httpcore", "huggingface_hub"):
        logging.getLogger(noisy).setLevel(logging.WARNING)  # nao registra URLs com parametros nos logs
    init_db()
    from . import worker

    worker.register_handlers()
    from .live import recover_interrupted

    # a gravação continua no programa durante um reinício do backend: fica "orphan" até o próximo sinal dele
    recover_interrupted()
    with session_scope() as db:
        ensure_base_profiles(db)
    from .media.sfx import ensure_sfx

    ensure_sfx(settings.sfx_dir)

    def _warm_up() -> None:
        """Paga ja na partida o custo da primeira leitura de /api/settings (teste do NVENC, bibliotecas da
        GPU, lista de modelos de IA), que num programa recem-aberto pode passar de 10 s."""
        try:
            from . import gpu
            from .ai import llm
            from .media.ffmpeg import pick_video_encoder

            pick_video_encoder()
            gpu.status()
            llm.resolve(False)
            llm.resolve(True)
        except Exception:  # noqa: BLE001  (aquecimento e so otimizacao)
            log.exception("falha no aquecimento inicial")

    threading.Thread(target=_warm_up, daemon=True, name="clipador-warmup").start()
    if settings.embed_worker:
        # Um unico comando sobe tudo: o worker roda em threads deste processo.
        threading.Thread(target=worker.run, kwargs={"install_signals": False}, daemon=True,
                         name="clipador-worker").start()
    yield
    worker._stop.set()


DEBUG = get_settings().debug
app = FastAPI(title="Clipador", version=__version__, lifespan=lifespan, **docs_config(DEBUG))

# Caracteres que nenhum nome de arquivo do Windows pode ter (alem dos de controle) e o tamanho maximo de cada
# nome, contado em unidades UTF-16. Nenhuma rota do painel ou da API chega perto disso: os parametros de caminho
# sao numeros ou o nome da plataforma.
_UNSERVABLE_PATH_CHARS = frozenset('<>:"|?*\\')
_MAX_NAME_UNITS = 255


def _unservable_path(path: str) -> bool:
    if any(c in _UNSERVABLE_PATH_CHARS or ord(c) < 32 for c in path):
        return True
    return any(len(part.encode("utf-16-le", "surrogatepass")) > 2 * _MAX_NAME_UNITS for part in path.split("/"))


@app.middleware("http")
async def unservable_paths(request: Request, call_next):
    """Caminho que nunca pode ser um arquivo no Windows recebe 404 antes de chegar a busca de arquivos do painel.

    Sem isto o os.stat do painel falha com "nome invalido" (WinError 123, que tambem vale para um nome com mais
    de 255 unidades), o pedido vira erro 500 e cada um grava um traceback inteiro no log. O caminho conferido e
    o ja decodificado (scope["path"]), o mesmo que as rotas usam; ":" e "\\" tambem fecham os fluxos
    alternativos (index.html::$DATA) e o "..\\" que escaparia da comparacao de rotas. Registrado primeiro: fica
    por dentro dos demais, entao o bloqueio do programa para Windows e os cabecalhos de seguranca continuam
    valendo para estes pedidos."""
    if _unservable_path(request.scope["path"]):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return await call_next(request)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if response.headers.get("content-type", "").lower().startswith("text/html"):
        # As paginas do Swagger/ReDoc (so no modo de depuracao) carregam scripts de um CDN.
        if not (DEBUG and request.url.path.startswith(DOCS_PATHS)):
            response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    return response


@app.middleware("http")
async def same_origin_writes(request: Request, call_next):
    """Protecao contra CSRF: escritas so sao aceitas da propria origem do painel."""
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin:
            from urllib.parse import urlparse

            allowed = {urlparse(get_settings().base_url).netloc, request.headers.get("host", "")}
            dev = {"localhost:5173", "127.0.0.1:5173"}
            if urlparse(origin).netloc not in allowed | dev:
                return JSONResponse({"detail": "Origem não permitida."}, status_code=403)
    return await call_next(request)


DESKTOP_HEADER = "x-clipador-desktop"
DESKTOP_ONLY_MESSAGE = "O Clipador funciona dentro do programa para Windows. Abra o aplicativo Clipador."
DESKTOP_ONLY_PAGE = (
    "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'><title>Clipador</title>"
    "<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#17181b;color:#eceef1;"
    "font:16px 'Segoe UI',system-ui,sans-serif}main{max-width:420px;padding:32px;text-align:center}"
    "h1{font-size:20px;margin:0 0 8px}p{margin:0;color:#b6bbc4;line-height:1.5}</style></head><body><main>"
    "<h1>Abra o Clipador</h1><p>O painel só funciona dentro do programa para Windows. "
    "Feche esta aba e use o aplicativo Clipador.</p></main></body></html>"
)


def _is_public_desktop_path(path: str) -> bool:
    """Rotas que precisam responder fora da janela do programa: a checagem de vida (usada pelo proprio
    Clipador.exe antes de abrir a janela) e o retorno do OAuth, que chega pelo navegador padrao porque as
    plataformas nao permitem autorizar dentro de janelas embutidas.

    A comparacao e exata, como a das rotas: "//api/oauth/x/callback" nao e a rota do OAuth (cairia no painel)
    e por isso nao e publica."""
    if path == "/api/health":
        return True
    parts = path.split("/")
    return len(parts) == 5 and parts[:3] == ["", "api", "oauth"] and parts[3] != "" and parts[4] == "callback"


@app.middleware("http")
async def desktop_only(request: Request, call_next):
    """No programa para Windows, painel e API so respondem a janela do proprio programa.

    O Clipador.exe gera um segredo a cada abertura (CLIPADOR_DESKTOP_TOKEN) e o envia em todo pedido da sua
    janela. Um navegador comum, ou outro programa na maquina, nao tem esse segredo e recebe 403.
    Sem o segredo definido (modo de desenvolvimento) nada muda."""
    settings = get_settings()
    token = settings.desktop_token if settings.desktop else ""
    if token and not _is_public_desktop_path(request.scope["path"]):
        import hmac

        sent = request.headers.get(DESKTOP_HEADER, "")
        if not hmac.compare_digest(sent.encode(), token.encode()):
            if request.url.path.startswith("/api/"):
                return JSONResponse({"detail": DESKTOP_ONLY_MESSAGE}, status_code=403)
            from fastapi.responses import HTMLResponse

            return HTMLResponse(DESKTOP_ONLY_PAGE, status_code=403)
    return await call_next(request)


def _json_safe(value):
    """NaN e infinito nao existem em JSON: o valor recusado volta como texto na resposta de erro."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    # o tratamento padrao do FastAPI devolve o valor recusado; com NaN/Infinity no corpo (o json do Python aceita),
    # a propria resposta de erro falhava ao virar JSON e o pedido acabava em 500
    return JSONResponse({"detail": _json_safe(jsonable_encoder(exc.errors()))}, status_code=422)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("erro não tratado em %s", request.url.path)
    return JSONResponse({"detail": "Erro interno. Veja data/logs para detalhes."}, status_code=500)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "version": __version__}


from .api import auth, integrations, library, lives, publishing, research, stories, system  # noqa: E402

for module in (auth, library, lives, research, publishing, system, integrations, stories):
    app.include_router(module.router)

if FRONTEND_DIST.is_dir():
    app.frontend("/", directory=str(FRONTEND_DIST))
else:
    @app.get("/")
    def no_frontend() -> dict:
        return {"detail": "Painel ainda não compilado. Rode `npm install && npm run build` em frontend/."}


def run() -> None:
    import uvicorn

    s = get_settings()
    # proxy_headers=False: por padrao o uvicorn confia em X-Forwarded-For vindo de 127.0.0.1 e troca o endereco
    # do cliente pelo que o cabecalho disser, o que deixaria qualquer um escolher a propria "identidade" no
    # limite de tentativas de login (api/auth.py). O endereco usado e sempre o da conexao.
    uvicorn.run("clipador.main:app", host=s.host, port=s.port, log_level="info", proxy_headers=False)


if __name__ == "__main__":
    run()
