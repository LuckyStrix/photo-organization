"""Builds the download for the system this runs on, into dist/. Needs: pip install . pyinstaller

Windows gives an installer (needs Inno Setup), Linux a .tar.gz. Both include Python and exiftool.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from photo_organizer import __version__  # noqa: E402

WINDOWS = os.name == "nt"
EXIFTOOL = "13.70"  # to update, copy the new SHA2-256 sums from https://exiftool.org/checksums.txt
ARCHIVE, SHA256 = (
    (f"exiftool-{EXIFTOOL}_64.zip", "e57d6ad01bbfe958f42fecdf9d5ff9aaa8ab6307910fc7a9fef0a34454fabd77") if WINDOWS else
    (f"Image-ExifTool-{EXIFTOOL}.tar.gz", "ccbdf91d0d1ce9e2178f543eade27fc68353b9ee9f69f153d97506a4705484b9"))


def add_exiftool(vendor, work):
    archive = work / ARCHIVE
    if not archive.exists():
        address = f"https://sourceforge.net/projects/exiftool/files/{ARCHIVE}/download"
        with urllib.request.urlopen(address, timeout=60) as reply:
            archive.write_bytes(reply.read())
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        archive.unlink()
        sys.exit(f"{ARCHIVE} isn't the file expected. Nothing was built.")
    vendor.mkdir(parents=True)
    if WINDOWS:
        with zipfile.ZipFile(archive) as z:
            z.extractall(work)
        unpacked = work / archive.stem
        shutil.copy2(unpacked / "exiftool(-k).exe", vendor / "exiftool.exe")
        shutil.copytree(unpacked / "exiftool_files", vendor / "exiftool_files")
    else:
        with tarfile.open(archive) as t:
            t.extractall(work, filter="data")
        unpacked = work / f"Image-ExifTool-{EXIFTOOL}"
        shutil.copy2(unpacked / "exiftool", vendor)
        shutil.copy2(unpacked / "README", vendor / "README-exiftool")  # includes its license
        shutil.copytree(unpacked / "lib", vendor / "lib")


def main():
    work, dist = ROOT / "build", ROOT / "dist"
    work.mkdir(exist_ok=True)
    name = "Photo Organizer" if WINDOWS else "photo-organizer"
    app = dist / name
    shutil.rmtree(app, ignore_errors=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--name", name, "--paths", ROOT,
                    "--specpath", work, "--workpath", work, "--distpath", dist,
                    "--add-data", f"{ROOT / 'photo_organizer' / 'web'}{os.pathsep}photo_organizer/web",
                    "--add-data", f"{ROOT / 'photo_organizer' / 'ai_labels.json'}{os.pathsep}photo_organizer",
                    *(["--icon", ROOT / "packaging" / "icon.ico"] if WINDOWS else []),
                    ROOT / "packaging" / "start.py"], check=True)
    add_exiftool(app / "_internal" / "photo_organizer" / "vendor", work)
    shutil.copy2(ROOT / "LICENSE", app / "LICENSE.txt")
    if WINDOWS:
        compiler = shutil.which("iscc") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
        subprocess.run([compiler, f"/DVersion={__version__}", ROOT / "packaging" / "windows.iss"], check=True)
    else:
        with tarfile.open(dist / f"photo-organizer-{__version__}-linux.tar.gz", "w:gz") as t:
            t.add(app, name)


if __name__ == "__main__":
    main()
