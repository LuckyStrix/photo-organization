"""Unpacks the .zip files that Google Takeout and iCloud give you, so their photos can be scanned."""

import os
import re
import shutil
import time
import zipfile
import zlib
from pathlib import Path

from . import files
from .library import UserError, full_path

SPARE_BYTES = 500 * 1024 * 1024


def zips_in(folder):
    """The .zip files directly in a folder: [{"path", "photos", "bytes"}]. Ones without photos are included, with 0."""
    result = []
    try:
        names = sorted(p for p in full_path(folder).iterdir() if p.suffix.lower() == ".zip" and p.is_file())
    except OSError as e:
        raise UserError(f"Can't open {folder}: {e.strerror}") from e
    for path in names:
        try:
            with zipfile.ZipFile(files.os_path(path)) as z:
                photos = [i for i in z.infolist() if not i.is_dir() and files.kind(i.filename) not in (None, "sidecar")]
                result.append({"path": str(path), "photos": len(photos), "bytes": sum(i.file_size for i in z.infolist())})
        except (OSError, zipfile.BadZipFile):
            result.append({"path": str(path), "photos": None, "bytes": path.stat().st_size})  # incomplete download?
    return result


def default_folder(library):
    """Beside the library, unless that's inside a folder of originals, where nothing may be written."""
    choices = [Path.home() / "Photo Organizer - unpacked"]
    if library.folder.name:  # it has none when the library is a whole drive
        choices.insert(0, library.folder.with_name(f"{library.folder.name} - unpacked"))
    for folder in map(full_path, choices):
        if not any(folder != Path(source) and (folder.is_relative_to(source) or Path(source).is_relative_to(folder))
                   for source in library.sources()) and not folder.is_relative_to(library.folder):
            return folder
    raise UserError("There's no safe place to unpack to, as your messy folders include your whole home folder. "
                    "Unpack the .zip files yourself, then look for new photos.")


def unpack(library, paths, progress=lambda done, total, message: None):
    """Unpack into a folder beside the library, and add that as a source. The .zip files aren't changed.

    All parts of an export go in one folder, as Google puts photos and their dates in different parts.
    Safe to stop and run again: files that are already there are checked and skipped.
    """
    target = default_folder(library)
    opened, members = [], []
    try:
        for path in map(full_path, paths):
            try:
                z = zipfile.ZipFile(files.os_path(path))
            except (OSError, zipfile.BadZipFile) as e:
                raise UserError(f"{path.name} doesn't open. It may not have finished downloading, so try downloading it again.") from e
            opened.append(z)
            for info in z.infolist():
                if info.flag_bits & 1:
                    raise UserError(f"{path.name} is locked with a password. Unpack it yourself, then add the folder.")
                if not info.is_dir() and (inside := _safe_parts(info.filename)):
                    members.append((path, z, info, inside))
        if not members:
            raise UserError("There's nothing inside to unpack.")
        needed = sum(info.file_size for _, _, info, _ in members) + SPARE_BYTES
        free = shutil.disk_usage(target.parent).free
        if free < needed:
            raise UserError(f"Not enough space: unpacking needs {needed / 1e9:.1f} GB, and there's {free / 1e9:.1f} GB free.")
        written = 0
        for i, (path, z, info, inside) in enumerate(members):
            progress(i, len(members), "Unpacking")
            try:
                dest = _place(target, path, inside, info)
                if dest:
                    _write(z, info, dest)
                    written += 1
            except (OSError, zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as e:
                raise UserError(f"Stopped at {inside[-1]} in {path.name}: it's damaged, or the drive is full. "
                                "Try downloading that .zip again.") from e
        progress(len(members), len(members), "Unpacking")
    finally:
        for z in opened:
            z.close()
    if str(target) not in library.sources():
        library.add_source(target)
    library.scan_finished = False
    with library.db as db:
        db.executemany("INSERT OR REPLACE INTO unpacked VALUES (?, ?, ?)",
                       [(str(p), p.stat().st_size, p.stat().st_mtime) for p in map(full_path, paths)])
    return {"files": written, "folder": str(target)}


def waiting(library):
    """Paths of .zip files seen in the source folders and not unpacked yet."""
    done = {(row["path"], row["size"], row["mtime"]) for row in library.db.execute("SELECT * FROM unpacked")}
    result = []
    for row in library.db.execute("SELECT path FROM notices WHERE reason = 'zip' ORDER BY path"):
        try:
            info = os.stat(files.os_path(row["path"]))
        except OSError:
            continue
        if (row["path"], info.st_size, info.st_mtime) not in done:
            result.append(row["path"])
    return result


def _safe_parts(name):
    """Folder and file names from inside a .zip, made safe for any computer. Can never lead outside the target."""
    parts = [p for p in re.split(r"[\\/]", name) if p not in ("", ".", "..")]
    result = []
    for i, part in enumerate(parts):
        stem, dot, ending = part.rpartition(".") if i == len(parts) - 1 else (part, "", "")
        result.append(files.safe_name(stem, 120) + (dot + files.safe_name(ending, 20) if dot and stem else "") if stem else files.safe_name(part))
    return result


def _place(target, zip_path, parts, info):
    """Where to put a file, or None if it's there already. Different files with one name are kept apart."""
    for folder in (target, target / files.safe_name(zip_path.stem)):
        dest = folder.joinpath(*parts)
        if not os.path.lexists(files.os_path(dest)):
            return dest
        if _is_same(dest, info):
            return None
    for number in range(2, 10000):
        numbered = dest.with_name(f"{dest.stem} ({number}){dest.suffix}")
        if not os.path.lexists(files.os_path(numbered)):
            return numbered
        if _is_same(numbered, info):
            return None
    raise OSError("Too many files with the same name")


def _is_same(path, info):
    if not os.path.isfile(files.os_path(path)) or os.path.getsize(files.os_path(path)) != info.file_size:
        return False
    checksum = 0
    with open(files.os_path(path), "rb") as f:
        while chunk := f.read(files.CHUNK):
            checksum = zlib.crc32(chunk, checksum)
    return checksum == info.CRC


def _write(z, info, dest):
    os.makedirs(files.os_path(dest.parent), exist_ok=True)
    unfinished = dest.with_name(f"unfinished-{os.getpid()}.part")  # a file cut short never gets a photo's name
    try:
        with z.open(info) as source, open(files.os_path(unfinished), "wb") as out:  # this also checks the content
            shutil.copyfileobj(source, out, files.CHUNK)
        try:
            when = time.mktime((*info.date_time, 0, 0, -1))
            os.utime(files.os_path(unfinished), (when, when))
        except (OSError, OverflowError, ValueError):
            pass
        os.rename(files.os_path(unfinished), files.os_path(dest))
    except BaseException:
        if os.path.exists(files.os_path(unfinished)):
            os.unlink(files.os_path(unfinished))
        raise
