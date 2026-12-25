import asyncio
import math
import os
import random
import re
import subprocess
import sys
import time
import traceback
import urllib.parse

import edge_tts
import requests

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter
except ImportError:
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "pillow", "numpy"], check=True)
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

VOICE_UR = "ur-PK-AsadNeural"
VOICE_EN = "en-US-AndrewNeural"
RATE = "+5%"
FONT_UR = "Noto Sans Arabic"
FONT_EN = "Noto Sans"
NUM_CLIPS = 6
MAX_MB = 80
FPS = 30
W, H = 1080, 1920
GEN_W, GEN_H = 1296, 2304
SW, SH = 1296, 2304
TRANS = 0.30
BS = chr(92)
RES = Image.Resampling.BICUBIC if hasattr(Image, "Resampling") else Image.BICUBIC
LANCZOS = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
SHARPEN = ImageFilter.UnsharpMask(radius=1.6, percent=65, threshold=2)
QUERIES = [
    "galaxy", "nebula", "black hole", "earth from space", "mars", "solar flare",
    "moon", "saturn", "jupiter", "supernova", "international space station",
    "hubble", "stars", "comet", "aurora", "sun", "milky way", "webb telescope",
]

STYLE = ("children's picture book illustration, clean flat vector art, smooth bold outlines, "
         "bright saturated colors, soft gradient space background, one clear subject in the center, "
         "simple uncluttered composition, crisp sharp details, cute friendly characters, "
         "no text, no letters, no words, no watermark")


def report_error(message):
    # Shows up as a GitHub annotation on the failed run, so the cause is easy to find.
    text = " ".join(str(message).split())[:900]
    text = text.replace("%", "%25").replace(chr(13), "%0D").replace(chr(10), "%0A")
    print("::error title=Video build failed::" + text)


def run(args):
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        print("COMMAND FAILED:", " ".join(args)[:300])
        print(r.stderr[-2500:])
        report_error("COMMAND FAILED: " + " ".join(args)[:200] + " | " + r.stderr[-500:])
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


async def make_voice(text, mp3_path, voice):
    comm = edge_tts.Communicate(text, voice, rate=RATE, boundary="WordBoundary")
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


def words_from_cues(cues):
    words = []
    for start, end, text in cues:
        ws = text.split()
        total = sum(len(w) for w in ws) or 1
        t = start
        for w in ws:
            d = (end - start) * len(w) / total
            words.append((t, t + d, w))
            t += d
    return words


def ass_time(t):
    t = max(t, 0)
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def write_ass(words, path, font, size, group=3):
    # Word-by-word captions: the spoken word pops bigger and turns yellow.
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {W}\n"
        f"PlayResY: {H}\n"
        "WrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,0,2,60,60,420,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    clean = []
    for s, e, w in words:
        w = w.replace("{", "").replace("}", "").replace(BS, "")
        if w:
            clean.append((s, e, w))
    chunks = [clean[i:i + group] for i in range(0, len(clean), group)]
    white = "{" + BS + "c&H00FFFFFF&}"
    pop = ("{" + BS + "c&H0000F0FF&" + BS + "fscx128" + BS + "fscy128" + BS +
           "t(0,110," + BS + "fscx100" + BS + "fscy100)}")
    lines = []
    for n, chunk in enumerate(chunks):
        next_start = chunks[n + 1][0][0] if n + 1 < len(chunks) else None
        for i, (s, e, w) in enumerate(chunk):
            if i + 1 < len(chunk):
                end = chunk[i + 1][0]
            elif next_start is not None:
                end = next_start
            else:
                end = e + 0.25
            if end <= s:
                end = s + 0.05
            parts = []
            for j, (_, _, x) in enumerate(chunk):
                parts.append((pop if j == i else white) + x)
            lines.append(f"Dialogue: 0,{ass_time(s)},{ass_time(end)},Default,,0,0,0,,{' '.join(parts)}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(lines) + "\n")
    return len(lines)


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
           f"?width={GEN_W}&height={GEN_H}&nologo=true&model=flux&seed={seed}")
    for attempt in range(3):
        try:
            r = requests.get(url, timeout=240)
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


def generate_images(scenes, rng):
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
    return images


def motion(i, frames):
    cy = "ih/2-(ih/zoom/2)"
    cx = "iw/2-(iw/zoom/2)"
    kind = i % 4
    if kind == 0:
        return "min(1+0.0009*on,1.22)", cx, cy
    if kind == 1:
        return "max(1.22-0.0009*on,1)", cx, cy
    if kind == 2:
        return "1.2", f"(iw-iw/zoom)*on/{frames}", cy
    return "1.2", f"(iw-iw/zoom)*(1-on/{frames})", cy


