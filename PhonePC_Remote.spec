# -*- mode: python ; coding: utf-8 -*-
# Build with: pyinstaller PhonePC_Remote.spec   (order of the build steps: README.md)
import os

if not os.path.isfile(os.path.join(SPECPATH, 'cloudflared.exe')):
    raise SystemExit(
        'cloudflared.exe is missing. Download cloudflared-windows-amd64.exe from\n'
        'https://github.com/cloudflare/cloudflared/releases/latest\n'
        'and save it as cloudflared.exe next to PhonePC_Remote.spec.'
    )

# Installers left in web/ would add 100 MB each to the program
web_files = [
    (os.path.join(folder, name), os.path.relpath(folder, SPECPATH))
    for folder, _, names in os.walk(os.path.join(SPECPATH, 'web'))
    for name in names
    if not name.lower().endswith('.exe')
]

a = Analysis(
    ['gui_app.py'],
    pathex=[],
    binaries=[('cloudflared.exe', '.')],
    datas=web_files,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='PhonePC_Remote',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='app.ico',
)
