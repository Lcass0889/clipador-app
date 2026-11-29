"""
Quick single-clip Chinese transcription test with faster-whisper. Use this to
sanity-check model size / device / INITIAL_PROMPT wording before committing to
a full multi-hour run with transcribe_checkpointed.py.

Usage:
    python transcribe_clip.py <clip.mp4> [model_size] [device]
    python transcribe_clip.py clip_01.mp4 large-v3-turbo cuda
"""
import sys, os, glob, sysconfig


def _add_nvidia_dll_dirs():
    """Windows + CUDA only: make sure ctranslate2 can find the pip-installed
    cuBLAS/cuDNN DLLs. nvidia-cublas-cu12 / nvidia-cudnn-cu12 put their DLLs
    under site-packages\\nvidia\\<pkg>\\bin\\ (not \\lib\\) on Windows.
    ctranslate2 loads them via plain LoadLibrary, which only searches PATH —
    it does NOT honor os.add_dll_directory()-registered search dirs. So both
    need to happen: register the directories AND prepend them to PATH."""
    if os.name != "nt":
        return
    site_packages = sysconfig.get_paths()["purelib"]
    bin_dirs = glob.glob(os.path.join(site_packages, "nvidia", "*", "bin"))
    if not bin_dirs:
        print("WARNING: no nvidia\\*\\bin dirs found — did you "
              "pip install nvidia-cublas-cu12 nvidia-cudnn-cu12 "
              "nvidia-cuda-runtime-cu12 nvidia-nvjitlink-cu12 ?")
        return
    for d in bin_dirs:
        os.add_dll_directory(d)
    os.environ["PATH"] = os.pathsep.join(bin_dirs) + os.pathsep + os.environ.get("PATH", "")
    print("added DLL search paths:", bin_dirs)


_add_nvidia_dll_dirs()
from faster_whisper import WhisperModel

path = sys.argv[1] if len(sys.argv) > 1 else "clip_01.mp4"
model_size = sys.argv[2] if len(sys.argv) > 2 else "large-v3-turbo"
device = sys.argv[3] if len(sys.argv) > 3 else "cuda"
compute_type = "float16" if device == "cuda" else "int8"

# Domain-vocabulary priming: edit this to match your actual content (proper
# nouns, faction/country/character names, slang/catchphrases). This measurably
# improves proper-noun transcription accuracy vs. no prompt at all.
INITIAL_PROMPT = (
    "以下是一段中文直播录音的转写，可能涉及专有名词、俚语和口头禅。"
)

print(f"loading model {model_size} ({device}/{compute_type})...")
model = WhisperModel(model_size, device=device, compute_type=compute_type)

print(f"transcribing {path} ...")
segments, info = model.transcribe(
    path,
    language="zh",
    beam_size=8,
    vad_filter=True,
    vad_parameters=dict(min_silence_duration_ms=400),
    initial_prompt=INITIAL_PROMPT,
    condition_on_previous_text=True,
)

print(f"detected language: {info.language} (confidence={info.language_probability:.2f})")
print("---- transcript ----")
for s in segments:
    print(f"[{s.start:6.1f}s - {s.end:6.1f}s] {s.text}")
