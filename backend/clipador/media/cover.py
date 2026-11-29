"""Capa (JPG) de cada corte com o "texto da capa" escrito, e sempre montada de novo quando esse texto muda.

O render guarda, ao lado do corte, o quadro limpo da capa (`clip_N_capa_base.jpg`: no corte vertical ele sai do
mesmo comando do FFmpeg, antes da legenda, do gancho, do CTA e do logo; no corte longo e o quadro do original) e um
arquivo `clip_N_capa.json` com o que a montagem precisa (layout, faixa da camera, quadro do jogo, rostos achados) e
o texto que esta escrito na capa agora. A capa `clip_N.jpg` e montada so com o Pillow, sem renderizar o video:

* logo depois do render, quando o pipeline grava o corte (os titulos e o texto da capa da IA chegam nesse momento);
* quando o texto da capa e editado no painel;
* em qualquer outra gravacao do corte em que o texto desejado e diferente do que esta na imagem.

Isso e feito por um gancho do SQLAlchemy (`before_update` do Clip): quem grava o corte nao precisa lembrar de
chamar nada. Sem quadro base (corte renderizado antes desta versao), nada e feito aqui: o painel manda renderizar
de novo.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path

from PIL import Image

log = logging.getLogger("clipador.cover")

BASE_SUFFIX = "_capa_base.jpg"
INFO_SUFFIX = "_capa.json"
MANUAL_SOURCE = "editado manualmente"


def base_path(cover: str | Path) -> Path:
    cover = Path(cover)
    return cover.with_name(f"{cover.stem}{BASE_SUFFIX}")


def info_path(cover: str | Path) -> Path:
    cover = Path(cover)
    return cover.with_name(f"{cover.stem}{INFO_SUFFIX}")


def read_info(cover: str | Path) -> dict | None:
    try:
        data = json.loads(info_path(cover).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_info(cover: Path, info: dict) -> None:
    path = info_path(cover)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def detect_faces(img: Image.Image) -> list[list[float]]:
    """Rostos (x, y, w, h normalizados) no quadro da capa, pelo YuNet ja usado na escolha da capa; [] sem o modelo."""
    try:
        import numpy as np

        from ..live import face_finder

        find = face_finder()
        if find is None:
            return []
        faces: list = []
        # duas escalas: na imagem inteira o YuNet perde o rosto em close (maior que a janela dele); reduzida, acha
        for scale in (1.0, 0.3):
            im = img.convert("RGB")
            if scale != 1.0:
                im = im.resize((max(32, int(im.width * scale)), max(32, int(im.height * scale))), Image.BILINEAR)
            rgb = np.asarray(im)
            for f in find(np.ascontiguousarray(rgb[:, :, ::-1])):
                box = [float(v) for v in f[:4]]
                if not any(_iou(box, other) > 0.3 for other in faces):
                    faces.append(box)
    except Exception:  # noqa: BLE001  (sem rosto a capa sai do mesmo jeito, so sem o criterio)
        log.debug("detecção de rosto da capa falhou", exc_info=True)
        return []
    return [[round(v, 4) for v in f] for f in faces]


def _iou(a: list[float], b: list[float]) -> float:
    ix = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def desired_text(meta: dict | None, plan: dict | None) -> str:
    """Texto que deve estar escrito na capa. Corte vertical: o texto da capa (da IA ou editado). Corte longo: o texto
    editado no painel; senao o pedido na criacao do corte longo; senao o da IA."""
    meta = meta if isinstance(meta, dict) else {}
    plan = plan if isinstance(plan, dict) else {}
    cover_text = str(meta.get("cover_text") or "").strip()
    if plan.get("format") == "horizontal":
        thumb = str(plan.get("thumb_text") or "").strip()
        if meta.get("source") == MANUAL_SOURCE and cover_text:
            return cover_text
        return thumb or cover_text
    return cover_text


def save_base(cover: str | Path, frame: Image.Image | str | Path, *, fmt: str, layout: str = "fill",
              cam_h: int | None = None, box: tuple[int, int, int, int] | None = None, cam_rect: dict | None = None,
              text: str | None = None, clean: bool = True) -> Path:
    """Guarda o quadro limpo e os dados da montagem. `text` e o que ja esta escrito em `cover` (None: nada)."""
    cover = Path(cover)
    base = base_path(cover)
    already = not isinstance(frame, Image.Image) and Path(frame).resolve() == base.resolve()
    if not isinstance(frame, Image.Image):
        with Image.open(frame) as im:
            frame = im.convert("RGB")
    frame = frame.convert("RGB")
    if not already:
        frame.save(base, "JPEG", quality=92)
    info = {"format": fmt, "layout": layout, "cam_h": cam_h, "box": list(box) if box else None,
            "cam_rect": cam_rect if isinstance(cam_rect, dict) else None,
            "faces": detect_faces(frame) if fmt == "vertical" else [],
            "clean": bool(clean), "text": text}
    _write_info(cover, info)
    return base


def compose(cover: str | Path, text: str, *, fonts_dir: Path | None = None) -> bool:
    """Monta `cover` a partir do quadro base com `text`. False sem quadro base (nada muda)."""
    from .thumbnail import compose_thumbnail, compose_vertical_cover

    cover = Path(cover)
    info = read_info(cover)
    base = base_path(cover)
    if info is None or not base.exists():
        return False
    with Image.open(base) as im:
        frame = im.convert("RGB")
    try:
        if info.get("format") == "horizontal":
            img = compose_thumbnail(frame, text=text, cam_rect=info.get("cam_rect"), fonts_dir=fonts_dir)
        else:
            box = info.get("box")
            img = compose_vertical_cover(frame, text, layout=str(info.get("layout") or "fill"),
                                         cam_h=info.get("cam_h"), box=tuple(box) if box else None,
                                         faces=info.get("faces") or [], fonts_dir=fonts_dir)
    except Exception:  # noqa: BLE001  (texto que nao deu para montar: a capa fica o quadro limpo, nunca a legenda)
        log.warning("não foi possível escrever o texto na capa %s", cover, exc_info=True)
        img, text = frame, ""
    tmp = cover.with_name(f"{cover.stem}_nova.jpg")
    img.save(tmp, "JPEG", quality=90, optimize=True)
    os.replace(tmp, cover)
    _write_info(cover, {**info, "text": text})
    return True


def finish_render_cover(cover: Path, base_frame: Path | None, *, fmt: str = "vertical", layout: str = "fill",
                        cam_h: int | None = None, box: tuple[int, int, int, int] | None = None,
                        fallback=None) -> Path:
    """Fim do render vertical: com o quadro limpo, a capa e esse quadro (o texto entra quando o corte e gravado);
    sem ele (o FFmpeg nao entregou), `fallback()` grava um quadro do video final, como antes."""
    if base_frame is not None and base_frame.exists():
        try:
            save_base(cover, base_frame, fmt=fmt, layout=layout, cam_h=cam_h, box=box, text="")
            shutil.copyfile(base_path(cover), cover)
            return cover
        except (OSError, ValueError):
            log.warning("quadro limpo da capa inválido", exc_info=True)
    base_path(cover).unlink(missing_ok=True)
    info_path(cover).unlink(missing_ok=True)
    if fallback is not None:
        fallback()
    return cover


def sync_clip_cover(clip, *, fonts_dir: Path | None = None) -> bool:
    """Escreve na capa do corte o texto desejado, se ele for diferente do que esta na imagem. True se montou."""
    cover = getattr(clip, "cover_path", None)
    if not cover:
        return False
    cover = Path(cover)
    info = read_info(cover)
    if info is None or not base_path(cover).exists():
        return False
    want = desired_text(getattr(clip, "meta", None), getattr(clip, "plan", None))
    if info.get("text") == want and cover.exists():
        return False
    if fonts_dir is None:
        from ..config import get_settings

        fonts_dir = get_settings().fonts_dir
    return compose(cover, want, fonts_dir=fonts_dir)


def needs_rerender_for_text(clip) -> bool:
    """Corte renderizado antes da capa com texto (sem quadro limpo): so um novo render escreve o texto."""
    cover = getattr(clip, "cover_path", None)
    return bool(cover) and Path(cover).exists() and not base_path(cover).exists()


def remove_cover_files(cover: str | Path | None) -> None:
    if not cover:
        return
    base_path(cover).unlink(missing_ok=True)
    info_path(cover).unlink(missing_ok=True)


_HOOKED = False


def _before_update(mapper, connection, target) -> None:  # noqa: ARG001
    try:
        sync_clip_cover(target)
    except Exception:  # noqa: BLE001  (a capa nunca impede gravar o corte)
        log.warning("não foi possível atualizar a capa do corte %s", getattr(target, "id", "?"), exc_info=True)


def install_clip_cover_hook() -> None:
    """Liga a montagem automatica da capa a toda gravacao de um corte (uma vez por processo)."""
    global _HOOKED
    if _HOOKED:
        return
    from sqlalchemy import event

    from ..models import Clip

    event.listen(Clip, "before_update", _before_update)
    _HOOKED = True
