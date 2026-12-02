import asyncio
import os
import random
import re
import subprocess
import sys
import time
import urllib.parse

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

STYLE = ("flat 2D cartoon illustration, thick black outlines, bright vivid colors, "
         "simple friendly shapes, animated infographic style, space theme, "
         "no text, no letters, no words, no watermark")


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
    scenes = []
    kept = []
    for p in parts:
        if p.upper().startswith("SCENES:"):
            lines = p.split("\n")[1:]
            scenes = [l.strip(" -*\t") for l in lines if l.strip(" -*\t")]
        else:
            kept.append(p)
    parts = kept
    title = parts[0].split("\n")[0].strip()
    if len(parts) >= 3:
        tags = parts[-1]
        body = " ".join(parts[1:-1])
    else:
        tags = "#Shorts #space #universe"
        body = " ".join(parts[1:])
    return title, " ".join(body.split()), tags, scenes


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


def gen_image(prompt, dest, seed):
    q = urllib.parse.quote(f"{prompt}, {STYLE}")
    url = (f"https://image.pollinations.ai/prompt/{q}"
           f"?width=1080&height=1920&nologo=true&model=flux&seed={seed}")
    for attempt in range(3):
        try:
            r = requests.get(url, timeout=180)
            ctype = r.headers.get("content-type", "")
            if r.status_code == 200 and ctype.startswith("image") and len(r.content) > 20000:
                with open(dest, "wb") as f:
                    f.write(r.content)
                return True
            print("Image attempt", attempt + 1, "status", r.status_code, ctype)
        except Exception as e:
            print("Image attempt", attempt + 1, "error", e)
        time.sleep(12)
    return False


def cartoon_segments(scenes, dur, rng):
    images = []
    for i, prompt in enumerate(scenes[:NUM_CLIPS]):
        dest = f"work/img{i + 1}.jpg"
        if gen_image(prompt, dest, rng.randint(1, 999999)):
            images.append(dest)
            print("Image", len(images), "ok")
        elif images:
            images.append(images[-1])
            print("Image failed, reusing previous")
        time.sleep(3)
    if len(images) < 3:
        return None
    seg = dur / len(images)
    frames = int(seg * 30) + 2
    segs = []
    for i, img in enumerate(images):
        if i % 2 == 0:
            z = "min(1+0.0009*on,1.22)"
        else:
            z = "max(1.22-0.0009*on,1)"
        vf = (f"scale=2160:3840,zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
              f"d={frames}:s=1080x1920:fps=30,format=yuv420p")
        out = f"work/seg{i}.mp4"
        run(["ffmpeg", "-y", "-i", img, "-vf", vf, "-t", f"{seg:.3f}", "-an",
             "-c:v", "libx264", "-preset", "medium", "-crf", "18", out])
        segs.append(out)
    return segs


def nasa_segments(dur, rng):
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
    return segs


def main(script_path):
    name = os.path.splitext(os.path.basename(script_path))[0]
    os.makedirs("work", exist_ok=True)
    os.makedirs("out", exist_ok=True)

    title, body, tags, scenes = read_script(script_path)
    print("Title:", title)
    print("Words:", len(body.split()))
    print("Scene prompts:", len(scenes))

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
    segs = None
    if scenes:
        segs = cartoon_segments(scenes, dur, rng)
        if segs is None:
            print("Cartoon images failed, falling back to NASA footage")
    if segs is None:
        segs = nasa_segments(dur, rng)

    with open("work/list.txt", "w") as f:
        for s in segs:
            f.write(f"file '{os.path.basename(s)}'\n")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/list.txt", "-c", "copy",
         "work/joined.mp4"])

    final = f"out/{name}.mp4"
    cmd = ["ffmpeg", "-y", "-i", "work/joined.mp4", "-i", mp3]
    if have_captions:
        style = (f"FontName={FONT},FontSize=70,Bold=1,PrimaryColour=&H0000F0FF,"
                 "OutlineColour=&H00000000,Outline=6,Alignment=2,MarginV=420")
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
