"""Makes small, real photos in throwaway folders, so tests exercise the real exiftool."""

import base64
import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from photo_organizer import exiftool, organize, plan, scan
from photo_organizer.__main__ import main
from photo_organizer.library import Library

# A 1x1 grey JPEG.
_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQ"
    "CgwSExIQEw8QEBD/yQALCAABAAEBAREA/8wABgAQEAX/2gAIAQEAAD8A0s8g/9k=")
OLD = datetime(2021, 5, 5, 12).timestamp()


def jpeg(label):
    """A valid JPEG whose bytes are unique to the label."""
    comment = str(label).encode()
    return _JPEG[:2] + b"\xff\xfe" + (len(comment) + 2).to_bytes(2, "big") + comment + _JPEG[2:]


class LibraryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.messy = self.root / "messy"
        self.messy.mkdir()
        self.library = Library(self.root / "tidy")
        self.addCleanup(self.library.close)
        self.library.add_source(self.messy)

    def add(self, name, content=None, taken=None, mtime=OLD, **tags):
        path = self.messy / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg(name) if content is None else content)
        if taken:
            tags["DateTimeOriginal"] = taken
        if tags:
            with exiftool.ExifTool() as tool:
                self.assertTrue(tool.write(path, tags))
        os.utime(path, (mtime, mtime))
        return path

    def scan(self):
        scan.scan(self.library)
        return plan.make_plan(self.library)

    def copy(self):
        return organize.copy_plan(self.library, self.scan())

    def check(self):
        return organize.check(self.library, plan.make_plan(self.library))

    def run_command(self, *args, library=None):
        """Run a command the way a user would. Returns (exit code, everything it printed)."""
        folder = library or self.library.folder
        self.library.close()
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                code = main([str(folder), *map(str, args)])
        finally:
            self.library = Library(self.library.folder)
            self.addCleanup(self.library.close)
        return code, output.getvalue()

    def reopen(self):
        """Close and open the library, as after a crash."""
        self.library.close()
        self.library = Library(self.library.folder)
        self.addCleanup(self.library.close)

    def tidy_files(self):
        return sorted(p.relative_to(self.library.folder).as_posix() for p in self.library.folder.rglob("*")
                      if p.is_file() and self.library.data not in p.parents)

    def snapshot(self):
        """Everything about the originals that must never change."""
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.messy.rglob("*") if p.is_file()}
