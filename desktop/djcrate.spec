# -*- mode: python ; coding: utf-8 -*-
# PyInstaller: gera dist/DJCrateManager/DJCrateManager.exe (modo "pasta", mais confiável com antivírus
# do que o modo "um arquivo só").
import os

from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("websockets")
    + collect_submodules("mutagen")
    + ["pystray._win32", "tkinter", "tkinter.filedialog"]
)

datas = [("djcrate/web", "web")]
if os.path.isdir("bin"):
    datas.append(("bin", "bin"))  # yt-dlp.exe, ffmpeg.exe, ffprobe.exe, deno.exe

a = Analysis(
    ["run.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["pytest", "IPython", "matplotlib", "numpy", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DJCrateManager",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # sem janela preta; o app fica na bandeja do Windows
    icon="assets/app.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="DJCrateManager",
)

excludes=[
        "pytest",
        "IPython",
        "matplotlib",
        "numpy",
        "pandas",
        "unittest",
        "pydoc",
        "doctest",
        "test",
        "tkinter.test",
        "lib2to3",
        "distutils",
        "setuptools",
        "pip",
        "ensurepip",
    ],