"""Transcricao local com faster-whisper: idioma detectado e tempo de cada palavra.

Roda na GPU (CUDA) quando disponivel e cai para CPU automaticamente. Nada sai da maquina.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .. import gpu
from ..config import get_settings

log = logging.getLogger("clipador.transcribe")

_model = None
_model_key: tuple[str, str, str] | None = None
_lock = threading.Lock()
_dll_dirs: dict[str, object] = {}  # pastas ja registradas com os.add_dll_directory (uma vez por processo)


@dataclass
class Transcript:
    language: str = ""
    language_probability: float = 0.0
    duration: float = 0.0
    segments: list[dict] = field(default_factory=list)  # {id, start, end, text, words:[{t0,t1,text,p}]}
    model: str = ""
    device: str = ""

    def save(self, path: Path) -> None:
        data = {k: v for k, v in self.__dict__.items() if not k.startswith("_")}
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> Transcript:
        return cls(**json.loads(path.read_text(encoding="utf-8")))

    def words(self, start: float = 0.0, end: float | None = None) -> list[dict]:
        out = []
        for seg in self.segments:
            if seg["end"] < start or (end is not None and seg["start"] > end):
                continue
            for w in seg.get("words", []):
                if w["t1"] > start and (end is None or w["t0"] < end):
                    out.append(w)
        return out

    def text_between(self, start: float, end: float) -> str:
        return " ".join(w["text"].strip() for w in self.words(start, end)).strip()

    def drop_foreign(self) -> int:
        """Tira as falas marcadas como de outro idioma (`lang`, posto por `mark_foreign_segments`): na live de GTA 6
        o jogo fala inglês nas cutscenes enquanto o streamer fala português, e a legenda, o SRT, a seleção e os
        textos da IA mostravam "FUCK IS THIS" como se fosse o streamer. A marca fica no arquivo; aqui só sai da
        versão usada pelo motor. Devolve quantos trechos saíram."""
        keep = [s for s in self.segments if not s.get("lang")]
        dropped = len(self.segments) - len(keep)
        # guardado para a seleção reconhecer cutscene sem reação (foreign_seconds); não vai para o arquivo
        self._foreign_spans = [(float(s["start"]), float(s["end"])) for s in self.segments if s.get("lang")]
        self.segments = keep
        return dropped

    def foreign_seconds(self, start: float, end: float) -> float:
        """Segundos de fala do jogo (trechos tirados por `drop_foreign`) entre `start` e `end`."""
        return sum(max(0.0, min(b, end) - max(a, start)) for a, b in getattr(self, "_foreign_spans", ()))

    def mark_sentence_ends(self, names=()) -> int:
        """Poe o ponto final que o reconhecimento de fala nao pos entre dois segmentos.

        Com audio de live o Whisper muitas vezes nao pontua: "Se você passa, você muda o dia" / "Uma linha no meio
        do oceano" vinham como dois segmentos sem ponto. A selecao ja tratava o segmento novo com maiuscula como
        fim de frase (sentence_bounds), mas a legenda, o SRT e os textos para a IA so viam as palavras e mostravam
        "o dia Uma linha" (maiuscula solta no meio da linha). Aqui a palavra anterior ganha o "." e todos passam a
        usar o mesmo limite de frase.

        Nao conta como comeco de frase um nome proprio: termo do glossario (`names`) ou palavra que aparece com
        maiuscula no meio de um segmento pelo menos tantas vezes quanto em minuscula ("Jason", "Rockstar", "I").
        "Eu" nao e nome: em portugues so vem com maiuscula no comeco da frase, e trata-lo como nome deixava
        "galera Eu simplesmente dormi" e "ontem Eu vou aí" na legenda (paulinho, 20/11).

        Depois de artigo ou preposicao ("pra", "de", "o") a frase nao terminou: ali nao entra ponto e a maiuscula
        que o Whisper pos no segmento novo cai ("pra Fazer um treino" vira "pra fazer um treino").
        Devolve quantos pontos foram postos."""
        proper: set[str] = {_norm_token(n) for n in names or () if str(n).strip()}
        caps: dict[str, int] = {}
        lower: dict[str, int] = {}
        for seg in self.segments:
            ws = seg.get("words") or []
            for i, w in enumerate(ws):
                tok = _norm_token(w.get("text", ""))
                lead = str(w.get("text", "")).lstrip(" \"'“‘(¿¡-")[:1]
                if lead.islower():
                    lower[tok] = lower.get(tok, 0) + 1
                if i == 0:
                    continue
                prev = str(ws[i - 1].get("text", "")).rstrip()
                if lead.isupper() and not prev.endswith((".", "!", "?", "…", ":")):
                    caps[tok] = caps.get(tok, 0) + 1  # maiuscula no meio da frase: provavel nome
        proper |= {tok for tok, n in caps.items() if tok and n >= lower.get(tok, 0)}
        changed = 0
        prev_word: dict | None = None
        prev_seg: dict | None = None
        for seg in self.segments:
            ws = seg.get("words") or []
            if ws and prev_word is not None and prev_seg is not None:
                first = str(ws[0].get("text", "")).lstrip(" \"'“‘(¿¡-")
                text = str(prev_word.get("text", "")).rstrip()
                open_end = text and not text.endswith((".", "!", "?", "…", ":", ";", ",", "-", "—")) \
                    and text[-1:].isalnum()
                if first[:1].isupper() and _norm_token(first) not in proper and open_end:
                    # "pra" + "Fazer um treino": a frase continua. "uns" + "Ah, tem que": o streamer se interrompeu
                    # (interjeicao com virgula), frase nova. Palavra que nunca aparece em minuscula ("Brian") e nome.
                    if _norm_token(text) in CONTINUES and not first.rstrip().endswith((",", "!", "?")):
                        if lower.get(_norm_token(first), 0):
                            ws[0]["text"] = _lower_first(str(ws[0]["text"]))
                            seg["text"] = " ".join(str(w["text"]).strip() for w in ws)
                    else:
                        prev_word["text"] = str(prev_word["text"]).rstrip() + "."
                        seg_text = str(prev_seg.get("text", "")).rstrip()
                        if seg_text and seg_text[-1:].isalnum():
                            prev_seg["text"] = seg_text + "."
                        changed += 1
            if ws:
                prev_word, prev_seg = ws[-1], seg
        self.capitalize_sentences()
        return changed

    def join_hyphen_pieces(self) -> int:
        """Junta as partes de palavra com hifen que o Whisper entrega separadas: "bem" + "-vindos", "Diga" + "-me",
        "8" + "-7" + "-3". A legenda mostrava "BEM -VINDOS" e podia por "escola" e "-família" em linhas diferentes.
        A palavra junta vai do inicio da primeira ao fim da ultima. Devolve quantas partes foram juntadas."""
        joined = 0
        for seg in self.segments:
            ws = seg.get("words") or []
            out: list[dict] = []
            for w in ws:
                text = str(w.get("text", ""))
                if out and _is_hyphen_piece(str(out[-1].get("text", "")), text, float(w["t0"]) - float(out[-1]["t1"])):
                    prev = out[-1]
                    merged = {**prev, "t1": max(float(prev["t1"]), float(w["t1"])), "text": prev["text"] + text}
                    if "p" in prev and "p" in w:
                        merged["p"] = min(float(prev["p"]), float(w["p"]))
                    out[-1] = merged
                    joined += 1
                    continue
                out.append(w)
            if len(out) != len(ws):
                seg["words"] = out
                seg["text"] = " ".join(str(w["text"]).strip() for w in out)
        return joined

    def capitalize_sentences(self) -> int:
        """Primeira palavra depois de um fim de frase (".", "!", "?") com maiuscula. O Whisper as vezes poe o ponto e
        continua em minuscula ("...faz com que a escola funcione." / "claro que não isoladamente", corte 11 da
        claude-v3): a legenda e o SRT mostravam a frase nova comecando em minuscula. Reticencias nao contam (sao
        pausa no meio da frase). O texto do segmento acompanha. Devolve quantas palavras mudaram."""
        changed = 0
        prev = ""
        for seg in self.segments:
            ws = seg.get("words") or []
            seg_changed = False
            for w in ws:
                text = str(w.get("text", ""))
                p = prev.rstrip().rstrip("\"'”’)")
                if p.endswith((".", "!", "?")) and not p.endswith(("..", "…")):
                    new = _upper_first(text)
                    if new != text:
                        w["text"] = new
                        changed += 1
                        seg_changed = True
                prev = text
            if seg_changed:
                seg["text"] = " ".join(str(w["text"]).strip() for w in ws)
        return changed

    def apply_glossary(self, pairs) -> int:
        """Corrige o que o reconhecimento de fala erra sempre do mesmo jeito: nome do streamer, apelidos, jogos e
        girias (ex.: "gaulês" -> "Gaules", "clics cloud" -> "skills Claude"). Troca palavras inteiras, inclusive
        sequencias de palavras, sem mexer nos tempos. Devolve quantas trocas fez."""
        rules: list[tuple[list[str], str]] = []
        for pair in pairs or []:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                continue
            src = [t for t in (_norm_token(x) for x in str(pair[0]).split()) if t]
            dst = str(pair[1]).strip()
            if src and dst:
                rules.append((src, dst))
        if not rules:
            return 0
        rules.sort(key=lambda r: -len(r[0]))  # a frase mais longa ganha da palavra solta
        changed = 0
        for seg in self.segments:
            words = seg.get("words") or []
            out: list[dict] = []
            i = 0
            seg_changed = False
            while i < len(words):
                hit = None
                for src, dst in rules:
                    k = len(src)
                    if i + k <= len(words) and all(_norm_token(words[i + j]["text"]) == src[j] for j in range(k)):
                        hit = (k, dst)
                        break
                if hit is None:
                    out.append(words[i])
                    i += 1
                    continue
                k, dst = hit
                first, last = words[i], words[i + k - 1]
                tail = re.search(r"[.,!?;:…]+$", last["text"])
                out.append({**first, "t1": last["t1"], "text": dst + (tail.group(0) if tail else "")})
                i += k
                changed += 1
                seg_changed = True
            if seg_changed:
                seg["words"] = out
                seg["text"] = " ".join(w["text"] for w in out)
        return changed


def _norm_token(text: str) -> str:
    return re.sub(r"^[\W_]+|[\W_]+$", "", str(text).strip().lower())


# palavras depois das quais a frase nao termina (artigo, preposicao, conjuncao): o segmento seguinte continua a frase
CONTINUES = {"o", "a", "os", "as", "um", "uma", "de", "do", "da", "dos", "das", "e", "em", "no", "na",
             "nos", "nas", "pra", "pro", "pras", "pros", "para", "com", "por", "pelo", "pela", "pelos", "pelas",
             "the", "an", "to", "of", "and"}
# pausa maxima entre as partes de uma palavra com hifen (o Whisper as entrega coladas, com 0 s entre elas)
HYPHEN_GAP_S = 0.15


def _is_hyphen_piece(prev: str, text: str, gap: float) -> bool:
    """"-vindos" depois de "bem": parte de palavra com hifen, colada na anterior. Travessao, "--" e a palavra
    anterior terminada em pontuacao ou hifen (gagueira, "Eu- eu") ficam como estao."""
    return (len(text) > 1 and text[0] == "-" and text[1].isalnum() and prev[-1:].isalnum()
            and gap <= HYPHEN_GAP_S)


def _lower_first(text: str) -> str:
    """Primeira letra em minuscula, so se o resto da palavra nao for maiusculo (sigla como "GTA" fica)."""
    for i, ch in enumerate(text):
        if ch.isalpha():
            rest = text[i + 1:]
            if ch.isupper() and not any(c.isupper() for c in rest):
                return text[:i] + ch.lower() + rest
            return text
    return text


def _upper_first(text: str) -> str:
    """Primeira letra em maiuscula (pula espaco, aspas e abre-parenteses); o resto fica como esta."""
    for i, ch in enumerate(text):
        if ch.isalpha():
            return text[:i] + ch.upper() + text[i + 1:] if ch.islower() else text
        if ch.isdigit():
            return text
    return text


def _add_cuda_dll_dirs() -> None:
    """No Windows, as DLLs do cuBLAS/cuDNN precisam estar no caminho de busca.

    Elas vem dos pacotes pip (site-packages/nvidia/*/bin) ou do pacote opcional do app desktop
    (CLIPADOR_GPU_DIR/nvidia/*/bin). Pode ser chamada varias vezes: cada pasta entra uma unica vez.
    """
    if sys.platform != "win32":
        return
    for bin_dir in gpu.nvidia_bin_dirs():
        folder = str(bin_dir)
        key = os.path.normcase(folder)
        if key not in _dll_dirs:
            try:
                _dll_dirs[key] = os.add_dll_directory(folder)
            except OSError:
                _dll_dirs[key] = None
        current = os.environ.get("PATH", "")
        if key not in {os.path.normcase(p) for p in current.split(os.pathsep)}:
            os.environ["PATH"] = folder + os.pathsep + current


def _cuda_usable() -> bool:
    """Sem as DLLs do CUDA o carregamento na GPU falha (e a falta do cuDNN pode derrubar o processo)."""
    if sys.platform != "win32":
        return True
    if gpu.cuda_libs_present():
        return True
    log.warning("placa NVIDIA detectada, mas as bibliotecas CUDA não foram encontradas; transcrevendo na CPU")
    return False


def _candidates() -> list[tuple[str, str, str]]:
    s = get_settings()
    model = s.whisper_model
    out: list[tuple[str, str, str]] = []
    if s.whisper_device in ("auto", "cuda"):
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0 and _cuda_usable():
                ct = s.whisper_compute_type if s.whisper_compute_type != "auto" else "float16"
                out.append((model, "cuda", ct))
                if ct != "int8_float16":
                    out.append((model, "cuda", "int8_float16"))
        except Exception:  # noqa: BLE001
            pass
    if s.whisper_device in ("auto", "cpu") or not out:
        out.append((model if s.whisper_device == "cpu" else "small", "cpu", "int8"))
    return out


# Trechos das mensagens do CTranslate2/cuDNN/Windows quando a GPU ou uma DLL do CUDA falha.
_GPU_ERROR_MARKERS = ("cuda", "cudnn", "cublas", "nvidia", "out of memory", "dll", "cannot be loaded",
                      "could not load", "not found or cannot", "module could not be found",
                      "winerror 126", "winerror 127")


def _is_gpu_failure(exc: BaseException) -> bool:
    """True quando o erro veio da GPU ou de uma biblioteca do CUDA ausente: vale repetir na CPU."""
    msg = str(exc).lower()
    return any(marker in msg for marker in _GPU_ERROR_MARKERS)


def load_model(force_cpu: bool = False):
    global _model, _model_key
    from faster_whisper import WhisperModel

    _add_cuda_dll_dirs()
    errors: list[str] = []
    candidates = _candidates()
    if force_cpu:
        # Com CLIPADOR_WHISPER_DEVICE=cuda nao ha candidato de CPU na lista: a queda para a CPU cria um.
        candidates = [k for k in candidates if k[1] == "cpu"] or [("small", "cpu", "int8")]
    for key in candidates:
        if _model is not None and _model_key == key:
            return _model, key
        try:
            m = WhisperModel(key[0], device=key[1], compute_type=key[2],
                             download_root=str(get_settings().data_dir / "models"))
            _model, _model_key = m, key
            return m, key
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{key}: {exc}")
    raise RuntimeError("Não foi possível carregar o modelo de transcrição. " + " | ".join(errors)[-500:])


def unload_model() -> None:
    global _model, _model_key
    _model = None
    _model_key = None
    import gc

    gc.collect()


CHUNK_SECONDS = 20 * 60  # blocos de 20 min limitam o uso de memoria em videos longos
SAMPLE_RATE = 16000


def _decode_audio(src: Path, start: float, length: float):
    """Decodifica um trecho para float32 mono 16 kHz usando o FFmpeg (independe da versao do PyAV)."""
    import subprocess

    import numpy as np

    from ..media.ffmpeg import CREATE_NO_WINDOW

    cmd = [get_settings().ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error",
           "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(src),
           "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"]
    proc = subprocess.run(cmd, capture_output=True, creationflags=CREATE_NO_WINDOW)
    if proc.returncode != 0 and not proc.stdout:
        raise RuntimeError("Não foi possível extrair o áudio: " + proc.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


# Idioma do bloco: o Whisper sozinho olha só os primeiros 30 s de fala. Live que começa numa cutscene em inglês
# (alanzoka, GTA 6, 20/11/2026) virava "inglês" inteira e a fala do streamer saía TRADUZIDA ("I'm going to send 100
# for a family?"). Aqui vota em até LANG_WINDOWS janelas de 30 s espalhadas pela fala do bloco.
LANG_WINDOWS = 8
# o idioma do projeto vence quando tem pelo menos esta parte da fala (o resto é o jogo, um vídeo, um convidado)
PREFER_SHARE = 0.25
# Trecho de outro idioma (fala do jogo): medido no áudio real, fala do streamer dá pt ~1,00 e a cutscene en >= 0,9
# com pt ~0,00; trecho curto erra ("Opa, velho" 0,7 s saiu en 0,94), então só conta a partir de FOREIGN_MIN_S.
FOREIGN_MIN_S = 1.0
FOREIGN_TOP_P = 0.75
FOREIGN_MAIN_P = 0.05
# Cena do jogo: trecho colado (até FOREIGN_GAP_S) a uma fala do jogo vai junto quando o idioma principal nele fica
# abaixo de FOREIGN_SCENE_MAIN_P, mesmo curto ou com o outro idioma menos certo ("She shorty?", "Wow.", "Hey, bruh."
# em sequência; "Cuidate, mija" en 0,64 pt 0,02). A fala do streamer dá pt ~1,00 e para a propagação.
FOREIGN_GAP_S = 1.5
FOREIGN_SCENE_MAIN_P = 0.1


def detect_block_language(model, audio, prefer: str = "") -> tuple[str, float]:
    """Idioma da fala de um bloco de áudio, votando em várias janelas de fala. Devolve ("", 0) sem fala."""
    import numpy as np
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    stamps = get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=400))
    if not stamps:
        return "", 0.0
    speech = np.concatenate([audio[s["start"]:s["end"]] for s in stamps])
    if len(speech) < SAMPLE_RATE:
        return "", 0.0
    n = int(model.feature_extractor.n_samples)  # 30 s
    count = max(1, min(LANG_WINDOWS, len(speech) // n))
    span = max(0, len(speech) - n)
    starts = [round(span * i / (count - 1)) if count > 1 else 0 for i in range(count)]
    totals: dict[str, float] = {}
    for st in starts:
        _, _, probs = model.detect_language(speech[st:st + n])
        for code, p in probs:
            totals[code] = totals.get(code, 0.0) + float(p) / count
    best = max(totals, key=totals.get)
    prefer = (prefer or "")[:2].lower()
    if prefer and prefer != best and totals.get(prefer, 0.0) >= PREFER_SHARE:
        return prefer, totals[prefer]
    return best, totals[best]


def mark_foreign_segments(model, audio, segments: list[dict], offset: float, main: str) -> int:
    """Marca com `lang` os trechos falados em outro idioma que não o principal (a fala do jogo), medindo o idioma
    no áudio de cada trecho. Não depende do texto: com o idioma forçado, o Whisper pode até traduzir a fala do jogo.
    Devolve quantos trechos foram marcados."""
    main = (main or "")[:2].lower()
    if not main or not segments:
        return 0
    probs: list[dict | None] = []
    for s in segments:
        a = audio[max(0, int((s["start"] - offset) * SAMPLE_RATE)):int((s["end"] - offset) * SAMPLE_RATE)]
        if len(a) < SAMPLE_RATE * 0.3:
            probs.append(None)
            continue
        _, _, allp = model.detect_language(a)
        probs.append({code: float(p) for code, p in allp})
    marked = 0
    for s, d in zip(segments, probs):
        if d is None or s["end"] - s["start"] < FOREIGN_MIN_S:
            continue
        top = max(d, key=d.get)
        if top != main and d[top] >= FOREIGN_TOP_P and d.get(main, 0.0) <= FOREIGN_MAIN_P:
            s["lang"] = top
            marked += 1
    changed = True
    while changed:  # a cena se estende pelos vizinhos até bater numa fala no idioma principal
        changed = False
        for i, s in enumerate(segments):
            d = probs[i]
            if s.get("lang") or (d is not None and d.get(main, 0.0) >= FOREIGN_SCENE_MAIN_P):
                continue
            for j in (i - 1, i + 1):
                if 0 <= j < len(segments) and segments[j].get("lang") and \
                        max(segments[j]["start"] - s["end"], s["start"] - segments[j]["end"]) <= FOREIGN_GAP_S:
                    s["lang"] = segments[j]["lang"]
                    marked += 1
                    changed = True
                    break
    return marked


# Buraco de fala: transcrevendo o bloco inteiro, o Whisper às vezes pula 20 a 50 s de fala do streamer (bistecone,
# GTA 6, 20/11/2026: "não tem gasolina aqui... deixou o cara escapar... GG" e "e agora você não vai fugir... acabou"
# sumiram da transcrição, e o corte daquele trecho saiu SEM legenda). O mesmo trecho transcrito sozinho sai certo.
# Aqui o detector de voz aponta a fala que ficou sem nenhum trecho e só ela é transcrita de novo, em pedaços curtos,
# SEM o nome do jogo como dica (com "GTA VI" de dica o Whisper voltava a pular o trecho ou inventava "Falei!" em série).
GAP_COVER_PAD_S = 0.3  # folga em volta de um trecho transcrito: a borda do VAD e a do Whisper não batem exato
GAP_MIN_PIECE_S = 0.4  # pedaço de fala descoberto menor que isto é borda, não fala perdida
GAP_JOIN_S = 5.0  # pedaços descobertos a menos disto viram uma região só (mais contexto para o Whisper)
GAP_MIN_SPEECH_S = 1.0  # região com menos fala descoberta que isto fica como está
GAP_WINDOW_S = 28.0  # cada região é transcrita em janelas de até isto (o Whisper olha 30 s por vez)
GAP_EDGE_S = 0.5  # áudio a mais em volta da região, para não cortar a primeira e a última palavra
# Sobre barulho de jogo a segunda passada também inventa. Medido nas lives de 20/11: fala real recuperada tinha
# confiança média das palavras 0,68 a 1,00; o inventado ("Não vai rolar, fia", "Nem vou rolar", "Ah, ok") 0,28 a 0,46.
GAP_MIN_WORD_P = 0.5
GAP_MIN_LOGPROB = -1.0
GAP_MAX_COMPRESSION = 2.4
# frases que o Whisper inventa sobre ruído (vêm das legendas dos vídeos com que ele foi treinado)
_GHOST = re.compile(r"sous-titr|legendas? pela comunidade|amara\.org|obrigad[oa] por assistir|inscreva-se|"
                    r"subtitles by|thanks for watching|transcri(?:ção|ption) by", re.I)
# o mesmo texto curto em série é alucinação ("What the hell?" 7 vezes em 20 s, alanzoka 20/11): fica no máximo 2 vezes
REPEAT_WINDOW_S = 15.0
REPEAT_MAX = 2
REPEAT_MAX_WORDS = 3


def _uncovered_speech(stamps: list[tuple[float, float]], covered: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Pedaços das falas do VAD (em segundos) que nenhum trecho transcrito cobre."""
    out: list[tuple[float, float]] = []
    spans = sorted((a - GAP_COVER_PAD_S, b + GAP_COVER_PAD_S) for a, b in covered)
    for a, b in stamps:
        pieces = [(a, b)]
        for ca, cb in spans:
            if cb <= a or ca >= b:
                continue
            nxt = []
            for pa, pb in pieces:
                if cb <= pa or ca >= pb:
                    nxt.append((pa, pb))
                    continue
                if ca > pa:
                    nxt.append((pa, ca))
                if cb < pb:
                    nxt.append((cb, pb))
            pieces = nxt
        out.extend(p for p in pieces if p[1] - p[0] >= GAP_MIN_PIECE_S)
    return out


