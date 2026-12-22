"""Tries the finished program from build.py: organizes a photo, then opens the app. Run with its path."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image

program = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    root = Path(folder)
    env = os.environ | {"PHOTO_ORGANIZER_CONFIG": str(root / "config")}
    env.pop("PHOTO_ORGANIZER_EXIFTOOL", None)
    (root / "messy").mkdir()
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = "2010:01:02 03:04:05"
    Image.new("RGB", (80, 60), "teal").save(root / "messy" / "a.jpg", exif=exif)

    for arguments in (["scan", root / "messy"], ["copy"], ["check"]):
        subprocess.run([program, root / "tidy", *arguments], env=env, check=True, timeout=60, stdin=subprocess.DEVNULL)
    [copied] = (root / "tidy").glob("2010/*/2010-01-02_030405.jpg")
    print("Organized", copied.name)

    app = subprocess.Popen([program], env=env | {"BROWSER": "true %s"})
    try:
        time.sleep(12)
        assert app.poll() is None, "the app closed by itself"
        log = root / "config" / "errors.log"
        assert not log.exists(), log.read_text("utf-8")
        if os.name == "nt":
            tasks = subprocess.run(["tasklist", "/v", "/fo", "csv", "/fi", f"PID eq {app.pid}"], capture_output=True, text=True).stdout
            print(tasks)
            assert '"Photo Organizer"' in tasks, "no window opened"
        else:
            assert (root / "config" / "running").exists()
            subprocess.run([program], env=env | {"BROWSER": "true %s"}, check=True, timeout=10)  # finds the first one
    finally:
        app.terminate()
        app.wait(10)
    print("The app opens")
