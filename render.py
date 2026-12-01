import asyncio
import os
import random
import re
import subprocess
import sys

import edge_tts
import requests

VOICE = "ur-PK-AsadNeural"
RATE = "+5%"
FONT = "Noto Sans Arabic"
NUM_CLIPS = 6
MAX_MB = 80
QUERIES = [
    "galaxy", "nebula", "black hole", "earth from space", "mars", "solar flare",
    "moon", "saturn", "jupiter", "supernova", "international space station",
    "hubble", "stars", "comet", "aurora", "sun", "milky way", "webb telescope",
]


def run(args):
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        print("COMMAND FAILED:", " ".join(args)[:300])
        print(r.stderr[-2500:])
        sys.exit(1)
    return r.stdout


def read_script(path):
    raw = open(path, encoding="utf-8").read().strip()
    parts = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
    title = parts[0].split("\n")[0].strip()
    if len(parts) >= 3:
        tags = parts[-1]
        body = " ".join(parts[1:-1])
    else:
        tags = "#Shorts #space #universe"
        body = " ".join(parts[1:])
    return title, " ".join(body.split()), tags


async def make_voice(text, mp3_path):
    comm = edge_tts.Communicate(text, VOICE, rate=RATE, boundary="WordBoundary")
    cues = []
    with open(mp3_path, "wb") as f:
        async for ch in comm.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                start = ch["offset"] / 1e7
                end = (ch["offset"] + ch["duration"]) / 1e7
                cues.append((start, end, ch["text"]))
    return cues


def fmt(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def write_captions(cues, path, group=3):
    words = []
    for start, end, text in cues:
        ws = text.split()
        total = sum(len(w) for w in ws) or 1
        t = start
        for w in ws:
            d = (end - start) * len(w) / total
            words.append((t, t + d, w))
            t += d
    chunks = [words[i:i + group] for i in range(0, len(words), group)]
    with open(path, "w", encoding="utf-8") as f:
        for n, c in enumerate(chunks):
            end = chunks[n + 1][0][0] if n + 1 < len(chunks) else c[-1][1]
            f.write(f"{n + 1}\n{fmt(c[0][0])} --> {fmt(end)}\n{' '.join(w[2] for w in c)}\n\n")
    return len(chunks)


def size_mb(url):
    try:
        r = requests.head(url, allow_redirects=True, timeout=20)
        return int(r.headers.get("content-length", 0)) / 1e6
    except Exception:
        return 0


def nasa_clip(query, dest, used):
    r = requests.get("https://images-api.nasa.gov/search",
                     params={"q": query, "media_type": "video"}, timeout=30)
    r.raise_for_status()
    for item in r.json()["collection"]["items"][:20]:
        nid = item["data"][0]["nasa_id"]
        if nid in used:
            continue
        try:
            assets = requests.get(item["href"].replace("http://", "https://"), timeout=30).json()
        except Exception:
            continue
        mp4s = [a.replace("http://", "https://").replace(" ", "%20")
                for a in assets if a.lower().endswith(".mp4")]
        for tag in ("~orig", "~large", "~medium", "~small"):
            for a in mp4s:
                if tag in a and 0 < size_mb(a) <= MAX_MB:
                    with open(dest, "wb") as f:
                        f.write(requests.get(a, timeout=300).content)
                    used.add(nid)
                    return True
    return False


def main(script_path):
    name = os.path.splitext(os.path.basename(script_path))[0]
    os.makedirs("work", exist_ok=True)
    os.makedirs("out", exist_ok=True)

    title, body, tags = read_script(script_path)
    print("Title:", title)
    print("Words:", len(body.split()))

    mp3 = f"work/{name}.mp3"
    cues = asyncio.run(make_voice(body, mp3))
    dur = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "csv=p=0", mp3]).strip())
    print("Voice seconds:", round(dur, 1))

    have_captions = False
    if cues:
        n = write_captions(cues, "work/captions.srt")
        have_captions = n > 0
    print("Caption cues:", len(cues))

    rng = random.Random(name)
    queries = QUERIES[:]
    rng.shuffle(queries)
    used, clips = set(), []
    for q in queries:
        if len(clips) >= NUM_CLIPS:
            break
        dest = f"work/clip{len(clips) + 1}.mp4"
        try:
            if nasa_clip(q, dest, used):
                clips.append(dest)
                print("Clip", len(clips), q)
        except Exception as e:
            print("Clip search failed for", q, e)
    if len(clips) < 3:
        print("Not enough clips downloaded")
        sys.exit(1)

    seg = dur / len(clips)
    fc = ("[0:v]split[a][b];"
          "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:3,eq=brightness=-0.08[bg];"
          "[b]scale=1080:1920:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
          "[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,setsar=1,format=yuv420p[v]")
    segs = []
    for i, c in enumerate(clips):
        out = f"work/seg{i}.mp4"
        run(["ffmpeg", "-y", "-stream_loop", "-1", "-ss", "3", "-i", c, "-t", f"{seg:.3f}", "-an",
             "-filter_complex", fc, "-map", "[v]", "-c:v", "libx264", "-preset", "medium",
             "-crf", "18", out])
        segs.append(out)

    with open("work/list.txt", "w") as f:
        for s in segs:
            f.write(f"file '{os.path.basename(s)}'\n")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/list.txt", "-c", "copy",
         "work/joined.mp4"])

    final = f"out/{name}.mp4"
    cmd = ["ffmpeg", "-y", "-i", "work/joined.mp4", "-i", mp3]
    if have_captions:
        style = (f"FontName={FONT},FontSize=64,Bold=1,PrimaryColour=&H00FFFFFF,"
                 "OutlineColour=&H00000000,Outline=5,Alignment=2,MarginV=420")
        cmd += ["-vf", f"subtitles=work/captions.srt:original_size=1080x1920:force_style='{style}'"]
    cmd += ["-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", "-shortest", final]
    run(cmd)

    with open(f"out/{name}.title.txt", "w", encoding="utf-8") as f:
        f.write(title)
    with open(f"out/{name}.tags.txt", "w", encoding="utf-8") as f:
        f.write(tags)
    print("Done:", final)


if __name__ == "__main__":
    if len(sys.argv) < 2 or not sys.argv[1]:
        print("Usage: python render.py scripts/NAME.txt")
        sys.exit(1)
    main(sys.argv[1])
