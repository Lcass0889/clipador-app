from typing import Tuple

from app.ai_engine.ollama_client import list_installed_models
from app.core.config import load_settings
from app.core.hardware import HardwareProfile, detect_hardware
from app.core.logger import get_logger

logger = get_logger("model_selector")


def resolve_active_models(hw: HardwareProfile | None = None) -> Tuple[str, str]:
    hw = hw or detect_hardware()
    settings = load_settings()
    installed = list_installed_models()

    pref_text = (settings.get("text_model") or "").strip()
    pref_vis = (settings.get("vision_model") or "").strip()

    if pref_text:
        text_model = pref_text
    else:
        rec_t = hw.recommended_text_model
        text_model = next(
            (m for m in installed if m == rec_t or m.startswith(rec_t)),
            next((m for m in installed if any(k in m for k in ("qwen", "llama3.1", "gemma"))), rec_t),
        )

    if pref_vis:
        vision_model = pref_vis
    else:
        rec_v = hw.recommended_vision_model
        vision_model = next(
            (m for m in installed if m == rec_v or m.startswith(rec_v)),
            next((m for m in installed if "vision" in m or "moondream" in m), rec_v),
        )

    logger.info("Modelos resolvidos: texto=%s | visao=%s", text_model, vision_model)
    return text_model, vision_model
