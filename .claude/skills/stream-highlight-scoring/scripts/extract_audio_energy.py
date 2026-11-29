"""
Extract windowed RMS/dB energy arrays from a (possibly very long) video's audio.

Usage:
    python extract_audio_energy.py <video_file> [--out-dir DIR] [--chunks N]

Saves <out-dir>/times.npy and <out-dir>/rms_db.npy (absolute-second timestamps
and matching dB values), which every later scoring/analysis step reuses so you
never have to re-extract audio.

For long recordings, extraction is done in N sequential chunks (default 4)
rather than one pass, so a single slow/timed-out ffmpeg call doesn't blow away
the whole job. Increase --chunks for longer files if a single chunk still
times out in your environment.
"""
import argparse
import os
import subprocess
import wave

import numpy as np

SR = 16000
WIN = int(0.5 * SR)   # 0.5s window
HOP = int(0.25 * SR)  # 0.25s hop (50% overlap)


def get_duration(path):
    out = subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", path
    ])
    return float(out.strip())


def extract_chunk_wav(src, start, dur, dst):
    subprocess.run([
        "ffmpeg", "-y", "-ss", str(start), "-t", str(dur), "-i", src,
        "-vn", "-ac", "1", "-ar", str(SR), "-f", "wav", dst
    ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def rms_db_for_wav(path):
    with wave.open(path, "rb") as wf:
        n = wf.getnframes()
        data = wf.readframes(n)
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
    n_frames = 1 + max(0, (len(samples) - WIN) // HOP)
    rms = np.empty(n_frames, dtype=np.float32)
    for i in range(n_frames):
        s = samples[i * HOP: i * HOP + WIN]
        rms[i] = np.sqrt(np.mean(s.astype(np.float64) ** 2) + 1e-6)
    return 20 * np.log10(rms + 1e-3), n_frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--chunks", type=int, default=4)
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    duration = get_duration(args.video)
    chunk_len = duration / args.chunks

    all_times, all_rms_db = [], []
    tmp_wav = os.path.join(args.out_dir, "_energy_tmp.wav")

    for ci in range(args.chunks):
        start = ci * chunk_len
        dur = min(chunk_len, duration - start)
        print(f"chunk {ci}: extracting {start:.0f}s - {start + dur:.0f}s ...")
        extract_chunk_wav(args.video, start, dur, tmp_wav)
        rms_db, n_frames = rms_db_for_wav(tmp_wav)
        times = start + np.arange(n_frames) * (HOP / SR)
        all_times.append(times)
        all_rms_db.append(rms_db)
        print(f"  {n_frames} frames")

    os.remove(tmp_wav)

    times = np.concatenate(all_times)
    rms_db = np.concatenate(all_rms_db)
    print("total frames:", len(times), "duration covered:", times[-1])

    np.save(os.path.join(args.out_dir, "times.npy"), times)
    np.save(os.path.join(args.out_dir, "rms_db.npy"), rms_db)
    print("saved times.npy / rms_db.npy in", args.out_dir)


if __name__ == "__main__":
    main()
