# Auto transcribe a folder: design and plan

**Why:** lesson recordings get transcribed without anyone starting them, and
without slowing down whatever else is using the graphics card.

**Approved behaviour**
- Settings has an on/off switch, a recordings folder, a transcripts folder, and "wait until the GPU is free".
- Works while Mojidori is open or minimized. Closing it stops it.
- A recording is taken once it has stopped changing. Recordings already in the folder count.
- Originals are never moved or deleted. A recording that already has a transcript is skipped.
- GPU free = under 40% for 2 minutes, with enough free graphics memory for the model.
- Optional hours (added on request): recordings queue up and only start inside them; overnight spans work.
- One recording per job, so the GPU is checked again before each one. A running one is finished.
- A failed file shows its error and is not retried until it changes or the switch is turned off and on.
- Pressing Stop on an automatic job turns the switch off, or it would start again by itself.

**Not included:** subfolders, several folder pairs, tray, start with the computer.

**Approaches**
1. A thread in the app's own server, feeding the existing `JobManager` (chosen: one job at a time is already enforced there).
2. Extending the page's "Start on its own" check: stops when the page is throttled, and cannot see the GPU.
3. A separate background program: works with the app closed, but is a second program to install and keep running.

**Plan**
1. `gpu.load()`: current use and free memory from nvidia-smi.
2. `JobManager.start(..., processed_dir=None)`: another output folder, originals left alone.
3. `auto.py` `AutoFolder.tick(now)`: decides whether to start one recording. Tests drive it with a fake clock.
4. `app.py`: settings, folder picker, status, Stop. Folder settings only accepted from this computer.
5. Settings section, README, then a real run in a browser and on the GPU.
