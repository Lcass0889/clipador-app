"""
Turn times.npy/rms_db.npy (from extract_audio_energy.py) into a shortlist of
candidate highlight windows via rolling z-score + peak-picking.

Usage:
    python score_energy.py --dir <dir with times.npy/rms_db.npy> --out candidates.json

This is a SHORTLIST for human/LLM review, not a final answer — see SKILL.md
for why pure loudness scoring produces both false positives (fast calm
narration) and a cold-start bias in the first ~5 minutes.
"""
import argparse
import json

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks

FPS = 4.0  # frames per second given 0.25s hop in extract_audio_energy.py


def fmt(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".")
    ap.add_argument("--out", default="candidates.json")
    ap.add_argument("--baseline-minutes", type=float, default=5.0)
    ap.add_argument("--min-separation-s", type=float, default=90.0)
    ap.add_argument("--height", type=float, default=1.3)
    ap.add_argument("--prominence", type=float, default=0.4)
    args = ap.parse_args()

    times = np.load(f"{args.dir}/times.npy")
    rms_db = np.load(f"{args.dir}/rms_db.npy")

    # 1. light smoothing (~2s) to catch sustained loudness, not single pops
    smooth = uniform_filter1d(rms_db, size=int(2 * FPS), mode="nearest")

    # 2. long rolling baseline mean/std, adapts to the stream's overall
    #    loudness drifting over time
    win = int(args.baseline_minutes * 60 * FPS)
    mean_long = uniform_filter1d(smooth, size=win, mode="nearest")
    mean_sq_long = uniform_filter1d(smooth ** 2, size=win, mode="nearest")
    std_long = np.sqrt(np.maximum(mean_sq_long - mean_long ** 2, 1e-6))
    z = (smooth - mean_long) / std_long

    # NOTE: z-scores in the first ~baseline-minutes are unreliable (cold start
    # — too few samples for a fair local baseline). Treat early spikes with
    # extra skepticism, or drop candidates whose peak_time < baseline window.

    distance = int(args.min_separation_s * FPS)
    peaks, props = find_peaks(z, height=args.height, distance=distance,
                               prominence=args.prominence)
    heights = props["peak_heights"]
    order = np.argsort(-heights)
    peaks, heights = peaks[order], heights[order]

    candidates = []
    used_mask = np.zeros(len(z), dtype=bool)
    lo_thresh = 0.5

    for p, h in zip(peaks, heights):
        if used_mask[p]:
            continue
        i = p
        while i > 0 and z[i] > lo_thresh and (p - i) < int(90 * FPS):
            i -= 1
        j = p
        while j < len(z) - 1 and z[j] > lo_thresh and (j - p) < int(120 * FPS):
            j += 1
        start_t = max(0, times[i] - 12)
        end_t = times[j] + 15
        dur = end_t - start_t
        if dur < 25:
            end_t, dur = start_t + 25, 25
        if dur > 180:
            end_t, dur = start_t + 180, 180
        candidates.append({
            "peak_time": float(times[p]),
            "start": float(start_t),
            "end": float(end_t),
            "duration": float(dur),
            "score": float(h),
        })
        used_mask[max(0, i - distance):min(len(z), j + distance)] = True

    candidates.sort(key=lambda c: -c["score"])
    for c in candidates:
        c["start_fmt"] = fmt(c["start"])
        c["end_fmt"] = fmt(c["end"])

    print(f"total candidates found: {len(candidates)}")
    cum = 0
    for c in candidates[:40]:
        cum += c["duration"]
        print(f"score={c['score']:.2f}  {c['start_fmt']} - {c['end_fmt']}  "
              f"({c['duration']:.0f}s)  cum={cum / 60:.1f}min")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(candidates, f, ensure_ascii=False, indent=2)
    print("saved", args.out, "total:", len(candidates))


if __name__ == "__main__":
    main()
