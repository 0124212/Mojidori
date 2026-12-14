# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller bundle for Mojidori.

Built by .github/workflows/build.yml. To build by hand:

    pip install -r requirements.txt -r requirements-desktop.txt pyinstaller
    pyinstaller mojidori.spec --noconfirm

Windows   dist/Mojidori/Mojidori.exe   a windowed program (no console). The
          installer (packaging/windows/mojidori.iss) and the portable zip are
          both made from this folder.
macOS     dist/Mojidori.app
Linux     dist/Mojidori/Mojidori       opens in the browser unless GTK or Qt
          WebKit for Python is present, so it keeps its console.

The speech engine and FFmpeg travel inside the bundle. The classic Whisper
engine (PyTorch) is bundled only if it happens to be installed in the build
environment.
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

VERSION = Path('VERSION').read_text(encoding='utf-8').strip()
WINDOWS = sys.platform == 'win32'
MACOS = sys.platform == 'darwin'

datas = [
    ('templates', 'templates'),
    ('static', 'static'),
    ('VERSION', '.'),
    ('prompt_cheat_sheet.md', '.'),
    ('prompt_condensed_notes.md', '.'),
    ('prompt_descriptive_summary.md', '.'),
]
binaries = []
hiddenimports = []

REQUIRED = ['faster_whisper', 'ctranslate2', 'tokenizers', 'onnxruntime', 'av',
            'imageio_ffmpeg', 'huggingface_hub']
OPTIONAL = ['whisper', 'groq', 'openai']
# The app's own window. Without it the build still works, in the browser.
if WINDOWS:
    REQUIRED += ['webview', 'clr_loader', 'pythonnet']
elif MACOS:
    REQUIRED += ['webview']
else:
    OPTIONAL += ['webview']

for package in REQUIRED + OPTIONAL:
    try:
        d, b, h = collect_all(package)
    except Exception:
        if package in REQUIRED:
            raise
        continue
    if package in REQUIRED and not (d or b or h):
        raise SystemExit(f"{package} is not installed; run: "
                         "pip install -r requirements.txt -r requirements-desktop.txt")
    datas += d
    binaries += b
    hiddenimports += h

version_file = None
if WINDOWS:
    # What Windows shows in Task Manager and the file's Properties.
    numbers = tuple(int(n) for n in (VERSION.split('.') + ['0', '0', '0', '0'])[:4])
    version_file = str(Path('build') / 'version_info.txt')
    Path('build').mkdir(exist_ok=True)
    Path(version_file).write_text(f"""
VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0,
                    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Mojidori contributors'),
      StringStruct('FileDescription', 'Mojidori'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', 'Mojidori'),
      StringStruct('LegalCopyright', 'MIT License'),
      StringStruct('OriginalFilename', 'Mojidori.exe'),
      StringStruct('ProductName', 'Mojidori'),
      StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""", encoding='utf-8')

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
    # Windows and macOS get a real app window, so no console behind it.
    console=not (WINDOWS or MACOS),
    icon=('packaging/windows/mojidori.ico' if WINDOWS
          else 'packaging/macos/mojidori.icns' if MACOS else None),
    version=version_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='Mojidori',
)

if MACOS:
    app = BUNDLE(
        coll,
        name='Mojidori.app',
        icon='packaging/macos/mojidori.icns',
        bundle_identifier='io.github.mojidori',
        version=VERSION,
        info_plist={
            'CFBundleDisplayName': 'Mojidori',
            'CFBundleShortVersionString': VERSION,
            'NSHighResolutionCapable': True,
            'NSRequiresAquaSystemAppearance': False,  # follow dark mode
            'LSMinimumSystemVersion': '11.0',
            'LSApplicationCategoryType': 'public.app-category.productivity',
        },
    )
