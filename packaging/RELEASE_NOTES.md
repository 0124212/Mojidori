## Install

| Your computer | Download |
|---------------|----------|
| **Windows 10 or 11** | **Mojidori-Setup.exe** — double-click it; no administrator rights needed |
| Windows, without installing | Mojidori-win64-portable.zip — unpack anywhere and run `Mojidori.exe` |
| Mac with Apple Silicon | Mojidori-macos-arm64.dmg — open it and drag Mojidori onto Applications |
| Mac with an Intel processor | Mojidori-macos-x64.dmg |
| Linux (x86-64) | Mojidori-linux-x86_64.tar.gz — unpack and run `Mojidori/Mojidori` |

The builds are not signed with a paid developer certificate, so the first launch needs one extra click:

- **Windows** shows "Windows protected your PC": click **More info**, then **Run anyway**.
- **macOS** says the app cannot be verified: open **System Settings → Privacy & Security** and click **Open Anyway**.

Have an NVIDIA graphics card? Mojidori offers to set it up on first start (one download of about 570 MB, nothing else to install).

While a file is transcribing, the bar shows the percent and the words appear as they are recognized. A quiet voice memo is turned up automatically; a pause or a single loud moment does not undo that.

Settings → Appearance can follow this computer, or stay on Light, Dark, or Black. Black is pure black, for OLED screens. Light and Dark are unchanged, and they share the same blue accent.

The date on a transcript is the date stored in the recording. When the file has none, Mojidori uses the file's own date, so a class transcribed later still shows the day it was recorded.

New in 0.4.0:

- **Auto transcribe a folder** (in Settings): choose a recordings folder and a transcripts folder, and new recordings queue up and are transcribed one at a time. It can wait until an NVIDIA graphics card is free, and start only between certain hours. Mojidori has to be open or minimized. Original recordings stay where they are.
- **Mixed languages**: for recordings that switch between Korean, Japanese and English. It takes about twice as long.
