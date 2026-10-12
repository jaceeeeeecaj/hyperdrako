# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [('Z:/home/user/source/crdrako-ko-one-firmware-patching/out/patch_spec_A.json', 'out'), ('Z:/home/user/source/crdrako-ko-one-firmware-patching/out/patch_spec_B.json', 'out'), ('Z:/home/user/source/crdrako-ko-one-firmware-patching/out/patch_spec_AB.json', 'out')]
binaries = []
hiddenimports = ['hid', 'ko1_flash', 'ko1_cfg', 'ko1_hid', 'apply_patch', 'verify_patch', 'emulate']
tmp_ret = collect_all('unicorn')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('capstone')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['Z:/home/user/source/crdrako-ko-one-firmware-patching/ko1.py'],
    pathex=['Z:/home/user/source/crdrako-ko-one-firmware-patching/out', 'Z:/home/user/source/crdrako-ko-one-firmware-patching'],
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
    a.binaries,
    a.datas,
    [],
    name='ko1',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
