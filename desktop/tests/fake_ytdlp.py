#!/usr/bin/env python3
"""yt-dlp de mentira, só para os testes: imita a saída e cria MP3 válidos de poucos segundos."""
import json
import os
import re
import sys

args = sys.argv[1:]


def write_mp3(path: str, title: str, artist: str, genre: str = "Samba", frames: int = 300) -> None:
    from mutagen.id3 import ID3, TCON, TIT2, TPE1

    os.makedirs(os.path.dirname(path), exist_ok=True)
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413  # MPEG1 Layer3 128 kbps 44.1 kHz = 417 bytes, ~26 ms
    with open(path, "wb") as fh:
        fh.write(frame * frames)
    tags = ID3()
    tags.add(TIT2(encoding=3, text=title))
    tags.add(TPE1(encoding=3, text=artist))
    tags.add(TCON(encoding=3, text=genre))
    tags.save(path)


if "--version" in args:
    print("2099.01.01")
    sys.exit(0)

if "-U" in args:
    print("yt-dlp is up to date (2099.01.01)")
    sys.exit(0)

url = args[-1]

if "--print" in args:
    formats = [args[i + 1] for i, a in enumerate(args) if a == "--print"]
    if "fail" in url:
        print("ERROR: [youtube] abc: Video unavailable", file=sys.stderr)
        sys.exit(1)
    chapters = None if "nochapters" in url else [
        {"start_time": 0, "title": "Artista A - Faixa Um", "end_time": 3},
        {"start_time": 3, "title": "Faixa Dois", "end_time": 6},
    ]
    for fmt in formats:
        if fmt == "%(title)s":
            print("Mix de Teste")
        elif fmt == "%(duration)s":
            print("8")
        elif fmt == "%(chapters)j":
            print(json.dumps(chapters))
    sys.exit(0)

if "fail" in url:
    print("ERROR: [youtube] abc: Video unavailable", file=sys.stderr)
    sys.exit(1)

templates = [args[i + 1] for i, a in enumerate(args) if a == "-o"]
out_dir = os.path.dirname(templates[0])
match = re.search(r"v=([A-Za-z0-9_-]+)", url)
vid = match.group(1) if match else "x"
name = f"Artista Teste - Musica {vid}"

print(f"[youtube] Extracting URL: {url}")
print(f"[download] Destination: {os.path.join(out_dir, name)}.webm")
for pct in ("10.0", "55.0", "100"):
    print(f"[download]  {pct}% of 3.00MiB at 1.00MiB/s")

if "-x" in args:
    mp3_path = os.path.join(out_dir, f"{name}.mp3")
    print(f"[ExtractAudio] Destination: {mp3_path}")
    write_mp3(mp3_path, f"Musica {vid}", "Artista Teste")

    if "--split-chapters" in args and "nochapters" not in url:
        chapter_tpl = next(t for t in templates if t.startswith("chapter:"))[len("chapter:"):]
        chapter_dir = os.path.dirname(chapter_tpl).replace("%(title).80s", "Mix de Teste")
        print("[SplitChapters] Splitting video by chapters; 2 chapters found")
        for number, title in ((1, "Artista A - Faixa Um"), (2, "Faixa Dois")):
            target = os.path.join(chapter_dir, f"{number:02d} - {title}.mp3")
            print(f"[SplitChapters] Chapter {number:03d}; Destination: {target}")
            write_mp3(target, "Mix de Teste", "Canal", frames=100)
else:
    mp4_path = os.path.join(out_dir, f"{name}.mp4")
    print(f'[Merger] Merging formats into "{mp4_path}"')
    os.makedirs(out_dir, exist_ok=True)
    with open(mp4_path, "wb") as fh:
        fh.write(b"\x00" * 2048)

sys.exit(0)
