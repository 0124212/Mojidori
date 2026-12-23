# Mojidori (文字取り) — catch every word

Free, open-source transcription for lectures, meetings and interviews. Drop in an audio or video file, press **Transcribe**, read the transcript. Everything runs on your own computer; nothing is uploaded unless you choose a cloud engine.

Works on **Windows, macOS and Linux**.

## Get started

### Download (no Python, no setup)

| Your computer | Download | Then |
|---------------|----------|------|
| **Windows 10 or 11** | [**Mojidori-Setup.exe**](https://github.com/0124212/Mojidori/releases/latest/download/Mojidori-Setup.exe) | Double-click it. Mojidori installs, appears in the Start menu and on the desktop, and opens. |
| **Mac with Apple Silicon** (M1 or newer) | [Mojidori-macos-arm64.dmg](https://github.com/0124212/Mojidori/releases/latest/download/Mojidori-macos-arm64.dmg) | Open it and drag Mojidori onto Applications. |
| **Mac with an Intel processor** | [Mojidori-macos-x64.dmg](https://github.com/0124212/Mojidori/releases/latest/download/Mojidori-macos-x64.dmg) | Same. |
| **Linux** (x86-64) | [Mojidori-linux-x86_64.tar.gz](https://github.com/0124212/Mojidori/releases/latest/download/Mojidori-linux-x86_64.tar.gz) | Unpack it and run `Mojidori/Mojidori`. |

Mojidori opens in its own window. Close the window to quit.

The download includes the speech engine and FFmpeg. The first transcription fetches a speech model once (about 500 MB for the default quality); after that it works offline.

**The first time you open it**, the operating system will warn you, because the builds are not signed with a paid developer certificate:

- **Windows** shows "Windows protected your PC". Click **More info**, then **Run anyway**.
- **macOS** says the app cannot be verified. Open **System Settings → Privacy & Security**, scroll down and click **Open Anyway**. (Or run `xattr -dr com.apple.quarantine /Applications/Mojidori.app` in Terminal once.)

Good to know:

- **Windows needs no administrator rights.** The program goes into your own account. Running a newer `Mojidori-Setup.exe` updates it in place. Remove it under *Settings → Apps → Installed apps*; your recordings and transcripts stay.
- **Prefer not to install?** [Mojidori-win64-portable.zip](https://github.com/0124212/Mojidori/releases/latest/download/Mojidori-win64-portable.zip) is the same program in a folder. Unpack it anywhere, a USB stick included, and run `Mojidori.exe`. It keeps everything inside that folder.
- **The window** uses the web view that comes with the system (WebView2 on Windows, which Windows 11 includes). If there is none, Mojidori opens in your web browser instead and works the same. The Linux download always opens in the browser.

### Using an NVIDIA graphics card

Transcription is several times faster on an NVIDIA card, and the larger, more accurate models become practical. If your computer has one, Mojidori offers to set it up: press **Set up graphics card** and it downloads NVIDIA's maths library once (about 570 MB). There is nothing else to install; an up-to-date NVIDIA driver is all it needs.

If the card cannot be used after all (an old driver, not enough memory for the chosen model), Mojidori says why, finishes the transcription on the processor, and keeps working. Settings shows whether the card is in use and can remove the download again.

### Run from source

You need [Python 3.9 or newer](https://www.python.org/downloads/). Nothing else.

```bash
git clone https://github.com/0124212/Mojidori.git
cd Mojidori
python3 start.py
```

Or double-click **`START.bat`** (Windows) or **`START.command`** (macOS).

The first run creates a private environment in `.venv/` and installs the packages there (a minute or two); your system Python is left alone. Later runs start straight away.

```bash
python start.py --port 9000   # use another port (a free one is picked if 8080 is taken)
python start.py --browser     # open in the web browser instead of a window
python start.py --no-browser  # open nothing; just serve the app
python start.py --classic     # also install the classic Whisper engine (PyTorch, several GB)
```

The downloaded app takes the same options (`Mojidori.exe --browser`).

## Using it

1. **Drop files** anywhere on the page, or click to choose them.
2. Pick the **language** (or leave it on Auto-detect) and a **quality**: Fast, Balanced or Best.
3. Press **Transcribe**. The bar fills and the percent sits beside it, and the words show up as they are recognized. You can close the window; the work continues and the page picks up where it was.
4. Open a transcript to **read** it, **copy** it (optionally with a study prompt in front, ready to paste into an AI), or **download** it as text or subtitles.

The date on a transcript is the date stored in the recording. When the file has none, Mojidori uses the file's own date, so a class transcribed later still shows the day it was recorded.

A quiet recording, such as a voice memo from across the room, is turned up before it is transcribed. Pauses and one loud moment do not cancel that boost. It is on by default under **Settings → Audio clean-up**.

Everything else lives behind **Settings**: the engine, a specific model, timestamps, audio clean-up, watch mode, your folders, and appearance. Appearance can follow the computer, or stay on Light, Dark, or Black. Black is pure black, for OLED screens.

### Quality levels

Mojidori picks the model to match your computer, so every level finishes in reasonable time.

| Quality | Without a graphics card | With an NVIDIA graphics card |
|---------|------------------------|------------------------------|
| Fast | `base` (150 MB) | `small` (500 MB) |
| Balanced | `small` (500 MB) | `large-v3-turbo` (1.6 GB) |
| Best | `large-v3-turbo` (1.6 GB) | `large-v3` (3 GB) |

You can pin any model in Settings. The right-hand column applies once the graphics card is set up (see above) and has enough memory for the model; otherwise Mojidori picks from the left.

On the processor, Mojidori computes in 32-bit floats because that gave the same result on every run in testing. 8-bit mode is about 1.5× faster and uses half the memory, but was not repeatable on the test machine; to try it, start Mojidori with the environment variable `MOJIDORI_CPU_COMPUTE=int8`.

### Engines

| Engine | Cost | Where the audio goes |
|--------|------|----------------------|
| **This computer** (default) | Free | Stays on your machine |
| **Groq cloud** | Free with a [Groq key](https://console.groq.com/keys) | Sent to Groq; fastest |
| **OpenAI cloud** | About $0.006 per minute | Sent to OpenAI |
| **Classic Whisper** (optional) | Free | Stays on your machine; the original engine, about 4× slower |

Paste a cloud key in Settings. It is checked first and saved only if it works.

Classic Whisper is not installed by default because it needs PyTorch. Add it with `python start.py --classic`. It is not part of the downloadable app.

### Extras

- **Watch mode** — switch it on in Settings and, while the page is open, transcription starts by itself whenever new files appear in the `queue/` folder.
- **Auto transcribe a folder** — pick a recordings folder and a transcripts folder in Settings. While
  Mojidori is open or minimized, new recordings are transcribed one at a time, and only once an NVIDIA
  card has been under 40% for two minutes (you can switch that wait off).
  You can also limit it to certain hours, such as 23:00 to 07:00; the computer has to be awake then. Originals stay where they are,
  and recordings that already have a transcript are skipped.
- **Auto-archive** — finished originals move to `archive/`, so nothing is transcribed twice.
- **Done ping** — set `NTFY_TOPIC` in `.env` and your phone buzzes when a long job finishes.
- **Uncertain passages** — parts the model was unsure about are listed under the transcript with their timestamps.
- **99 languages**, detected automatically or chosen by hand. Pick **Mixed languages** when a
  recording switches, say, between Korean, Japanese and English (built-in engine only; the
  language is detected again at each pause, which takes about twice as long).

## Where things are saved

In the **`Mojidori` folder in your home folder** (`C:\Users\you\Mojidori` on Windows). The portable zip, the Linux download and a copy run from source keep it next to the program instead. Settings has buttons that open each folder.

```
queue/         files waiting to be transcribed (you can also copy files here by hand)
processed/     one folder per recording
└── Week 1/
    ├── Week 1_transcript.txt       the transcript
    ├── Week 1.srt, Week 1.vtt      subtitles
    ├── Week 1_transcript_raw.json  everything the model returned
    └── Week 1_enhanced.wav         the cleaned-up audio
archive/       originals, after they are transcribed
settings.json  your choices
.env           cloud keys, if you added any
```

Set the `MOJIDORI_HOME` environment variable to keep all of this somewhere else.

What the app downloads for itself (speech models, the graphics card library) and its log file, `mojidori.log`, are kept apart from your files: in `%LOCALAPPDATA%\Mojidori` on Windows, `~/Library/Application Support/Mojidori` on macOS, `~/.local/share/mojidori` on Linux, or in `support/` inside a portable folder. Uninstalling on Windows removes this folder and leaves your recordings and transcripts alone.

## Study prompts

The `prompt_*.md` files turn a transcript into study material. Pick one next to **Copy** and paste the result into the AI of your choice.

- **Descriptive summary** — full detailed notes (open-book exams)
- **Condensed notes** — high-yield study notes
- **Cheat sheet** — an ultra-dense one-page reference

## Supported formats

MP3, MP4, WAV, M4A, FLAC, OGG, Opus, WebM, AVI, MOV, MKV, AAC, WMA, MPEG, AIFF, AMR, 3GP — anything FFmpeg can decode.

## For developers

```
start.py               launcher: sets up .venv, then starts the app
app.py                 Flask server and JSON API
desktop.py             the app's own window, single-instance check, log file
core.py                transcription engine (importable)
gpu.py                 NVIDIA graphics card detection and set-up
jobs.py                the background transcription job
paths.py               where data, downloads and bundled files live
templates/, static/    the web UI (plain HTML, CSS and JavaScript; no build step)
tests/                 pytest suite, plus end-to-end checks used by CI:
                       smoke_app.py, window_check.py, gpu_download_check.py
mojidori.spec          PyInstaller recipe for the downloadable app
packaging/             Windows installer script, icons, release notes
VERSION                the version number, shown in Settings
transcribe_lecture.py  command-line mode (legacy, needs the classic engine)
transcribe_gui.py      tkinter GUI (legacy)
```

Run the tests:

```bash
pip install -r requirements.txt pytest
python -m pytest tests
```

Build the downloadable app for your own platform:

```bash
pip install -r requirements.txt -r requirements-desktop.txt pyinstaller
pyinstaller mojidori.spec --noconfirm    # result: dist/Mojidori/ (dist/Mojidori.app on macOS)
```

On Windows, [Inno Setup](https://jrsoftware.org/isinfo.php) turns that folder into the installer:

```
iscc /DAppVersion=0.3.2 packaging\windows\mojidori.iss    # result: dist\Mojidori-Setup.exe
```

A file named `portable.txt` next to the program makes it keep its data there, which is all that separates the portable zip from the installed app.

GitHub Actions does all of this on every pull request, then installs the result, opens its window, transcribes a recording with it and uninstalls it. To publish, set `VERSION` and push the matching tag (`v0.3.2`); the builds are attached to a new release.

The legacy command-line mode is still there: `python start.py --cli`.

## License

MIT — see [LICENSE](LICENSE). Free forever, open source. JetBrains Mono is bundled under the [SIL Open Font License](static/fonts/OFL.txt).