def zoom_segments(images, dur, rng):
    # Simple fallback look (slow zoom / pan on each picture).
    seg = dur / len(images)
    frames = int(seg * 30) + 2
    offset = rng.randint(0, 3)
    segs = []
    for i, img in enumerate(images):
        z, x, y = motion(i + offset, frames)
        vf = (f"scale=2160:3840,zoompan=z='{z}':x='{x}':y='{y}':"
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
        report_error("Not enough NASA clips downloaded")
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


def concat_segments(segs, out_path):
    with open("work/list.txt", "w") as f:
        for s in segs:
            f.write(f"file '{os.path.basename(s)}'\n")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", "work/list.txt", "-c", "copy", out_path])


def make_music(dur, path):
    # A soft, original ambient pad made from simple tones (no copyright issues).
    d = f"{dur + 1:.2f}"
    out_start = max(dur - 2, 0)
    cmd = ["ffmpeg", "-y"]
    for freq in (110, 164.81, 220, 329.63):
        cmd += ["-f", "lavfi", "-i", f"sine=frequency={freq}:duration={d}"]
    cmd += ["-filter_complex",
            "[0:a][1:a][2:a][3:a]amix=inputs=4:normalize=0,volume=0.9,"
            f"tremolo=f=0.2:d=0.5,lowpass=f=700,afade=t=in:d=2,afade=t=out:st={out_start:.2f}:d=2[m]",
            "-map", "[m]", path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("Music generation failed, continuing without music")
        print(r.stderr[-800:])
        return False
    return True


# ---------------------------------------------------------------- animation

def draw_cosmo(mouth, blink):
    # Cosmo, the mascot, drawn from simple shapes so he looks the same every time.
    S = 680
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    ol = (25, 25, 60, 255)
    # suit and shoulders
    d.rounded_rectangle((90, 540, 590, 760), radius=90, fill=(245, 245, 250, 255), outline=ol, width=12)
    d.rectangle((150, 610, 530, 650), fill=(255, 140, 40, 255))
    # helmet glass
    d.ellipse((60, 40, 620, 600), fill=(190, 225, 255, 255))
    # face
    d.ellipse((130, 110, 550, 530), fill=(228, 176, 130, 255), outline=ol, width=10)
    # hair
    d.pieslice((140, 100, 540, 340), 180, 360, fill=(60, 40, 35, 255), outline=ol, width=8)
    # eyes
    for cx in (265, 415):
        if blink:
            d.line((cx - 28, 305, cx + 28, 305), fill=ol, width=10)
        else:
            d.ellipse((cx - 26, 268, cx + 26, 340), fill=(40, 30, 40, 255))
            d.ellipse((cx - 9, 280, cx + 7, 296), fill=(255, 255, 255, 255))
    # cheeks
    d.ellipse((185, 355, 240, 398), fill=(240, 130, 130, 255))
    d.ellipse((440, 355, 495, 398), fill=(240, 130, 130, 255))
    # mouth
    cx, cy = 340, 430
    if mouth == 0:
        d.arc((cx - 48, cy - 34, cx + 48, cy + 28), 25, 155, fill=ol, width=9)
    else:
        h = 14 + mouth * 16
        w = 40 + mouth * 6
        d.ellipse((cx - w, cy - h // 2, cx + w, cy + h // 2), fill=(110, 25, 40, 255), outline=ol, width=7)
        if mouth >= 2:
            d.ellipse((cx - w // 2, cy + h // 8, cx + w // 2, cy + h // 2 - 4), fill=(235, 120, 130, 255))
    # helmet outline and glare
    d.ellipse((60, 40, 620, 600), outline=ol, width=14)
    d.arc((100, 80, 330, 310), 200, 262, fill=(255, 255, 255, 255), width=18)
    return im.resize((340, 340), LANCZOS)


def build_sprites():
    sprites = {}
    for mouth in range(5):
        for blink in (False, True):
            sprites[(mouth, blink)] = draw_cosmo(mouth, blink)
    return sprites


def audio_levels(mp3, n_frames):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", mp3, "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         capture_output=True).stdout
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    spf = 16000.0 / FPS
    rms = np.zeros(n_frames, dtype=np.float32)
    for i in range(n_frames):
        seg = a[int(i * spf):int((i + 1) * spf)]
        if len(seg) > 0:
            rms[i] = math.sqrt(float(np.mean(seg * seg)))
    ref = float(np.percentile(rms, 95)) + 1e-6
    env = np.clip(rms / ref, 0, 1.3)
    env = np.convolve(env, np.ones(3) / 3.0, mode="same")
    levels = np.where(env < 0.12, 0, np.clip((env * 4).astype(int) + 1, 1, 4))
    return levels.astype(int)


def prep_image(path):
    im = Image.open(path).convert("RGB")
    iw, ih = im.size
    target = SW / SH
    if iw / ih > target:
        new_w = int(ih * target)
        x = (iw - new_w) // 2
        im = im.crop((x, 0, x + new_w, ih))
    else:
        new_h = int(iw / target)
        y = (ih - new_h) // 2
        im = im.crop((0, y, iw, y + new_h))
    if im.size != (SW, SH):
        im = im.resize((SW, SH), RES)
    return im


def shot_params(kind, rng):
    if kind == 0:
        return (1.0, 1.22, 0.5, 0.5, rng.uniform(0.42, 0.58), rng.uniform(0.42, 0.58))
    if kind == 1:
        return (1.2, 1.2, 0.35, 0.5, 0.65, 0.5)
    if kind == 2:
        return (1.25, 1.0, rng.uniform(0.42, 0.58), 0.5, 0.5, 0.5)
    if kind == 3:
        return (1.2, 1.2, 0.65, 0.5, 0.35, 0.5)
    return (1.18, 1.18, 0.5, 0.38, 0.5, 0.62)


def sparkle(draw, x, y, r, color):
    q = r * 0.25
    draw.polygon([(x, y - r), (x + q, y - q), (x + r, y), (x + q, y + q),
                  (x, y + r), (x - q, y + q), (x - r, y), (x - q, y - q)], fill=color)


def animate(images, dur, mp3, rng, out_path):
    n_frames = int(dur * FPS) + 1
    cache = {}

    def src(path):
        if path not in cache:
            cache[path] = prep_image(path)
        return cache[path]

    n_shots = len(images) * 2
    step = dur / n_shots
    shots = []
    for i, path in enumerate(images):
        for part in range(2):
            kind = rng.choice([0, 2]) if part == 0 else rng.choice([1, 3, 4])
            k = len(shots)
            length = step + TRANS if k < n_shots - 1 else step + 0.5
            shots.append({"img": src(path), "start": k * step, "length": length,
                          "p": shot_params(kind, rng)})
    cycle = ["push_left", "push_up", "fade"]
    trans = [None]
    changes = 0
    for k in range(1, n_shots):
        if k % 2 == 1:
            trans.append("fade")
        else:
            trans.append(cycle[changes % 3])
            changes += 1

    def shot_frame(k, t):
        s = shots[k]
        u = (t - s["start"]) / s["length"]
        u = min(max(u, 0.0), 1.0)
        z0, z1, cx0, cy0, cx1, cy1 = s["p"]
        z = z0 + (z1 - z0) * u
        cx = (cx0 + (cx1 - cx0) * u) * SW
        cy = (cy0 + (cy1 - cy0) * u) * SH
        w = SW / z
        h = SH / z
        x0 = min(max(cx - w / 2, 0), SW - w)
        y0 = min(max(cy - h / 2, 0), SH - h)
        return s["img"].resize((W, H), RES, box=(x0, y0, x0 + w, y0 + h))

    stars = []
    for _ in range(45):
        stars.append((rng.uniform(0, W), rng.uniform(0, H), rng.uniform(5, 11),
                      rng.uniform(0, 6.28), rng.uniform(1.5, 4.0), rng.uniform(8, 30)))
    comets = []
    for c in range(int(dur / 5.5) + 1):
        comets.append((2.0 + c * 5.5 + rng.uniform(-0.5, 0.5), rng.uniform(500, 1080), rng.uniform(100, 500)))

    sprites = build_sprites()
    levels = audio_levels(mp3, n_frames)

    log = open("work/ffmpeg_anim.log", "w")
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264",
         "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", out_path],
        stdin=subprocess.PIPE, stderr=log)
    try:
        for f in range(n_frames):
            t = f / FPS
            k = min(int(t / step), n_shots - 1)
            cur = shot_frame(k, t)
            if k > 0 and t < shots[k]["start"] + TRANS:
                a = (t - shots[k]["start"]) / TRANS
                a = min(max(a, 0.0), 1.0)
                a = a * a * (3 - 2 * a)
                prev = shot_frame(k - 1, t)
                tr = trans[k]
                if tr == "push_left":
                    frame = Image.new("RGB", (W, H))
                    off = int(a * W)
                    frame.paste(prev, (-off, 0))
                    frame.paste(cur, (W - off, 0))
                elif tr == "push_up":
                    frame = Image.new("RGB", (W, H))
                    off = int(a * H)
                    frame.paste(prev, (0, -off))
                    frame.paste(cur, (0, H - off))
                else:
                    frame = Image.blend(prev, cur, a)
            else:
                frame = cur

            # gentle sharpening so the cartoon edges look crisp
            frame = frame.filter(SHARPEN)

            draw = ImageDraw.Draw(frame)
            # twinkling stars
            for (sx, sy, sr, ph, sp, drift) in stars:
                tw = 0.5 + 0.5 * math.sin(t * sp + ph)
                if tw > 0.25:
                    sparkle(draw, sx, (sy - t * drift) % H, sr * tw, (255, 246, 205))
            # comets
            for (cs, cx0, cy0) in comets:
                p = (t - cs) / 1.1
                if 0 <= p <= 1.1:
                    for i in range(24):
                        q = p - i * 0.012
                        if q < 0:
                            break
                        px = cx0 - 1500 * q
                        py = cy0 + 820 * q
                        r = 15 * (1 - i / 24.0) + 2
                        col = (255 - i * 6, 255 - i * 4, 255)
                        draw.ellipse((px - r, py - r, px + r, py + r), fill=col)
            # Cosmo talks along with the voice
            lvl = int(levels[f])
            blink = (t % 3.4) < 0.13
            sprite = sprites[(lvl, blink)]
            bx = int(36 + 6 * math.sin(t * 2.3))
            by = int(1000 + 10 * math.sin(t * 5.0))
            frame.paste(sprite, (bx, by), sprite)

            proc.stdin.write(frame.tobytes())
    finally:
        proc.stdin.close()
    code = proc.wait()
    log.close()
    if code != 0:
        raise RuntimeError("ffmpeg failed: " + open("work/ffmpeg_anim.log").read()[-1500:])
    print("Animated video frames:", n_frames)


def main(script_path):
    name = os.path.splitext(os.path.basename(script_path))[0]
    os.makedirs("work", exist_ok=True)
    os.makedirs("out", exist_ok=True)

    title, body, tags, scenes = read_script(script_path)
    print("Title:", title)
    print("Words:", len(body.split()))
    print("Scene prompts:", len(scenes))

    # English by default; Urdu script in the text switches to the Urdu voice and font.
    is_urdu = any(0x0600 <= ord(c) <= 0x06FF for c in body)
    if is_urdu:
        voice, font, size = VOICE_UR, FONT_UR, 78
    else:
        voice, font, size = VOICE_EN, FONT_EN, 84
    print("Language:", "Urdu" if is_urdu else "English", "| voice:", voice)

    mp3 = f"work/{name}.mp3"
    cues = None
    last_error = None
    for attempt in range(1, 4):
        try:
            cues = asyncio.run(make_voice(body, mp3, voice))
            break
        except Exception as e:
            last_error = e
            print("Voice attempt", attempt, "failed:", repr(e))
            time.sleep(10)
    if cues is None:
        report_error("Voice step failed: " + repr(last_error))
        sys.exit(1)
    dur = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                     "-of", "csv=p=0", mp3]).strip())
    print("Voice seconds:", round(dur, 1))

    have_captions = False
    words = words_from_cues(cues) if cues else []
    if words:
        n = write_ass(words, "work/captions.ass", font, size)
        have_captions = n > 0
    print("Caption cues:", len(cues))

    rng = random.Random(name)
    joined = "work/joined.mp4"
    done = False
    if scenes:
        images = generate_images(scenes, rng)
        if images:
            try:
                animate(images, dur, mp3, rng, joined)
                done = True
            except Exception as e:
                print("Animation renderer failed, using simple zoom look:", repr(e))
                traceback.print_exc()
                concat_segments(zoom_segments(images, dur, rng), joined)
                done = True
        else:
            print("Cartoon images failed, falling back to NASA footage")
    if not done:
        concat_segments(nasa_segments(dur, rng), joined)

    music = "work/music.wav"
    have_music = make_music(dur, music)

    final = f"out/{name}.mp4"
    cmd = ["ffmpeg", "-y", "-i", joined, "-i", mp3]
    if have_music:
        cmd += ["-i", music]

    if have_captions:
        video_chain = "[0:v]subtitles=work/captions.ass[vv]"
    else:
        video_chain = "[0:v]null[vv]"

    if have_music:
        audio_chain = ("[1:a]volume=1.0[va];[2:a]volume=0.14[ma];"
                       "[va][ma]amix=inputs=2:duration=first:normalize=0[aa]")
    else:
        audio_chain = "[1:a]anull[aa]"

    cmd += ["-filter_complex", video_chain + ";" + audio_chain,
            "-map", "[vv]", "-map", "[aa]", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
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
    try:
        main(sys.argv[1])
    except SystemExit:
        raise
    except Exception as e:
        traceback.print_exc()
        report_error(type(e).__name__ + ": " + str(e))
        sys.exit(1)
