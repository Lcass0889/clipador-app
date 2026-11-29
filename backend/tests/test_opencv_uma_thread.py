"""O YuNet roda com o OpenCV em uma thread so.

Com o pool de threads do OpenCV 5, a deteccao de rosto corrompia de vez em quando, sob carga, o indice do WAL do
SQLite (o -shm mapeado no mesmo processo): a tarefa seguinte falhava com "database disk image is malformed".
"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")


@pytest.fixture
def many_threads():
    before = cv2.getNumThreads()
    cv2.setNumThreads(4)
    yield
    cv2.setNumThreads(before)


def test_detector_da_facecam_desliga_as_threads_do_opencv(many_threads):
    from clipador.media.analysis import FaceDetector

    FaceDetector()
    assert cv2.getNumThreads() == 1


def test_detector_da_capa_desliga_as_threads_do_opencv(many_threads):
    from clipador.live import face_finder

    face_finder()
    assert cv2.getNumThreads() == 1


def test_detectores_sao_reaproveitados_sem_trocar_de_tamanho():
    """Criar, redimensionar e soltar um detector por chamada liberava buffers que o OpenCV ainda escrevia."""
    import numpy as np

    from clipador.live import face_finder
    from clipador.media import analysis

    det = analysis.FaceDetector()
    if not det.ok:
        pytest.skip("modelo YuNet ausente")
    find = face_finder()
    wide, tall = np.zeros((540, 960, 3), np.uint8), np.zeros((576, 324, 3), np.uint8)
    assert det.detect(wide) == [] and find(tall) == [] and find(wide) == []
    first = dict(analysis._YUNET)
    assert det.detect(wide) == [] and find(tall) == [] and find(wide) == [] and analysis.FaceDetector().ok
    assert {k: id(v) for k, v in analysis._YUNET.items()} == {k: id(v) for k, v in first.items()}
    assert len({(k[2], k[3]) for k in first}) >= 2  # um detector por tamanho, sem setInputSize
