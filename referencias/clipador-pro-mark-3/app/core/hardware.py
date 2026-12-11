import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, asdict
from typing import Any, Dict, List

from app.core.config import BASE_DIR
from app.core.logger import get_logger

logger = get_logger("hardware")


@dataclass
class HardwareProfile:
    os_name: str
    cpu_name: str
    cpu_threads: int
    ram_total_gb: float
    ram_available_gb: float
    disk_free_gb: float
    gpu_vendor: str  # "nvidia", "amd", "intel", "none"
    gpu_names: List[str]
    vram_gb: float
    cuda_available: bool
    whisper_device: str
    whisper_compute_type: str
    whisper_recommended_model: str
    recommended_text_model: str
    recommended_vision_model: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def summary_markdown(self) -> str:
        gpu_desc = ", ".join(self.gpu_names) if self.gpu_names else "Nenhuma GPU dedicada detectada"
        cuda_txt = "Sim (CUDA ativo)" if self.cuda_available else f"Não (usando CPU / {self.gpu_vendor.upper()})"
        return (
            f"**Sistema:** {self.os_name} | **CPU:** {self.cpu_name} ({self.cpu_threads} threads)\n"
            f"**RAM:** {self.ram_available_gb:.1f} GB livres / {self.ram_total_gb:.1f} GB totais | "
            f"**Disco Livre:** {self.disk_free_gb:.1f} GB\n"
            f"**GPU:** {gpu_desc} (VRAM est.: {self.vram_gb:.1f} GB) | **CUDA:** {cuda_txt}\n"
            f"**Recomendação IA:** Texto `{self.recommended_text_model}` | Visão `{self.recommended_vision_model}` | "
            f"Whisper `{self.whisper_recommended_model}` ({self.whisper_device}/{self.whisper_compute_type})"
        )


def _get_ram_gb() -> tuple[float, float]:
    try:
        import psutil
        vm = psutil.virtual_memory()
        return round(vm.total / (1024 ** 3), 2), round(vm.available / (1024 ** 3), 2)
    except Exception:
        pass

    if os.name == "nt":
        try:
            ps_cmd = (
                "$cs = Get-CimInstance Win32_ComputerSystem; "
                "$os = Get-CimInstance Win32_OperatingSystem; "
                "Write-Output \"$($cs.TotalPhysicalMemory)|$($os.FreePhysicalMemory * 1024)\""
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=6
            )
            if res.returncode == 0 and "|" in res.stdout:
                tot_b, free_b = res.stdout.strip().split("|", 1)
                return round(float(tot_b) / (1024 ** 3), 2), round(float(free_b) / (1024 ** 3), 2)
        except Exception as exc:
            logger.debug("Falha ao ler RAM via CIM: %s", exc)
    else:
        try:
            meminfo = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        val_kb = int(parts[1].strip().split()[0])
                        meminfo[parts[0]] = val_kb
            tot = meminfo.get("MemTotal", 8 * 1024 * 1024) / (1024 ** 2)
            avail = meminfo.get("MemAvailable", meminfo.get("MemFree", 4 * 1024 * 1024)) / (1024 ** 2)
            return round(tot, 2), round(avail, 2)
        except Exception:
            pass
    return 8.0, 4.0


