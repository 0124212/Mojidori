# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller bundle for Mojidori.

Built by .github/workflows/build-exe.yml. To build by hand:

    pip install -r requirements.txt pyinstaller
    pyinstaller mojidori.spec --noconfirm

Single-folder bundle: the speech engine and FFmpeg travel inside it, and
queue/, processed/ and settings live beside the executable, so the folder is
portable. The classic Whisper engine (PyTorch) is bundled only if it happens
to be installed in the build environment.
"""
from PyInstaller.utils.hooks import collect_all

datas = [
    ('templates', 'templates'),
    ('static', 'static'),
    ('prompt_cheat_sheet.md', '.'),
    ('prompt_condensed_notes.md', '.'),
    ('prompt_descriptive_summary.md', '.'),
]
binaries = []
hiddenimports = []

REQUIRED = ['faster_whisper', 'ctranslate2', 'tokenizers', 'onnxruntime', 'av',
            'imageio_ffmpeg', 'huggingface_hub']
OPTIONAL = ['whisper', 'groq', 'openai']

for package in REQUIRED + OPTIONAL:
    try:
        d, b, h = collect_all(package)
    except Exception:
        if package in REQUIRED:
            raise
        continue
    if package in REQUIRED and not (d or b or h):
        raise SystemExit(f"{package} is not installed; run: pip install -r requirements.txt")
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ['start.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'matplotlib', 'IPython', 'notebook', 'nbformat',
        'pytest', 'sphinx',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Mojidori',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX trips antivirus heuristics; skip it
    console=True,  # keep the console: it shows the address and how to quit
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='Mojidori',
)