def speech_gaps(stamps: list[tuple[float, float]], covered: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Regiões (início, fim) com fala segundo o VAD e nenhum trecho transcrito, juntando pedaços próximos. Uma fala
    já transcrita no meio separa as regiões: transcrita de novo, ela voltava duplicada ("Caceta! Caceta!")."""
    regions: list[list[float]] = []
    for a, b in sorted(_uncovered_speech(stamps, covered)):
        between = bool(regions) and any(ca < a and cb > regions[-1][1] for ca, cb in covered)
        if regions and a - regions[-1][1] <= GAP_JOIN_S and not between:
            regions[-1][1] = b
            regions[-1][2] += b - a
        else:
            regions.append([a, b, b - a])
    return [(a, b) for a, b, speech in regions if speech >= GAP_MIN_SPEECH_S]


def _norm_text(text: str) -> str:
    return " ".join(t for t in (_norm_token(x) for x in str(text).split()) if t)


def drop_repeats(segments: list[dict]) -> int:
    """Tira o mesmo texto curto repetido em série além de REPEAT_MAX vezes em REPEAT_WINDOW_S. Devolve quantos saíram."""
    keep: list[dict] = []
    seen: list[tuple[float, str]] = []
    dropped = 0
    for s in segments:
        key = _norm_text(s.get("text", ""))
        if key and len(key.split()) <= REPEAT_MAX_WORDS:
            t = float(s["start"])
            if sum(1 for t0, k in seen if k == key and t - t0 <= REPEAT_WINDOW_S) >= REPEAT_MAX:
                dropped += 1
                continue
            seen.append((t, key))
        keep.append(s)
    segments[:] = keep
    return dropped


def _inside(t: float, spans: list[tuple[float, float]]) -> bool:
    return any(a - 0.1 <= t <= b + 0.1 for a, b in spans)


def fill_speech_gaps(model, audio, segments: list[dict], offset: float, *, language: str | None,
                     is_cancelled: Callable[[], bool] | None = None) -> int:
    """Transcreve de novo a fala que o VAD ouviu e o Whisper pulou, e põe os trechos novos em `segments` (na ordem).
    Devolve quantos trechos entraram."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    sr = SAMPLE_RATE
    stamps = [(s["start"] / sr, s["end"] / sr)
              for s in get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=400))]
    covered = [(float(s["start"]) - offset, float(s["end"]) - offset) for s in segments]
    total = len(audio) / sr
    added: list[dict] = []
    for ga, gb in speech_gaps(stamps, covered):
        # a janela não entra na fala já transcrita dos lados
        a0 = max([max(0.0, ga - GAP_EDGE_S)] + [cb for ca, cb in covered if cb <= ga + GAP_COVER_PAD_S])
        b0 = min([min(total, gb + GAP_EDGE_S)] + [ca for ca, cb in covered if ca >= gb - GAP_COVER_PAD_S])
        start = a0
        while start < b0 - 0.05:
            if is_cancelled and is_cancelled():
                from ..media.ffmpeg import Cancelled

                raise Cancelled()
            end = min(b0, start + GAP_WINDOW_S)
            piece = audio[int(start * sr):int(end * sr)]
            segs, _ = model.transcribe(
                piece, language=language, task="transcribe", beam_size=5, word_timestamps=True,
                vad_filter=True, vad_parameters={"min_silence_duration_ms": 400},
                condition_on_previous_text=False, no_speech_threshold=0.6)
            for seg in segs:
                s0, s1 = float(seg.start) + start, float(seg.end) + start
                if not (ga - GAP_COVER_PAD_S <= (s0 + s1) / 2 <= gb + GAP_COVER_PAD_S):
                    continue
                if seg.avg_logprob < GAP_MIN_LOGPROB or getattr(seg, "compression_ratio", 0.0) > GAP_MAX_COMPRESSION:
                    continue
                if _GHOST.search(seg.text or ""):
                    continue
                all_words = [w for w in (seg.words or []) if w.word.strip()]
                # palavra que cai numa fala já transcrita é repetição dela
                ws = [w for w in all_words if not _inside((float(w.start) + float(w.end)) / 2 + start, covered)]
                if not ws or sum(float(w.probability) for w in ws) / len(ws) < GAP_MIN_WORD_P:
                    continue
                words = [{"t0": round(float(w.start) + start + offset, 3), "t1": round(float(w.end) + start + offset, 3),
                          "text": w.word.strip(), "p": round(float(w.probability), 3)} for w in ws]
                full = len(ws) == len(all_words)
                seg_out = {"id": -1,
                           "start": round(s0 + offset, 3) if full else words[0]["t0"],
                           "end": round(s1 + offset, 3) if full else words[-1]["t1"],
                           "text": seg.text.strip() if full else " ".join(w["text"] for w in words),
                           "words": words}
                added.append(seg_out)
                covered.append((seg_out["start"] - offset, seg_out["end"] - offset))
            start = end
    if added:
        segments.extend(added)
        segments.sort(key=lambda s: s["start"])
    return len(added)


