import json
import os
import re
import subprocess
import time
from typing import Any, Dict, Generator, List, Optional

import requests

from app.core.config import BASE_DIR, OLLAMA_EXE, OLLAMA_MODELS_DIR, OLLAMA_URL
from app.core.logger import get_logger
from app.core.security import check_disk_space

logger = get_logger("ollama_client")

MODEL_CATALOG_GB: Dict[str, Dict[str, Any]] = {
    "qwen2.5:1.5b": {"size_gb": 1.0, "type": "text", "desc": "Ultra leve (PCs 8GB RAM / CPU)"},
    "qwen2.5:3b": {"size_gb": 1.9, "type": "text", "desc": "Leve e rápido (PCs 8-12GB RAM)"},
    "qwen2.5:7b": {"size_gb": 4.7, "type": "text", "desc": "Equilibrado (16GB RAM ou GPU 6GB+ VRAM)"},
    "qwen2.5:14b": {"size_gb": 9.0, "type": "text", "desc": "Alta qualidade (GPU 10GB+ VRAM / 24GB+ RAM)"},
    "llama3.1:8b": {"size_gb": 4.9, "type": "text", "desc": "Alternativa narrativa 8B"},
    "gemma2:9b": {"size_gb": 5.4, "type": "text", "desc": "Boa fluência em português"},
    "moondream": {"size_gb": 1.7, "type": "vision", "desc": "Visão leve para checagem de frames"},
    "llama3.2-vision": {"size_gb": 7.9, "type": "vision", "desc": "Visão avançada (GPU 8GB+ VRAM)"},
}


def is_ollama_running(timeout: float = 2.5) -> bool:
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def ensure_ollama_running() -> tuple[bool, str]:
    if is_ollama_running():
        return True, "Ollama ativo e respondendo."

    exe_path = OLLAMA_EXE
    if not exe_path or not (os.path.exists(exe_path) or exe_path == "ollama"):
        msg = f"Executável do Ollama não encontrado em {exe_path}. Execute o instalar.bat."
        logger.error(msg)
        return False, msg

    env = os.environ.copy()
    env["OLLAMA_MODELS"] = str(OLLAMA_MODELS_DIR)
    env["OLLAMA_HOST"] = "127.0.0.1:11434"

    try:
        kwargs: Dict[str, Any] = {
            "env": env,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        subprocess.Popen([exe_path, "serve"], **kwargs)
    except Exception as exc:
        msg = f"Falha ao iniciar processo Ollama: {exc}"
        logger.error(msg)
        return False, msg

    for _ in range(15):
        time.sleep(1.0)
        if is_ollama_running():
            logger.info("Ollama iniciado com sucesso.")
            return True, "Ollama iniciado com sucesso."

    msg = "Ollama foi iniciado, mas não respondeu na porta 11434 dentro de 15s."
    logger.error(msg)
    return False, msg


def list_installed_models() -> List[str]:
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", []) if "name" in m]
    except Exception as exc:
        logger.warning("Não foi possível listar modelos Ollama: %s", exc)
        return []


def estimate_model_size_gb(model_name: str) -> float:
    for key, info in MODEL_CATALOG_GB.items():
        if model_name.startswith(key):
            return float(info["size_gb"])
    return 4.5


def pull_model_stream(model_name: str, confirmed: bool = False) -> Generator[str, None, None]:
    model_name = model_name.strip()
    if not model_name:
        yield "❌ Nome de modelo inválido."
        return

    size_gb = estimate_model_size_gb(model_name)
    if size_gb >= 4.0 and not confirmed:
        yield (
            f"⚠️ Confirmação necessária: o modelo `{model_name}` consome aproximadamente "
            f"**{size_gb:.1f} GB** em disco. Marque a caixa de confirmação para baixar."
        )
        return

    ok_disk, free_gb = check_disk_space(BASE_DIR, min_free_gb=size_gb + 2.0)
    if not ok_disk:
        yield (
            f"❌ Espaço em disco insuficiente! Livre: {free_gb:.1f} GB | "
            f"Necessário (com margem): {size_gb + 2.0:.1f} GB."
        )
        return

    ok_run, run_msg = ensure_ollama_running()
    if not ok_run:
        yield f"❌ {run_msg}"
        return

    yield f"⬇️ Baixando modelo `{model_name}` (~{size_gb:.1f} GB)..."
    try:
        with requests.post(
            f"{OLLAMA_URL}/api/pull",
            json={"name": model_name, "stream": True},
            stream=True,
            timeout=600,
        ) as resp:
            resp.raise_for_status()
            last_status = ""
            for line in resp.iter_lines(decode_unicode=True):
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "error" in data:
                    raise RuntimeError(data["error"])
                status = data.get("status", "")
                total = data.get("total", 0)
                completed = data.get("completed", 0)
                if total and completed:
                    pct = (completed / total) * 100.0
                    msg = f"⬇️ `{model_name}`: {status} ({pct:.1f}%)"
                else:
                    msg = f"⬇️ `{model_name}`: {status}"
                if msg != last_status:
                    last_status = msg
                    yield msg
        yield f"✅ Modelo `{model_name}` instalado e pronto!"
    except Exception as exc:
        logger.error("Erro ao baixar modelo %s: %s", model_name, exc)
        yield f"❌ Erro ao baixar `{model_name}`: {exc}"


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    raw_text = raw_text.strip()
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if match:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise ValueError(f"Resposta da IA não contém JSON válido: {raw_text[:200]}")


def generate_text(
    model: str,
    prompt: str,
    temperature: float = 0.7,
    num_ctx: int = 8192,
    timeout: int = 300,
) -> str:
    ok_run, run_msg = ensure_ollama_running()
    if not ok_run:
        raise RuntimeError(run_msg)

    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": temperature, "num_ctx": num_ctx},
    }
    resp = requests.post(f"{OLLAMA_URL}/api/generate", json=payload, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"Erro Ollama ({resp.status_code}): {resp.text[:300]}")
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"Ollama retornou erro: {data['error']}")
    return data.get("response", "").strip()


