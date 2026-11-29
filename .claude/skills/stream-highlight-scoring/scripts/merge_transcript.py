"""
Flatten transcript.jsonl (from transcribe_checkpointed.py) into a single
readable transcript_full.txt with `[HH:MM:SS] text` lines, sorted by chunk.

Usage:
    python merge_transcript.py
"""
import json


def fmt(t):
    h = int(t // 3600); m = int((t % 3600) // 60); s = int(t % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


records = []
with open("transcript.jsonl", "r", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line:
            records.append(json.loads(line))

records.sort(key=lambda r: r["chunk_idx"])

with open("transcript_full.txt", "w", encoding="utf-8") as out:
    for rec in records:
        for s in rec["segments"]:
            out.write(f"[{fmt(s['start'])}] {s['text']}\n")

print(f"wrote transcript_full.txt, {len(records)} chunks")
