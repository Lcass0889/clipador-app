"""
Score chat/danmaku activity for highlight candidates, mirroring the audio
energy z-score approach in score_energy.py so the two signals combine cleanly.

There's no universal chat-log format across platforms, so this script expects
an already-normalized input:

    normalized_chat.json = [
        {"t": 123.4, "text": "哈哈哈哈"},
        {"t": 124.1, "text": "666"},
        ...
    ]

Write a small one-off converter for whatever raw export the user has
(Bilibili XML, Douyu/Twitch JSON dumps, etc.) into this shape first — don't
assume a schema, ask to see a sample of the real file.

Usage:
    python score_chat.py --chat normalized_chat.json --out chat_candidates.json
"""
import argparse
import json
import re

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks

# reaction keywords get an extra weight bump — tune this list per-community/platform
REACTION_KEYWORDS = [
    "哈哈", "233", "666", "草", "笑死", "绝了", "牛", "泪目", "awesome", "lol", "lmao", "rofl",
]

BIN_SECONDS = 5.0


def fmt(t):
    t = max(0, t)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chat", required=True, help="normalized_chat.json path")
    ap.add_argument("--out", default="chat_candidates.json")
    ap.add_argument("--baseline-minutes", type=float, default=5.0)
    ap.add_argument("--lag-correction-s", type=float, default=8.0,
                     help="shift candidate windows this many seconds EARLIER "
                          "than the raw chat spike, to compensate for viewer "
                          "reaction lag (stream delay + reading/typing time)")
    ap.add_argument("--height", type=float, default=1.5)
    ap.add_argument("--min-separation-s", type=float, default=60.0)
    args = ap.parse_args()

    messages = json.load(open(args.chat, encoding="utf-8"))
    if not messages:
        print("no messages, aborting")
        return

    max_t = max(m["t"] for m in messages)
    n_bins = int(max_t // BIN_SECONDS) + 1
    rate = np.zeros(n_bins)
    weighted = np.zeros(n_bins)

    kw_pattern = re.compile("|".join(re.escape(k) for k in REACTION_KEYWORDS))
    for m in messages:
        b = int(m["t"] // BIN_SECONDS)
        rate[b] += 1
        if kw_pattern.search(m.get("text", "")):
            weighted[b] += 2  # reaction-keyword messages count double

    signal = rate + weighted
    times = np.arange(n_bins) * BIN_SECONDS
    fps = 1.0 / BIN_SECONDS

    smooth = uniform_filter1d(signal, size=max(1, int(10 * fps)), mode="nearest")
    win = int(args.baseline_minutes * 60 * fps)
    mean_long = uniform_filter1d(smooth, size=win, mode="nearest")
    mean_sq_long = uniform_filter1d(smooth ** 2, size=win, mode="nearest")
    std_long = np.sqrt(np.maximum(mean_sq_long - mean_long ** 2, 1e-6))
    z = (smooth - mean_long) / std_long
    # cold-start caveat: same as audio scoring — treat the first
    # `baseline_minutes` of z-scores with skepticism, too few samples for a
    # fair local baseline

    distance = int(args.min_separation_s * fps)
    peaks, props = find_peaks(z, height=args.height, distance=distance)
    heights = props["peak_heights"]
    order = np.argsort(-heights)
    peaks, heights = peaks[order], heights[order]

    candidates = []
    for p, h in zip(peaks, heights):
        peak_t = times[p]
        # shift window earlier to compensate for chat lag
        center = peak_t - args.lag_correction_s
        start_t = max(0, center - 15)
        end_t = center + 15
        candidates.append({
            "peak_time_raw_chat": float(peak_t),
            "start": float(start_t),
            "end": float(end_t),
            "start_fmt": fmt(start_t),
            "end_fmt": fmt(end_t),
            "score": float(h),
        })

    candidates.sort(key=lambda c: -c["score"])
    print(f"total chat candidates: {len(candidates)}")
    for c in candidates[:40]:
        print(f"score={c['score']:.2f}  {c['start_fmt']} - {c['end_fmt']}  "
              f"(raw chat peak was at {fmt(c['peak_time_raw_chat'])}, shifted back {args.lag_correction_s:.0f}s)")

    json.dump(candidates, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("saved", args.out)


if __name__ == "__main__":
    main()