def _detect_gpus() -> tuple[str, List[str], float, bool]:
    gpu_names: List[str] = []
    vram_gb = 0.0
    cuda_ok = False
    vendor = "none"

    # 1. Verifica NVIDIA via nvidia-smi (nunca assume CUDA para AMD/Intel)
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            res = subprocess.run(
                [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5
            )
            if res.returncode == 0 and res.stdout.strip():
                for line in res.stdout.strip().splitlines():
                    parts = [p.strip() for p in line.split(",")]
                    if parts:
                        gpu_names.append(parts[0])
                        if len(parts) > 1:
                            try:
                                vram_gb = max(vram_gb, round(float(parts[1]) / 1024.0, 2))
                            except ValueError:
                                pass
                if gpu_names:
                    vendor = "nvidia"
                    cuda_ok = True
        except Exception as exc:
            logger.debug("nvidia-smi falhou: %s", exc)

    # 2. Se nao achou NVIDIA, consulta adaptadores de video do SO (AMD / Intel / outros)
    if not gpu_names and os.name == "nt":
        try:
            ps_cmd = (
                "Get-CimInstance Win32_VideoController | "
                "ForEach-Object { \"$($_.Name)|$($_.AdapterRAM)\" }"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=6
            )
            if res.returncode == 0:
                for line in res.stdout.strip().splitlines():
                    if "|" not in line:
                        continue
                    name, ram_str = line.split("|", 1)
                    name = name.strip()
                    if not name or "Basic Display" in name or "Remote" in name:
                        continue
                    gpu_names.append(name)
                    low = name.lower()
                    if "amd" in low or "radeon" in low:
                        vendor = "amd"
                    elif "intel" in low or "arc" in low or "uhd" in low or "iris" in low:
                        if vendor == "none":
                            vendor = "intel"
                    elif "nvidia" in low:
                        vendor = "nvidia"
                    try:
                        v_bytes = float(ram_str.strip() or 0)
                        if v_bytes > 0:
                            vram_gb = max(vram_gb, round(v_bytes / (1024 ** 3), 2))
                    except ValueError:
                        pass
        except Exception as exc:
            logger.debug("Falha ao consultar Win32_VideoController: %s", exc)

    # Garante que CUDA so seja marcado se ctranslate2/torch ou nvidia-smi confirmar NVIDIA
    if vendor != "nvidia":
        cuda_ok = False
    else:
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() <= 0:
                cuda_ok = False
        except Exception:
            # Se ctranslate2 nao estiver instalado no ambiente de teste, mantem resultado do nvidia-smi
            pass

    return vendor, gpu_names, vram_gb, cuda_ok


def detect_hardware() -> HardwareProfile:
    os_name = f"{platform.system()} {platform.release()}"
    cpu_name = platform.processor() or platform.machine() or "CPU"
    cpu_threads = os.cpu_count() or 4
    ram_total_gb, ram_available_gb = _get_ram_gb()
    disk_free_gb = round(shutil.disk_usage(str(BASE_DIR)).free / (1024 ** 3), 2)
    gpu_vendor, gpu_names, vram_gb, cuda_available = _detect_gpus()

    # Selecao inteligente de Whisper
    if cuda_available and vram_gb >= 5.5:
        whisper_device = "cuda"
        whisper_compute = "float16"
        whisper_model = "medium"
    elif cuda_available and vram_gb >= 3.0:
        whisper_device = "cuda"
        whisper_compute = "int8_float16"
        whisper_model = "small"
    elif ram_available_gb >= 10.0 and cpu_threads >= 8:
        whisper_device = "cpu"
        whisper_compute = "int8"
        whisper_model = "small"
    else:
        whisper_device = "cpu"
        whisper_compute = "int8"
        whisper_model = "base"

    # Selecao inteligente de modelos Ollama (considerando VRAM, RAM disponivel, GPU e disco)
    if disk_free_gb < 8.0:
        text_model = "qwen2.5:1.5b"
        vis_model = "moondream"
    elif cuda_available and vram_gb >= 10.0 and ram_total_gb >= 16.0:
        text_model = "qwen2.5:14b"
        vis_model = "llama3.2-vision"
    elif (cuda_available and vram_gb >= 5.5) or (ram_total_gb >= 16.0 and ram_available_gb >= 8.0 and cpu_threads >= 8):
        text_model = "qwen2.5:7b"
        vis_model = "moondream" if (not cuda_available or vram_gb < 7.5) else "llama3.2-vision"
    elif ram_total_gb >= 10.0 and ram_available_gb >= 5.0:
        text_model = "qwen2.5:3b"
        vis_model = "moondream"
    else:
        text_model = "qwen2.5:1.5b"
        vis_model = "moondream"

    profile = HardwareProfile(
        os_name=os_name,
        cpu_name=cpu_name,
        cpu_threads=cpu_threads,
        ram_total_gb=ram_total_gb,
        ram_available_gb=ram_available_gb,
        disk_free_gb=disk_free_gb,
        gpu_vendor=gpu_vendor,
        gpu_names=gpu_names,
        vram_gb=vram_gb,
        cuda_available=cuda_available,
        whisper_device=whisper_device,
        whisper_compute_type=whisper_compute,
        whisper_recommended_model=whisper_model,
        recommended_text_model=text_model,
        recommended_vision_model=vis_model,
    )
    logger.info("Hardware detectado: %s", profile.to_dict())
    return profile
