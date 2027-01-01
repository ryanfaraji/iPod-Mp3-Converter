"""YouTube link -> iPod-ready MP3. Run it, then use the page it opens."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import imageio_ffmpeg
import yt_dlp

PORT = 8765
HERE = Path(__file__).resolve().parent
OUT_DIR = Path.home() / "Music" / "iPod MP3s"  # used until a folder is chosen
SETTINGS = HERE / "settings.json"
BITRATES = {"128", "192", "256", "320"}
MAX_BODY = 64 * 1024

# Files dropped in these folders are imported by Apple Music / iTunes.
AUTO_ADD_DIRS = [
    Path.home() / "Music/Music/Media.localized/Automatically Add to Music.localized",
    Path.home() / "Music/Music/Media/Automatically Add to Music.localized",
    Path.home() / "Music/iTunes/iTunes Media/Automatically Add to Music.localized",
    Path.home() / "Music/iTunes/iTunes Media/Automatically Add to iTunes.localized",
    Path.home() / "Music/iTunes/iTunes Media/Automatically Add to iTunes",
]

# Runs in its own process because tkinter windows must live on a main thread.
PICKER = """
import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk()
root.withdraw()
root.attributes("-topmost", True)
path = filedialog.askdirectory(parent=root, initialdir=sys.argv[1],
                               title="Choose where to save songs")
sys.stdout.buffer.write((path or "").encode("utf-8"))
"""

jobs = {}
picker_lock = threading.Lock()


def save_dir():
    """The folder the user last picked, or the default if it's gone."""
    try:
        folder = Path(json.loads(SETTINGS.read_text("utf-8"))["folder"])
        if folder.is_dir():
            return folder
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return OUT_DIR


def choose_dir():
    """Show the system folder picker. Cancelling keeps the current folder."""
    if not picker_lock.acquire(blocking=False):
        raise ValueError("The folder window is already open. Check behind your browser.")
    try:
        current = save_dir()
        start = current if current.is_dir() else Path.home()
        result = subprocess.run([sys.executable, "-c", PICKER, str(start)],
                                capture_output=True)
        if result.returncode:
            raise RuntimeError("Couldn't open the folder window.")
        picked = result.stdout.decode("utf-8")
        if picked:
            SETTINGS.write_text(json.dumps({"folder": str(Path(picked))}), "utf-8")
        return save_dir()
    finally:
        picker_lock.release()


def auto_add_dir():
    return next((d for d in AUTO_ADD_DIRS if d.is_dir()), None)


def video_url(text):
    """Return a clean single-video URL, or raise ValueError."""
    text = text.strip()
    if "://" not in text:
        text = "https://" + text
    u = urlparse(text)
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    vid = ""
    if host == "youtu.be" and parts:
        vid = parts[0]
    elif host == "youtube.com" or host.endswith(".youtube.com"):
        if parts[:1] == ["watch"]:
            vid = parse_qs(u.query).get("v", [""])[0]
        elif len(parts) > 1 and parts[0] in ("shorts", "live", "embed"):
            vid = parts[1]
    if not re.fullmatch(r"[\w-]{11}", vid, re.ASCII):
        raise ValueError("That doesn't look like a link to a YouTube video.")
    return "https://www.youtube.com/watch?v=" + vid


def ydl_options(**extra):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "ffmpeg_location": imageio_ffmpeg.get_ffmpeg_exe(),
    }
    # YouTube support needs a JavaScript runtime; pip puts deno beside python.
    deno = shutil.which("deno", path=str(Path(sys.executable).parent))
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}
    return {**opts, **extra}


def guess_tags(info):
    """Work out title and artist, splitting 'Artist - Title (Official Video)'."""
    title = info.get("track") or info.get("title") or "Untitled"
    artist = info.get("artist") or ""
    if not info.get("track"):
        title = re.sub(
            r"\s*[\(\[][^)\]]*\b(official|lyrics?|audio|video|visuali[sz]er|hd|hq|4k)\b[^)\]]*[\)\]]",
            "", title, flags=re.I).strip() or title
        left, dash, right = title.partition(" - ")
        if dash and left.strip() and right.strip():
            artist, title = artist or left.strip(), right.strip()
    if not artist:
        artist = re.sub(r" - Topic$", "", info.get("uploader") or "")
    return {"title": title, "artist": artist, "album": info.get("album") or ""}


def look_up(url):
    with yt_dlp.YoutubeDL(ydl_options(skip_download=True)) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("is_live"):
        raise ValueError("That's a live stream. Try again once it has ended.")
    return {"url": url, "duration": info.get("duration"),
            "thumbnail": info.get("thumbnail"), **guess_tags(info)}