def transcribe(
    src: Path,
    *,
    language: str | None = None,
    duration: float | None = None,
    on_progress: Callable[[float], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    initial_prompt: str | None = None,
    prefer_language: str | None = None,
) -> Transcript:
    """Transcreve o arquivo inteiro. `language=None` ativa a deteccao automatica (no primeiro bloco com fala), que
    da preferencia a `prefer_language` (o idioma do projeto) quando ele e boa parte da fala. Trechos em outro
    idioma (a fala do jogo) saem marcados com `lang`."""
    from ..media.ffmpeg import Cancelled, probe

    total = float(duration or probe(src).duration or 1.0)
    with _lock:
        last_exc: Exception | None = None
        for force_cpu in (False, True):
            try:
                model, key = load_model(force_cpu=force_cpu)
                out = Transcript(duration=total, model=key[0], device=key[1])
                lang = language or None
                offset = 0.0
                seg_id = 0
                while offset < total - 0.05:
                    length = min(CHUNK_SECONDS, total - offset)
                    audio = _decode_audio(src, offset, length)
                    if len(audio) < SAMPLE_RATE // 4:
                        break
                    voted, voted_p = "", 0.0
                    if lang is None:
                        voted, voted_p = detect_block_language(model, audio, prefer_language or "")
                        lang = voted or None
                    segments_iter, info = model.transcribe(
                        audio,
                        language=lang,
                        task="transcribe",
                        beam_size=5,
                        word_timestamps=True,
                        vad_filter=True,
                        vad_parameters={"min_silence_duration_ms": 400},
                        condition_on_previous_text=False,
                        initial_prompt=initial_prompt,
                        no_speech_threshold=0.6,
                    )
                    if not out.language:
                        out.language = voted or info.language
                        out.language_probability = float(voted_p if voted else info.language_probability)
                        lang = lang or info.language
                    before = len(out.segments)
                    for seg in segments_iter:
                        if is_cancelled and is_cancelled():
                            raise Cancelled()
                        words = [{"t0": round(float(w.start) + offset, 3), "t1": round(float(w.end) + offset, 3),
                                  "text": w.word.strip(), "p": round(float(w.probability), 3)}
                                 for w in (seg.words or []) if w.word.strip()]
                        out.segments.append({"id": seg_id, "start": round(float(seg.start) + offset, 3),
                                             "end": round(float(seg.end) + offset, 3), "text": seg.text.strip(),
                                             "words": words})
                        seg_id += 1
                        if on_progress:
                            on_progress(min(0.99, (offset + float(seg.end)) / total))
                    block = out.segments[before:]
                    filled = fill_speech_gaps(model, audio, block, offset, language=lang or info.language,
                                              is_cancelled=is_cancelled)
                    repeats = drop_repeats(block)
                    if filled or repeats:
                        out.segments[before:] = block
                        for i, s in enumerate(out.segments):
                            s["id"] = i
                        seg_id = len(out.segments)
                        log.info("transcrição: %d trecho(s) de fala que o Whisper pulou recuperados; %d repetição(ões) "
                                 "inventada(s) tirada(s)", filled, repeats)
                    mark_foreign_segments(model, audio, out.segments[before:], offset, lang or out.language)
                    if not language and not out.segments and len(out.segments) == before:
                        # bloco sem fala: o idioma "detectado" ali e chute (ingles, ~0,5, em cima de silencio) e
                        # nao pode valer para o resto; o proximo bloco com fala detecta de novo (TS-02)
                        out.language, out.language_probability, lang = "", 0.0, None
                    del audio
                    offset += length
                return out
            except Cancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if force_cpu or not _is_gpu_failure(exc):
                    raise
                log.warning("falha na GPU durante a transcrição; repetindo na CPU: %s", str(exc)[:300])
                unload_model()
        raise RuntimeError(f"Falha na transcrição: {last_exc}")
