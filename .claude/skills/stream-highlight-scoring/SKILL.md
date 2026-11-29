---
name: stream-highlight-scoring
description: >
  Turn a long (multi-hour) screen-recorded livestream (e.g. gaming streams) into
  a scored, transcribed timeline so an LLM can pick genuine highlight moments,
  instead of trusting a pure volume-spike heuristic. Covers audio extraction,
  rolling-baseline energy (z-score) scoring, checkpointed Chinese speech-to-text
  transcription (faster-whisper), and the editorial workflow for fusing the two
  signals into a reviewed highlight candidate list. Use this whenever the user
  wants to auto-detect highlights, funny moments, or key events in a long
  recording, wants Chinese subtitles/transcript from a video, or asks to
  "剪辑高光" / "找精彩片段" / "语音转文字" from a long stream recording.
---

> **Nota do Clipador (prevalece sobre o texto abaixo):** Os scripts vem configurados para chines (`language='zh'`, prompt em chines): para lives brasileiras, use portugues. Nao rode `pip install` (pacotes nvidia-*) nem baixe modelos sem o usuario pedir. Nao procure nem instale as skills irmas citadas (eu4-save-analysis, highlight-reel-builder). O SKILL.md original termina truncado na secao de OCR. Use como referencia de pontuacao (chat, energia do audio, vies do inicio da live); a implementacao do produto fica em `backend/clipador`.
> Origem: `changan1995/randomaiskills` @ `ea5a634`, auditada em 17/11/2026 (sem codigo malicioso).


# Livestream Highlight Detection: Audio Energy + Transcript + LLM Judgment

Sibling skill to `eu4-save-analysis` — same author's workflow for turning a raw
multi-hour stream recording into a curated highlight list. This is the "figure
out WHICH moments matter" half; the companion skill `highlight-reel-builder`
is the "cut those moments into a final video" half.

## Why not just threshold on loudness

A pure RMS/volume z-score spike is not a reliable highlight detector on its own.
Two failure modes we hit in practice:

1. **False positives**: fast, loud narration during calm moments (e.g. reading
   game-loading tips aloud) scores as "excited" even though nothing interesting
   happened. Loudness measures energy, not content.
2. **Cold-start bias**: a rolling mean/std baseline computed near the start of
   the array has too few samples to be a fair baseline, so the first ~5 minutes
   of any stream tend to produce spurious high z-scores.

The fix: treat the audio z-score as one weak signal, not a verdict. Fuse it with
the actual transcript text, and have an LLM (not a numeric threshold) read the
transcript in context and judge whether a moment is a genuine highlight —
quoting the exact lines that justify the pick. This also lets the LLM catch
highlights that are purely verbal (a good joke, a surprising game-mechanics
reveal) and would never show up as a volume spike at all.

## Workflow

### 1. Extract the audio energy signal

```bash
python scripts/extract_audio_energy.py <video_file> --out-dir ./audio_analysis
```

