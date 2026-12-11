"""IA local: hardware da maquina, modelos recomendados e download de modelos do Ollama (do Clipador Pro Mark 3).

A deteccao olha RAM, disco, processador e placa de video (nvidia-smi; sem NVIDIA, os adaptadores do Windows) e
recomenda o maior modelo de texto que cabe com folga. O download roda na fila ("ollama.pull") com progresso.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass, field

import httpx

from .config import get_settings
from .jobs.queue import JobContext, PermanentError, handler

log = logging.getLogger("clipador.local_ai")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# tamanho aproximado do download e para que serve (a lista do Mark 3, com a familia atual do Qwen)
CATALOG: dict[str, dict] = {
    "qwen2.5:1.5b": {"size_gb": 1.0, "kind": "text", "desc": "Ultraleve: PCs com 8 GB de RAM, sem placa de vídeo"},
    "qwen2.5:3b": {"size_gb": 1.9, "kind": "text", "desc": "Leve e rápido: 8 a 12 GB de RAM"},
    "qwen2.5:7b": {"size_gb": 4.7, "kind": "text", "desc": "Equilibrado: 16 GB de RAM ou placa com 6 GB+"},
    "qwen2.5:14b": {"size_gb": 9.0, "kind": "text", "desc": "Alta qualidade: placa com 10 GB+ ou 24 GB+ de RAM"},
    "llama3.1:8b": {"size_gb": 4.9, "kind": "text", "desc": "Alternativa de 8B, boa narrativa"},
    "gemma2:9b": {"size_gb": 5.4, "kind": "text", "desc": "Boa fluência em português"},
    "moondream": {"size_gb": 1.7, "kind": "vision", "desc": "Visão leve (entende quadros do vídeo)"},
    "llama3.2-vision": {"size_gb": 7.9, "kind": "vision", "desc": "Visão avançada: placa com 8 GB+"},
}
CONFIRM_ABOVE_GB = 4.0


@dataclass
class Hardware:
    os: str
    cpu: str
    threads: int
    ram_total_gb: float
    ram_free_gb: float
    disk_free_gb: float
    gpu_vendor: str  # nvidia | amd | intel | none
    gpus: list[str] = field(default_factory=list)
    vram_gb: float = 0.0
    recommended_text: str = "qwen2.5:3b"
    recommended_vision: str = "moondream"
    notes: list[str] = field(default_factory=list)


def _run(cmd: list[str], timeout: float = 8.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,
                           encoding="utf-8", errors="replace")
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _ram() -> tuple[float, float]:
    if os.name == "nt":
        import ctypes

        class MemStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        st = MemStatus()
        st.dwLength = ctypes.sizeof(MemStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return round(st.ullTotalPhys / 2**30, 1), round(st.ullAvailPhys / 2**30, 1)
    try:
        info = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                k, _, v = line.partition(":")
                info[k] = int(v.split()[0])
        return round(info["MemTotal"] / 2**20, 1), round(info.get("MemAvailable", 0) / 2**20, 1)
    except (OSError, KeyError, ValueError):
        return 8.0, 4.0


def _gpus() -> tuple[str, list[str], float]:
    names: list[str] = []
    vram = 0.0
    smi = shutil.which("nvidia-smi")
    if smi:
        for line in _run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]).splitlines():
            parts = [p.strip() for p in line.split(",")]
            if parts and parts[0]:
                names.append(parts[0])
                try:
                    vram = max(vram, round(float(parts[1]) / 1024, 1))
                except (IndexError, ValueError):
                    pass
        if names:
            return "nvidia", names, vram
    vendor = "none"
    if os.name == "nt":
        out = _run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_VideoController | ForEach-Object { \"$($_.Name)|$($_.AdapterRAM)\" }"])
        for line in out.splitlines():
            name, _, ram = line.partition("|")
            name = name.strip()
            if not name or "Basic Display" in name or "Remote" in name:
                continue
            names.append(name)
            low = name.lower()
            if "amd" in low or "radeon" in low:
                vendor = "amd"
            elif "nvidia" in low:
                vendor = "nvidia"
            elif vendor == "none" and ("intel" in low or "arc" in low or "uhd" in low or "iris" in low):
                vendor = "intel"
            try:
                vram = max(vram, round(float(ram.strip() or 0) / 2**30, 1))
            except ValueError:
                pass
    return vendor, names, vram


def recommend(ram_total: float, ram_free: float, disk_free: float, threads: int, nvidia: bool,
              vram: float) -> tuple[str, str]:
    """Modelo de texto e de visao que cabem com folga nesta maquina (regras do Mark 3)."""
    if disk_free < 8.0:
        return "qwen2.5:1.5b", "moondream"
    if nvidia and vram >= 10.0 and ram_total >= 16.0:
        return "qwen2.5:14b", "llama3.2-vision"
    if (nvidia and vram >= 5.5) or (ram_total >= 16.0 and ram_free >= 8.0 and threads >= 8):
        return "qwen2.5:7b", ("llama3.2-vision" if nvidia and vram >= 7.5 else "moondream")
    if ram_total >= 10.0 and ram_free >= 5.0:
        return "qwen2.5:3b", "moondream"
    return "qwen2.5:1.5b", "moondream"


def detect() -> Hardware:
    s = get_settings()
    total, free = _ram()
    try:
        disk = round(shutil.disk_usage(str(s.data_dir if s.data_dir.exists() else s.data_dir.parent)).free / 2**30, 1)
    except OSError:
        disk = 0.0
    vendor, names, vram = _gpus()
    threads = os.cpu_count() or 4
    text, vision = recommend(total, free, disk, threads, vendor == "nvidia", vram)
    notes = []
    if vendor in ("amd", "intel"):
        notes.append("Placa AMD/Intel: o Ollama roda, mas a transcrição usa o processador (CUDA é só NVIDIA).")
    if disk < 8.0:
        notes.append("Pouco espaço livre no disco: só modelos pequenos são recomendados.")
    cpu = platform.processor() or platform.machine() or "Processador"
    if os.name == "nt":
        name = _run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"]).strip()
        cpu = name.splitlines()[0].strip() if name else cpu
    return Hardware(os=f"{platform.system()} {platform.release()}", cpu=cpu, threads=threads, ram_total_gb=total,
                    ram_free_gb=free, disk_free_gb=disk, gpu_vendor=vendor, gpus=names, vram_gb=vram,
                    recommended_text=text, recommended_vision=vision, notes=notes)


def ollama_url() -> str:
    return get_settings().ollama_url.rstrip("/")


def ollama_models() -> tuple[bool, list[dict]]:
    """(Ollama respondeu?, modelos instalados [{name, size_gb}])."""
    try:
        r = httpx.get(f"{ollama_url()}/api/tags", timeout=3.0)
        r.raise_for_status()
        models = [{"name": m.get("name", ""), "size_gb": round(float(m.get("size") or 0) / 2**30, 1)}
                  for m in r.json().get("models", []) if m.get("name")]
        return True, sorted(models, key=lambda m: m["name"])
    except (httpx.HTTPError, ValueError):
        return False, []


def size_gb(name: str) -> float:
    for key, info in CATALOG.items():
        if name == key or name.startswith(key + "-") or name.startswith(key + ":"):
            return float(info["size_gb"])
    return 4.5


def status() -> dict:
    hw = detect()
    running, installed = ollama_models()
    return {
        "hardware": asdict(hw),
        "ollama": {"running": running, "url": ollama_url(), "installed": installed},
        "catalog": [{"name": k, **v, "recommended": k in (hw.recommended_text, hw.recommended_vision),
                     "installed": any(m["name"] == k or m["name"].startswith(k + "-") or
                                      (":" not in k and m["name"].startswith(k + ":")) for m in installed)}
                    for k, v in CATALOG.items()],
        "confirm_above_gb": CONFIRM_ABOVE_GB,
    }


@handler("ollama.pull", lane="light", max_attempts=1)
def pull(ctx: JobContext) -> None:
    """Baixa um modelo pelo proprio Ollama (POST /api/pull), mostrando o progresso na fila."""
    name = str(ctx.payload.get("model") or "").strip()
    if not name:
        raise PermanentError("Nome de modelo vazio.")
    running, _ = ollama_models()
    if not running:
        raise PermanentError("O Ollama não está aberto. Instale em ollama.com, abra o Ollama e tente de novo.",
                             needs_action=True)
    need = size_gb(name) + 2.0
    try:
        free = shutil.disk_usage(os.path.expanduser("~")).free / 2**30
    except OSError:
        free = need
    if free < need:
        raise PermanentError(f"Espaço insuficiente: {free:.1f} GB livres, precisa de ~{need:.1f} GB.")
    ctx.progress(0.0, f"Baixando {name}", force=True)
    try:
        with httpx.stream("POST", f"{ollama_url()}/api/pull", json={"model": name, "stream": True},
                          timeout=httpx.Timeout(30.0, read=900.0)) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line.strip():
                    continue
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if data.get("error"):
                    raise PermanentError(f"O Ollama recusou o download: {data['error']}")
                total, done = data.get("total") or 0, data.get("completed") or 0
                stage = str(data.get("status") or "baixando")
                if total:
                    ctx.progress(done / total, f"{name}: {stage}")
                else:
                    ctx.progress(0.0 if stage != "success" else 1.0, f"{name}: {stage}")
    except httpx.HTTPError as exc:
        raise PermanentError(f"Falha ao falar com o Ollama durante o download: {exc}") from exc
    from .ai import llm

    llm._ollama_models.cache_clear()  # o modelo novo aparece logo na escolha automatica
    ctx.progress(1.0, f"{name} instalado", force=True)
