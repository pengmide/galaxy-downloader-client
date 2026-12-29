"""Build-only preparation. Trust pinned hashes, not archive filenames or paths."""
import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import urllib.request
import zipfile

ROOT = Path('/opt/xhs')
VENDOR = Path('/opt/vendor')
ELECTRON = 'electron-v45.3.2-linux-x64.zip'
ELECTRON_SHA = '0ae270dcca192d2f0a0e2be585307a2460f59303d76b7d19171fc6442d72a829'
FFMPEG = 'ffmpeg-n8.1.3-9-g29e619e767-linux64-gpl-8.1.tar.xz'
FFMPEG_SHA = '97ce978979194b5cf7e06a5e68020dbdaa7a4f3294c5452b6a1bc347100dbb79'


def obtain(name, digest, url):
    target = VENDOR / name
    if not target.exists():
        partial = target.with_suffix('.partial')
        request = urllib.request.Request(url, headers={'User-Agent': 'build-client'})
        with urllib.request.urlopen(request, timeout=60) as source, partial.open('wb') as output:
            shutil.copyfileobj(source, output)
        os.replace(partial, target)
    with target.open('rb') as source:
        if hashlib.file_digest(source, 'sha256').hexdigest() != digest:
            raise ValueError('运行包 SHA-256 不符：' + name)
    return target


archive = obtain(ELECTRON, ELECTRON_SHA, 'https://github.com/electron/electron/releases/download/v45.3.2/' + ELECTRON)
destination = ROOT / 'node_modules/electron/dist'
destination.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(archive) as source:
    for item in source.infolist():
        parts = PurePosixPath(item.filename)
        mode = item.external_attr >> 16
        if parts.is_absolute() or '..' in parts.parts or (mode & 0o170000) == 0o120000:
            raise ValueError('运行包含不安全路径或符号链接')
        target = destination / item.filename
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(item) as input_file, target.open('wb') as output:
                shutil.copyfileobj(input_file, output)
            target.chmod(0o755 if mode & 0o111 else 0o644)
(ROOT / 'node_modules/electron/path.txt').write_text('electron', encoding='utf-8')
if (destination / 'version').read_text().strip() != '45.3.2':
    raise ValueError('Electron 版本不符')
archive = obtain(FFMPEG, FFMPEG_SHA, 'https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-09-30-13-08/' + FFMPEG)
cache = ROOT / 'engine-build/ffmpeg'
cache.mkdir(parents=True, exist_ok=True)
shutil.copyfile(archive, cache / FFMPEG)
subprocess.run(['python3', '-I', str(ROOT / 'scripts/prepare-ffmpeg.py')], check=True)
