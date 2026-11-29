"""Aceleracao NVIDIA: onde ficam as DLLs do CUDA e o que esta ativo nesta maquina.

As bibliotecas cuBLAS/cuDNN podem vir de tres lugares:
- pacotes pip `nvidia-*` no site-packages (instalacao pelo requirements.txt);
- o pacote opcional do app desktop, instalado em CLIPADOR_GPU_DIR (pip --target);
- uma instalacao do CUDA no sistema, ja presente no PATH.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from .config import get_settings

CUBLAS_DLL = "cublas64_12.dll"
CUDNN_GLOB = "cudnn*.dll"
# No PATH do sistema so conferimos nomes conhecidos (um stat por pasta, sem listar pastas enormes como System32).
CUDNN_KNOWN = ("cudnn64_9.dll", "cudnn_ops64_9.dll", "cudnn64_8.dll", "cudnn_ops_infer64_8.dll")


def _site_packages_dirs() -> list[Path]:
    return sorted({Path(p) for p in sys.path if p and p.rstrip("\\/").endswith("site-packages")})


def nvidia_bin_dirs() -> list[Path]:
    """Pastas nvidia/*/bin do site-packages e de CLIPADOR_GPU_DIR, sem repeticao."""
    bases = _site_packages_dirs()
    gpu_dir = get_settings().gpu_dir
    if gpu_dir is not None:
        bases.append(Path(gpu_dir))
    out: list[Path] = []
    seen: set[str] = set()
    for base in bases:
        nvidia = base / "nvidia"
        try:
            subs = sorted(nvidia.iterdir()) if nvidia.is_dir() else []
        except (OSError, ValueError):
            continue
        for sub in subs:
            bin_dir = sub / "bin"
            key = os.path.normcase(str(bin_dir))
            if key not in seen and _exists(bin_dir, folder=True):
                seen.add(key)
                out.append(bin_dir)
    return out


def _path_dirs() -> list[Path]:
    return [Path(p) for p in os.environ.get("PATH", "").split(os.pathsep) if p.strip()]


def _exists(path: Path, *, folder: bool = False) -> bool:
    try:
        return path.is_dir() if folder else path.is_file()
    except (OSError, ValueError):
        return False


def _has_match(dirs: list[Path], pattern: str) -> bool:
    for d in dirs:
        try:
            if next(d.glob(pattern), None) is not None:
                return True
        except (OSError, ValueError):
            continue
    return False


def cuda_libs_present() -> bool:
    """True quando existem cublas64_12.dll e alguma cudnn*.dll nas pastas nvidia/*/bin (ou no PATH do sistema)."""
    packaged, system = nvidia_bin_dirs(), _path_dirs()
    if not any(_exists(d / CUBLAS_DLL) for d in packaged + system):
        return False
    return _has_match(packaged, CUDNN_GLOB) or any(_exists(d / name) for d in system for name in CUDNN_KNOWN)


def cuda_device_count() -> int:
    """Placas NVIDIA visiveis para o CTranslate2 (0 quando nao ha placa, driver ou a biblioteca)."""
    try:
        import ctranslate2

        return max(0, int(ctranslate2.get_cuda_device_count()))
    except Exception:  # noqa: BLE001
        return 0


def _nvenc_active() -> bool:
    try:
        from .media.ffmpeg import pick_video_encoder

        return pick_video_encoder() == "h264_nvenc"
    except Exception:  # noqa: BLE001  (FFmpeg ausente ou travado: sem NVENC)
        return False


def _detail(count: int, libs: bool, nvenc: bool, whisper_device: str, desktop: bool) -> str:
    encode = ("A codificação NVENC está ativa." if nvenc
              else "A codificação de vídeo usa o processador (libx264).")
    if count > 0 and libs and whisper_device != "cpu":
        if nvenc:
            return "Transcrição na GPU e codificação NVENC ativas."
        return f"Transcrição na GPU ativa. {encode}"
    if whisper_device == "cpu":
        return f"A transcrição está configurada para usar o processador. {encode}"
    if count > 0:
        fix = ("Instale o pacote de aceleração NVIDIA para usar a placa." if desktop
               else "Instale os pacotes nvidia-cublas-cu12 e nvidia-cudnn-cu12 para usar a placa.")
        return ("Placa NVIDIA detectada, mas faltam as bibliotecas CUDA: a transcrição usa o processador. "
                f"{fix} {encode}")
    return f"Nenhuma placa NVIDIA disponível para a transcrição: ela usa o processador. {encode}"


def status() -> dict:
    """Bloco "gpu" de GET /api/settings. Nunca levanta excecao: na duvida, informa que nao ha aceleracao."""
    gpu_dir: str | None = None
    whisper_device, desktop, libs = "auto", False, False
    try:
        s = get_settings()
        gpu_dir = str(s.gpu_dir) if s.gpu_dir is not None else None
        whisper_device, desktop = s.whisper_device, s.desktop
    except Exception:  # noqa: BLE001
        pass
    try:
        libs = cuda_libs_present()
    except Exception:  # noqa: BLE001
        pass
    count, nvenc = cuda_device_count(), _nvenc_active()
    return {"device_count": count, "cuda_libs": libs, "nvenc": nvenc, "gpu_dir": gpu_dir,
            "detail": _detail(count, libs, nvenc, whisper_device, desktop)}