This extracts mono 16kHz audio via ffmpeg, computes RMS in 0.5s windows (0.25s
hop / 50% overlap), converts to dB, and saves `times.npy` + `rms_db.npy` (raw
arrays, reused by every later analysis step so you don't recompute).

For very long files, ffmpeg extraction itself can be slow/timeout-prone in a
sandboxed shell — extract in a few large chunks (e.g. quarters of the runtime)
rather than one single multi-hour call, then concatenate the numpy arrays.

### 2. Score it: rolling z-score with a long baseline

```bash
python scripts/score_energy.py --dir ./audio_analysis --out candidates.json
```

Method: light smoothing (~2s, `uniform_filter1d`) to catch sustained loudness
rather than single pops, then a **long rolling baseline** (5 min window) for
local mean/std so the score adapts to the stream's overall loudness over time
(a stream that gets generally louder/quieter over hours won't skew everything
after it). `z = (smoothed - rolling_mean) / rolling_std`. Peak-pick with
`scipy.signal.find_peaks` (min separation ~90s, prominence threshold) so
adjacent frames of the same spike don't produce duplicate candidates.

Treat this candidate list as a **shortlist to review**, not a final answer —
see the false-positive/cold-start caveats above. Always sanity-check the first
~5 minutes of output by hand.

### 3. Transcribe the audio to text (Chinese, checkpointed)

Uses `faster-whisper` (CTranslate2-based Whisper), chunked into ~10-minute
pieces with JSONL checkpointing so a multi-hour transcription job survives
interruptions and can resume without redoing finished chunks.

```bash
# one clip, quick test:
python scripts/transcribe_clip.py <clip.mp4> [model_size] [device]
# e.g. python scripts/transcribe_clip.py clip_01.mp4 large-v3-turbo cuda

# full stream, resumable, writes transcript.jsonl:
python scripts/transcribe_checkpointed.py <video_file> [model_size] [device]

# flatten transcript.jsonl into readable [HH:MM:SS] text lines:
python scripts/merge_transcript.py
```

`initial_prompt` primes the model with domain vocabulary (proper nouns, slang,
game/topic-specific terms) — edit the `INITIAL_PROMPT` constant in both
transcribe scripts to match the actual content (game names, country/faction
names, catchphrases the streamer uses, etc.). This measurably improves proper
noun accuracy over the default prompt-less transcription.

**Windows + CUDA gotcha** (only relevant if running locally on Windows with a
GPU, not in a Linux sandbox): `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
nvidia-cuda-runtime-cu12 nvidia-nvjitlink-cu12` puts the DLLs under
`site-packages\nvidia\<pkg>\bin\`, but `ctranslate2` loads them with a plain
`LoadLibrary` call, which only searches `PATH` — it ignores directories
registered via `os.add_dll_directory`. Both scripts include a
`_add_nvidia_dll_dirs()` helper that does the `add_dll_directory` call *and*
also prepends the same directories to `os.environ["PATH"]`; without the PATH
part you'll get a `cublas64_12.dll` "not found or cannot be loaded" error even
though the file is right there on disk. If you hit this, verify with:
```python
import ctypes; ctypes.WinDLL(r"...\nvidia\cublas\bin\cublas64_12.dll")
```
— if that succeeds standalone, it confirms the DLL is fine and the problem is
purely the search-path mechanism, not a missing Visual C++ Redistributable.

### 4. Fuse signals and make the editorial call

For each energy-score candidate AND for a full manual read-through of the
transcript (don't rely on the z-score list alone — some highlights are purely
verbal and never spike volume), read the transcript text around that timestamp
and decide: is this a genuine highlight, or just loud/fast narration?

Practical tips learned from doing this over a 3.5+ hour stream:
- **Quote the exact transcript lines back when proposing a clip** — this lets
  the creator (who remembers the stream) confirm or correct you fast, and
  catches transcription errors before they propagate into cut decisions.
- **Don't trust your first cut boundaries.** A common failure is cutting a
  clip that ends mid-sentence on an unfinished thought. If a clip's last line
  trails off ("just don't let that event trigger too early, that..." with no
  resolution), extend the end time to the next complete thought, don't cut at
  the volume spike itself.
- **Cross-check the creator's specific memories against the transcript
  directly** — when a user says "there's a bit where I said X", grep/read the
  actual transcript around where you think that is and quote it back verbatim
  before committing to timestamps. Don't guess from vibes.
- **Recurring bits/callbacks matter.** A joke repeated across a stream (a
  running gag) usually wants multiple clips, not just one — search the full
  transcript for repeated phrasing, don't stop after finding the first hit.
- **A whole beat can be missing from a first-pass cut.** If a candidate list
  only captured the tail end of a good story (e.g. only the punchline, not the
  setup), go back to the transcript and find where the setup actually starts.

### 5. Output: the "highlight file"

The output of this whole process is a plain ordered list of
`(name, start_timestamp, end_timestamp)` — see the companion skill
`highlight-reel-builder` for the exact format and how it gets turned into a
video. Keep names short and stable (e.g. `"04b"`) so re-running the cutting
script later can detect exactly which clips changed.

## Gotchas

- **Sandbox tool call timeouts**: cutting/extracting audio for many chunks in
  one parallel batch call can get killed mid-write by a hard timeout, silently
  corrupting output files ("moov atom not found" when ffprobe checks it
  later). Do heavy ffmpeg work in small sequential batches (2-4 at a time),
  and always validate each output file (`ffprobe -show_entries
  format=duration`) before trusting it.
- **Stale filesystem mounts**: if the recording/transcript files live in a
  folder that's separately synced/connected (not the sandbox's native
  filesystem), a shell process may see a stale cached snapshot of that folder
  even after the real folder has new files. If chunk/line counts read via
  shell stay frozen while the user insists more data exists, re-check via
  direct file-read tools instead of shell commands — don't assume the user is
  wrong.
- **Model downloads need real network access.** Whisper model weights come
  from huggingface.co; if you're operating in a sandboxed environment with a
  network allowlist that blocks huggingface.co/github.com, don't try to work
  around it — have the user run the transcription step locally where they
  have unrestricted internet, then hand you the resulting `transcript.jsonl`.


## Aligning game events to video time (date-OCR technique)

When the recording is of a game that shows an in-game date/clock on screen
(EU4, CK3, Stellaris...), external event data (e.g. exact war declaration /
peace dates from a save file — see sibling skill `eu4-save-analysis`) can be
mapped to video timestamps and become highlight anchors alongside the
audio/transcript signals. Workflow that worked well on a 2h49m EU4 stream:

1. Find the date's fixed screen region from one full frame (EU4 1080p Chinese
   localization: crop `185:42:1730:128`). Extract date-region crops every 60s
   with per-frame `-ss` seeks (batch ~8 in parallel; ~1s/frame).
2. **No OCR model needed**: tile the crops into labeled montage images
   (~35 rows each) and READ them