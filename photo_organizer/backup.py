"""Checks that a backup really has everything in the library. Reads both sides and changes neither."""

import os
from collections import defaultdict
from dataclasses import dataclass, field

from . import files
from .library import DATA_FOLDER, UserError, full_path


@dataclass
class BackupReport:
    checked: int = 0
    safe: int = 0
    missing: list = field(default_factory=list)   # not in the backup, or different there
    unreadable: list = field(default_factory=list)  # (path, why)
    same_drive: bool = False

    @property
    def all_safe(self):
        return bool(self.checked) and self.safe == self.checked


def check(library, folder, progress=lambda done, total, message: None):
    """Look for every library file in the backup, by content. Names and folders there don't matter."""
    folder = full_path(folder)
    if not folder.is_dir():
        raise UserError(f"Can't find {folder}. Check that the drive is plugged in.")
    if folder == library.folder or folder.is_relative_to(library.folder) or os.path.samefile(folder, library.folder):
        raise UserError("That's the library itself. Choose the folder on your backup drive.")
    report = BackupReport(same_drive=os.stat(folder).st_dev == os.stat(library.folder).st_dev)
    progress(0, 0, "Listing the files")
    by_size = defaultdict(list)
    for path, size in _files_in(folder, skip=library.folder, report=report):
        by_size[size].append(path)
    ours = list(_files_in(library.folder, skip=None, report=report))
    hashes = {}

    def digest(path):
        if path not in hashes:
            try:
                hashes[path] = files.hash_file(path)
            except OSError as e:
                hashes[path] = None
                report.unreadable.append((_plain(path), e.strerror or str(e)))
        return hashes[path]

    for i, (path, size) in enumerate(ours):
        progress(i, len(ours), "Comparing with your backup")
        report.checked += 1
        name = os.path.basename(path)
        candidates = sorted(by_size.get(size, ()), key=lambda p: os.path.basename(p) != name)  # likeliest first
        if candidates and (wanted := digest(path)) and any(digest(c) == wanted for c in candidates):
            report.safe += 1
        else:
            report.missing.append(os.path.relpath(path, files.os_path(library.folder)))
    progress(len(ours), len(ours), "Comparing with your backup")
    return report


def _plain(path):
    """Without the marks Windows needs for long paths, for showing to people."""
    return str(path).replace("\\\\?\\UNC\\", "\\\\").replace("\\\\?\\", "")


def _files_in(folder, skip, report):
    """(path, size) of everything below a folder, apart from the app's own records and the report."""
    def problem(error):
        report.unreadable.append((_plain(error.filename), error.strerror))
    top = files.os_path(folder)
    for here, folders, names in os.walk(top, onerror=problem):
        folders[:] = [f for f in folders if f != DATA_FOLDER and not (skip and os.path.join(here, f) == files.os_path(skip))]
        for name in names:
            path = os.path.join(here, name)
            if here == top and name == "report.csv" or os.path.islink(path):
                continue
            try:
                yield path, os.path.getsize(path)
            except OSError as e:
                problem(e)