def to_ipod_mp3(audio, cover, dest, tags, bitrate):
    """Constant-bitrate 44.1 kHz stereo, ID3v2.3, square baseline-JPEG cover."""
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error",
           "-nostdin", "-y", "-i", str(audio)]
    if cover:
        cmd += ["-i", str(cover), "-map", "0:a:0", "-map", "1:v:0",
                "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=600:600,format=yuvj420p",
                "-c:v", "mjpeg", "-q:v", "3", "-fps_mode", "passthrough",
                "-disposition:v", "attached_pic",
                "-metadata:s:v", "title=Album cover",
                "-metadata:s:v", "comment=Cover (front)"]
    else:
        cmd += ["-map", "0:a:0"]
    cmd += ["-c:a", "libmp3lame", "-b:a", bitrate + "k", "-ar", "44100", "-ac", "2",
            "-map_metadata", "-1", "-id3v2_version", "3", "-write_id3v1", "1"]
    for key, value in tags.items():
        if value:
            cmd += ["-metadata", f"{key}={value}"]
    result = subprocess.run(cmd + [str(dest)], capture_output=True, text=True,
                            errors="replace")
    if result.returncode:
        raise RuntimeError("Conversion failed: " + result.stderr.strip()[-300:])


def output_path(folder, tags):
    name = " - ".join(v for v in (tags["artist"], tags["title"]) if v)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    # Cut by bytes: file systems cap names at 255 bytes, not characters.
    name = name.encode()[:180].decode(errors="ignore").strip(". ") or "Untitled"
    path, n = folder / f"{name}.mp3", 2
    while path.exists():
        path, n = folder / f"{name} ({n}).mp3", n + 1
    return path


def friendly(error):
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(error))
    text = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*[\w-]+:\s*)?", "", text)
    return text.split("; please report")[0][:400] or "Something went wrong."


def convert(job, url, tags, bitrate, folder, add_to_library):
    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        # Only the audio counts; the cover image doesn't go through this hook.
        if d["status"] == "downloading" and total:
            job["percent"] = min(99, round(100 * d["downloaded_bytes"] / total))

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            opts = ydl_options(format="bestaudio/best", writethumbnail=True,
                               outtmpl={"default": str(tmp / "audio.%(ext)s"),
                                        "thumbnail": str(tmp / "cover.%(ext)s")},
                               progress_hooks=[hook])
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url)
            audio = next(tmp.glob("audio.*"))
            cover = next(tmp.glob("cover.*"), None)
            job.update(stage="Converting for iPod", percent=None)
            mp3 = tmp / "done.mp3"
            to_ipod_mp3(audio, cover, mp3, tags, bitrate)
            folder.mkdir(parents=True, exist_ok=True)
            dest = output_path(folder, tags)
            shutil.move(mp3, dest)
        library = auto_add_dir() if add_to_library else None
        if library:
            shutil.copy(dest, output_path(library, tags))
        job.update(state="done", file=str(dest), library=bool(library))
    except Exception as e:
        job.update(state="error", error=friendly(e))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def is_local(self):
        """Stop other websites from driving this server through the browser."""
        hosts = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Host") in hosts and (
            origin is None or origin in {"http://" + h for h in hosts})

    def do_GET(self):
        if not self.is_local():
            return self.reply({"error": "Forbidden"}, 403)
        if self.path == "/":
            return self.reply((HERE / "index.html").read_bytes(),
                              kind="text/html; charset=utf-8")
        if self.path == "/api/config":
            return self.reply({"folder": str(save_dir()), "library": bool(auto_add_dir())})
        job = jobs.get(self.path.removeprefix("/api/jobs/"))
        if job:
            return self.reply(job)
        self.reply({"error": "Not found"}, 404)

    def do_POST(self):
        if not self.is_local():
            return self.reply({"error": "Forbidden"}, 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError("Request too large.")
            data = json.loads(self.rfile.read(length))
            if self.path == "/api/folder":
                return self.reply({"folder": str(choose_dir())})
            url = video_url(str(data.get("url", "")))
            if self.path == "/api/lookup":
                return self.reply(look_up(url))
            if self.path == "/api/convert":
                tags = {k: str(data.get(k) or "").replace("\0", "").strip()[:200]
                        for k in ("title", "artist", "album")}
                if not tags["title"]:
                    raise ValueError("Give the song a title.")
                bitrate = str(data.get("bitrate"))
                if bitrate not in BITRATES:
                    raise ValueError("Pick a quality from the list.")
                job_id = uuid.uuid4().hex
                job = jobs[job_id] = {"state": "working", "stage": "Downloading",
                                      "percent": 0}
                threading.Thread(target=convert, daemon=True, args=(
                    job, url, tags, bitrate, save_dir(), bool(data.get("library")))).start()
                return self.reply({"job": job_id})
            self.reply({"error": "Not found"}, 404)
        except Exception as e:
            self.reply({"error": friendly(e)}, 400)


if __name__ == "__main__":
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        sys.exit(f"Port {PORT} is busy. Is the app already running? "
                 f"Try http://127.0.0.1:{PORT}")
    print(f"Open http://127.0.0.1:{PORT}  (Ctrl+C to quit)\nSongs go to {save_dir()}")
    webbrowser.open(f"http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
