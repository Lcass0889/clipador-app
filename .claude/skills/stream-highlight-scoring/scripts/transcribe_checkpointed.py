"""
Full-length Chinese transcription with faster-whisper, chunked and
checkpointed so a multi-hour job survives interruptions.

Usage:
    python transcribe_checkpointed.py <video_file> [model_size] [device]
    python transcribe_checkpointed.py recording.mp4 large-v3-turbo cuda

Writes transcript.jsonl (one JSON line per 10-minute chunk: chunk_idx, start,
end, segments). Re-running the script skips any chunk_idx already present in
transcript.jsonl, so an interrupted run resumes instead of restarting.

After this finishes, run merge_transcript.py to flatten the JSONL into a
single readable text file.
"""
import sys, os, glob, sysconfig, subprocess, json, shutil


def _add_nvidia_dll_dirs():
    """See transcribe_clip.py for why both add_dll_directory AND PATH are
    needed on Windows + CUDA."""
    if os.name != "nt":
        return
    site_packages = sysconfig.get_paths()["purelib"]
    bin_dirs = glob.glob(os.path.join(site_packages, "nvidia", "*", "bin"))
    if not bin_dirs:
        print("WARNING: no nvidia\\*\\bin dirs found")
        return
    for d in bin_dirs:
        os.add_dll_directory(d)
    os.environ["PATH"] = os.pathsep.join(bin_dirs) + os.pathsep + os.environ.get("PATH", "")
    print("added DLL search paths:", bin_dirs)


_add_nvidia_dll_dirs()
from faster_whisper import WhisperModel

SRC = sys.argv[1] if len(sys.argv) > 1 else "recording.mp4"
MODEL_SIZE = sys.argv[2] if len(sys.argv) > 2 else "large-v3-turbo"
DEVICE = sys.argv[3] if len(sys.argv) > 3 else "cuda"
COMPUTE_TYPE = "float16" if DEVICE == "cuda" else "int8"
CHUNK_SECONDS = 600  # 10 min per chunk: caps rework on interruption to 10 min
PROGRESS_FILE = "transcript.jsonl"
TMP_DIR = "transcript_tmp"

# edit this to match your actual content — see SKILL.md
INITIAL_PROMPT = (
    "以下是一段中文直播录音的转写，可能涉及专有名词、俚语和口头禅。"
)


def get_duration(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path
    ])
    return float(out.strip())


def load_done_chunks():
    done = set()
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    done.add(json.loads(line)["chunk_idx"])
                except Exception:
                    pass
    return done


def append_result(chunk_idx, start, end, segments):
    with open(PROGRESS_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "chunk_idx": chunk_idx, "start": start, "end": end, "segments": segments,
        }, ensure_ascii=False) + "\n")


def fmt(t):
    h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def main():
    os.makedirs(TMP_DIR, exist_ok=True)
    duration = get_duration(SRC)
    n_chunks = int(duration // CHUNK_SECONDS) + 1
    print(f"total duration {fmt(duration)} ({duration:.0f}s), {n_chunks} chunks of {CHUNK_SECONDS}s")

    done = load_done_chunks()
    if done:
        print(f"resuming: {len(done)} chunks already done, skipping: {sorted(done)}")

    print(f"loading model {MODEL_SIZE} ({DEVICE}/{COMPUTE_TYPE})...")
    model = WhisperModel(MODEL_SIZE, device=DEVICE, compute_type=COMPUTE_TYPE)

    for i in range(n_chunks):
        if i in done:
            continue
        start = i * CHUNK_SECONDS
        end = min(start + CHUNK_SECONDS, duration)
        chunk_wav = os.path.join(TMP_DIR, f"chunk_{i:03d}.wav")

        print(f"\n[{i+1}/{n_chunks}] extracting audio {fmt(start)} - {fmt(end)} ...")
        subprocess.run([
            "ffmpeg", "-y", "-ss", str(start), "-t", str(end - start),
            "-i", SRC, "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", chunk_wav
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        print(f"[{i+1}/{n_chunks}] transcribing...")
        segments, info = model.transcribe(
            chunk_wav,
            language="zh",
            beam_size=8,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=400),
            initial_prompt=INITIAL_PROMPT,
            condition_on_previous_text=True,
        )

        seg_list = []
        for s in segments:
            abs_start, abs_end = start + s.start, start + s.end
            seg_list.append({"start": abs_start, "end": abs_end, "text": s.text})
            print(f"  [{fmt(abs_start)}] {s.text}")

        append_result(i, start, end, seg_list)
        os.remove(chunk_wav)
        print(f"[{i+1}/{n_chunks}] done, progress saved ({PROGRESS_FILE})")

    shutil.rmtree(TMP_DIR, ignore_errors=True)
    print("\nall done! results in", PROGRESS_FILE)
    print("run merge_transcript.py for a single readable text file.")


if __name__ == "__main__":
    main()
