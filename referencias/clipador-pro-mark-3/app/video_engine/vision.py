import base64
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Tuple

import numpy as np

from app.ai_engine.ollama_client import analyze_images_json
from app.core.config import FFMPEG_EXE
from app.core.logger import get_logger

logger = get_logger("vision")


def detect_webcam_region(video_path: Path, start_s: float, end_s: float) -> Tuple[bool, Optional[str]]:
    try:
        import cv2
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        face_cascade = cv2.CascadeClassifier(cascade_path)
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            logger.warning("OpenCV não conseguiu abrir %s para detecção de webcam.", video_path.name)
            return False, None

        dur = max(1.0, end_s - start_s)
        sample_times = [start_s + dur * r for r in (0.15, 0.35, 0.55, 0.75, 0.90)]
        detections = []
        vid_w, vid_h = 0, 0

        for t in sample_times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            vid_h, vid_w = frame.shape[:2]
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(55, 55))
            if len(faces) > 0:
                fx, fy, fw, fh = max(faces, key=lambda b: b[2] * b[3])
                cx = (fx + fw / 2.0) / vid_w
                cy = (fy + fh / 2.0) / vid_h
                detections.append((cx, cy))
        cap.release()

        if len(detections) < 3 or vid_w == 0:
            return False, None

        avg_cx = float(np.mean([d[0] for d in detections]))
        avg_cy = float(np.mean([d[1] for d in detections]))

        cw = int(vid_w * 0.28)
        ch = int(vid_h * 0.38)
        if avg_cx < 0.45 and avg_cy < 0.55:
            x0, y0 = 0, 0
        elif avg_cx >= 0.55 and avg_cy < 0.55:
            x0, y0 = vid_w - cw, 0
        elif avg_cx < 0.45 and avg_cy >= 0.55:
            x0, y0 = 0, vid_h - ch
        elif avg_cx >= 0.55 and avg_cy >= 0.55:
            x0, y0 = vid_w - cw, vid_h - ch
        else:
            return False, None

        return True, f"crop={cw}:{ch}:{x0}:{y0}"
    except Exception as exc:
        logger.warning("Detecção de webcam falhou para %s: %s", video_path.name, exc)
        return False, None


def verify_clip_with_vision(
    video_path: Path,
    candidate: dict,
    vision_model: str,
    work_dir: Path,
) -> bool:
    ini = float(candidate["inicio"])
    fim = float(candidate["fim"])
    frames_dir = work_dir / f"vision_{int(ini)}"
    shutil.rmtree(frames_dir, ignore_errors=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        FFMPEG_EXE, "-y", "-ss", f"{ini:.2f}", "-to", f"{fim:.2f}",
        "-i", str(video_path), "-vf", "fps=1/4,scale=640:-1",
        str(frames_dir / "frame_%02d.jpg"),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        logger.warning("FFmpeg falhou ao extrair frames de visão: %s", res.stderr[-250:])
        return True

    frame_files = sorted(frames_dir.glob("frame_*.jpg"))[:6]
    if not frame_files:
        return True

    images_b64 = [base64.b64encode(f.read_bytes()).decode("utf-8") for f in frame_files]
    prompt = (
        f"Analise visualmente estes frames. Contexto: {candidate.get('motivo', '')}. "
        'Se for apenas tela preta, tela de encerramento ou menu parado sem nada acontecendo, responda {"aprovado": false}. '
        'Caso contrário, {"aprovado": true}.'
    )
    try:
        data = analyze_images_json(vision_model, prompt, images_b64)
        return bool(data.get("aprovado", True))
    except Exception as exc:
        logger.warning("Verificação visual com %s falhou (%s); mantendo corte por padrão.", vision_model, exc)
        return True