def generate_json(
    model: str,
    prompt: str,
    temperature: float = 0.35,
    num_ctx: int = 8192,
    timeout: int = 300,
    retries: int = 2,
) -> Dict[str, Any]:
    ok_run, run_msg = ensure_ollama_running()
    if not ok_run:
        raise RuntimeError(run_msg)

    last_err: Optional[Exception] = None
    for attempt in range(1, retries + 1):
        try:
            payload = {
                "model": model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": temperature, "num_ctx": num_ctx},
            }
            resp = requests.post(f"{OLLAMA_URL}/api/generate", json=payload, timeout=timeout)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:250]}")
            data = resp.json()
            if "error" in data:
                raise RuntimeError(data["error"])
            return _extract_json_object(data.get("response", ""))
        except Exception as exc:
            last_err = exc
            logger.warning("Tentativa %d/%d de JSON com %s falhou: %s", attempt, retries, model, exc)
            time.sleep(1.0)
    raise RuntimeError(f"Falha ao obter JSON válido do modelo {model}: {last_err}")


def analyze_images_json(
    vision_model: str,
    prompt: str,
    images_b64: List[str],
    timeout: int = 180,
) -> Dict[str, Any]:
    ok_run, run_msg = ensure_ollama_running()
    if not ok_run:
        raise RuntimeError(run_msg)

    payload = {
        "model": vision_model,
        "prompt": prompt,
        "images": images_b64,
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1},
    }
    resp = requests.post(f"{OLLAMA_URL}/api/generate", json=payload, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"Erro visão Ollama ({resp.status_code}): {resp.text[:250]}")
    data = resp.json()
    return _extract_json_object(data.get("response", ""))
