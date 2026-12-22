"""Reads and writes photo metadata by keeping one exiftool process running."""

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from .library import UserError

READ_TAGS = ["DateTimeOriginal", "CreateDate", "CreationDate", "Make", "Model", "Software",
             "ImageWidth", "ImageHeight", "Composite:GPSLatitude", "Composite:GPSLongitude",
             "Description", "ImageDescription", "ExposureTime", "FNumber", "ISO", "FileSource", "Error"]


def find():
    """The copy shipped with the app if there is one, otherwise the installed one."""
    bundled = Path(__file__).parent / "vendor" / ("exiftool.exe" if os.name == "nt" else "exiftool")
    found = os.environ.get("PHOTO_ORGANIZER_EXIFTOOL") or (str(bundled) if bundled.exists() else None)
    found = found or shutil.which("exiftool")
    if not found:
        raise UserError("exiftool is missing. The README explains how to install it.")
    return found


class ExifTool:
    def __init__(self, timeout=120):
        self.timeout = timeout
        self.program = find()
        self.process = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stop()

    def _start(self):
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self.process = subprocess.Popen(
            [self.program, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
        self.lines = queue.Queue()
        threading.Thread(target=self._pump, args=(self.process.stdout, self.lines), daemon=True).start()

    @staticmethod
    def _pump(stream, lines):
        with stream:
            for line in stream:
                lines.put(line)
        lines.put(None)

    def stop(self):
        if self.process:
            self.process.kill()
            self.process.wait()
            self.process.stdin.close()
            self.process = None

    def check(self):
        """Make sure exiftool works at all, so its failure isn't mistaken for photos without dates."""
        try:
            if self.run("-ver").strip():
                return
        except OSError:
            pass
        raise UserError("exiftool, which reads the dates in photos, isn't working. Try installing it again.")

    def run(self, *args, timeout=None):
        """Run one command. Raises OSError if exiftool crashes or hangs; the next call restarts it."""
        if not self.process:
            self._start()
        common = ["-charset", "filename=utf8", "-api", "QuickTimeUTC=1", "-api", "WindowsLongPath=1"]
        try:
            self.process.stdin.write("\n".join([*args, *common, "-execute", ""]).encode("utf-8"))
            self.process.stdin.flush()
            output = []
            while True:
                line = self.lines.get(timeout=timeout or self.timeout)
                if line is None:
                    raise OSError("exiftool stopped unexpectedly")
                if line.strip() == b"{ready}":
                    return b"".join(output).decode("utf-8", "replace")
                output.append(line)
        except (OSError, queue.Empty) as e:
            self.stop()
            raise OSError("Couldn't read or change this file's details") from e

    def read(self, paths):
        """{path: metadata} for a batch. If the batch fails, tries files singly to isolate the bad one.

        {"Unread": True} means we don't know what's in the file, which isn't the same as nothing.
        """
        try:
            output = self.run("-json", "-n", *(f"-{tag}" for tag in READ_TAGS), *map(str, paths))
            found = {Path(item.pop("SourceFile")): item for item in json.loads(output or "[]")}
            return {path: found.get(Path(path), {"Unread": True}) for path in paths}
        except (OSError, ValueError):
            if len(paths) == 1:
                self.check()
                return {paths[0]: {"Unread": True}}
            return {k: v for path in paths for k, v in self.read([path]).items()}

    def write(self, path, tags):
        """Set tags in place. Returns False, leaving the file alone, if exiftool can't."""
        args = [f"-{name}={' '.join(str(value).split())}" for name, value in tags.items()]
        try:
            # Writing rewrites the whole file, so allow for big videos on slow drives.
            timeout = self.timeout + os.path.getsize(path) / 2_000_000
            return "1 image files updated" in self.run(*args, "-overwrite_original", str(path), timeout=timeout)
        except OSError:
            return False
