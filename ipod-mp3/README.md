# YouTube to iPod

Paste a YouTube link, check the title and artist, get an MP3 your iPod can play.
It runs on your own computer. You need Python 3.10 or newer.

## Set up (once)

Mac / Linux, from this folder:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

Windows:

```bash
py -m venv .venv && .venv\Scripts\pip install -r requirements.txt
```

## Run

Mac / Linux: `.venv/bin/python app.py`
Windows: `.venv\Scripts\python app.py`

The page opens at http://127.0.0.1:8765. Songs are saved in `Music/iPod MP3s`.

## Get songs onto the iPod

1. Add the MP3 to Apple Music or iTunes by dragging it in. If the app finds your
   library's "Automatically Add" folder, it offers to do this for you.
2. Plug in the iPod and sync (Finder on recent Macs, iTunes or Apple Devices on Windows).

## If downloads stop working

YouTube changes often. Update the downloader:

```bash
.venv/bin/pip install -U "yt-dlp[default]"
```

YouTube's terms restrict downloading, so stick to your own uploads, Creative Commons
or public-domain music, or anything you have permission to copy.
