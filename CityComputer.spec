# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

project_dir = Path(SPECPATH)
datas = [
    (str(project_dir / 'templates'), 'templates'),
    (str(project_dir / 'static'), 'static'),
    (str(project_dir / 'assets'), 'assets'),
]
binaries = []
hiddenimports = ['waitress', 'openpyxl', 'fitz', 'pymupdf', 'pypdf', 'PIL', 'PIL.ImageWin', 'qrcode', 'services', 'services.database', 'services.file_processor', 'services.printer_manager', 'services.excel_logger', 'services.network_utils', 'services.background_workers', 'services.tray_app', 'win32print', 'win32ui', 'win32gui', 'win32con', 'win32timezone', 'pywintypes', 'pythoncom', 'win32com.client']
tmp_ret = collect_all('pymupdf')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    [str(project_dir / 'app.py')],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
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
    [],
    exclude_binaries=True,
    name='AutoPrint',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    version=str(project_dir / 'version_info.txt'),
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[str(project_dir / 'assets' / 'city_computer.ico')],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='AutoPrint',
)
