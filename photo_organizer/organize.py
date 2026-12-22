"""Carries out a plan: copies files, checks the result, and can undo it.

Three promises: the original files are never changed, nothing in the library is ever
overwritten, and a crash or power cut at any point leaves nothing half-finished.
"""

import errno
import json
import os
import shutil
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import dates, files, looks
from .exiftool import ExifTool
from .library import UserError
from .plan import Plan, make_plan
from .scan import list_files, takeout_by_file

DATE_WRITABLE = files.JPEG | files.HEIC | {".tif", ".tiff", ".png", ".webp", ".mp4", ".mov", ".m4v"}
SPARE_BYTES = 500 * 1024 * 1024


@dataclass
class CopyReport:
    copied: int = 0
    dates_saved: int = 0
    dates_not_saved: int = 0                       # copied fine, but that format can't store a date
    dates_failed: list = field(default_factory=list)  # copied fine, but writing the date went wrong
    failed: list = field(default_factory=list)     # (path, why)


def copy_plan(library, plan, progress=lambda done, total, message: None):
    if not plan.items:
        return CopyReport()
    needed = plan.bytes_needed() + SPARE_BYTES
    free = shutil.disk_usage(library.folder).free
    if free < needed:
        raise UserError(f"Not enough space: this needs {needed / 1e9:.1f} GB, and {library.folder} has {free / 1e9:.1f} GB free.")

    report = CopyReport()
    with library.db as db:
        run_id = db.execute("INSERT INTO runs (started) VALUES (?)",
                            (datetime.now().isoformat(timespec="seconds"),)).lastrowid
    takeout = takeout_by_file(library)
    try:
        _copy_all(library, plan, run_id, takeout, report, progress)
    finally:
        library.recover()  # a power cut skips this, so it also runs when a library is opened
    return report


def _copy_all(library, plan, run_id, takeout, report, progress):
    working = library.data / "working"
    working.mkdir(exist_ok=True)
    with ExifTool() as exiftool:
        for i, item in enumerate(plan.items):
            progress(i, len(plan.items), "Copying")
            try:
                saved = _copy_one(library, run_id, item, takeout.get(item.lead["id"]), exiftool, working)
            except files.ChangedError as e:
                with library.db as db:  # so the next scan reads it again, even if its size and time look the same
                    db.execute("UPDATE files SET hash = NULL WHERE id = ?", (item.file["id"],))
                report.failed.append((item.file["path"], str(e)))
                continue
            except (OSError, sqlite3.Error) as e:
                if isinstance(e, sqlite3.Error) or errno.errorcode.get(e.errno) in ("ENOSPC", "EDQUOT") \
                        or not library.folder.is_dir():
                    raise UserError(f"Stopped after {report.copied} files because the drive is full or was "
                                    "disconnected. Those files are safe. Fix the drive, then copy again to continue.") from e
                report.failed.append((item.file["path"], e.strerror or str(e)))
                continue
            report.copied += 1
            report.dates_saved += saved == "saved"
            report.dates_not_saved += saved == "unsupported"
            if saved == "failed":
                report.dates_failed.append(item.dest)
    progress(len(plan.items), len(plan.items), "Copying")


def _copy_one(library, run_id, item, takeout, exiftool, working_folder):
    """Returns what became of a corrected date: saved, unsupported, failed, or None if there wasn't one."""
    db, dest = library.db, library.path_of(item.dest)
    working = working_folder / f"{uuid.uuid4().hex}{dest.suffix}"
    make = _make_jpeg if item.converted else files.copy_verified
    make(item.file["path"], working, item.file["hash"])

    tags = _new_tags(item, takeout) if library.settings.save_dates_in_photos else {}
    saved, final_hash = None, files.hash_file(working) if item.converted else item.file["hash"]
    if tags:
        saved = "unsupported"
        if dest.suffix in DATE_WRITABLE and not _is_damaged(item.file):
            saved = "saved" if exiftool.write(working, tags) else "failed"
        if saved == "saved":
            files.sync(working)
            final_hash = files.hash_file(working)
        elif files.hash_file(working) != final_hash:  # never keep a half-written file
            make(item.file["path"], working, item.file["hash"])
            final_hash = files.hash_file(working)
    _set_modified(working, _date_taken(item) if tags else item.file["mtime"])

    Path(files.os_path(dest.parent)).mkdir(parents=True, exist_ok=True)
    if os.path.lexists(files.os_path(dest)):
        raise OSError("Another file with this name appeared in the library. Copy again to pick a new name.")
    # Note the intention first, so Library.recover() can tell what happened if we're interrupted.
    with db:
        copy_id = db.execute(
            "INSERT INTO copies (run_id, source_path, dest, lead_hash, original_hash, final_hash, state, date, converted) "
            "VALUES (?, ?, ?, ?, ?, ?, 'copying', ?, ?)",
            (run_id, item.file["path"], item.dest, item.lead_hash, item.file["hash"], final_hash, item.lead["date"],
             item.converted)).lastrowid
        if item.event_id:
            db.execute("UPDATE albums SET folder = ? WHERE id = ? AND folder IS NULL",
                       (item.dest.rpartition("/")[0], item.event_id))
    try:
        os.rename(files.os_path(working), files.os_path(dest))
    except OSError:
        with db:
            db.execute("DELETE FROM copies WHERE id = ?", (copy_id,))
        raise
    files.sync_folder(dest.parent)
    with db:
        db.execute("UPDATE copies SET state = 'done' WHERE id = ?", (copy_id,))
    return saved


def _make_jpeg(source, dest, expected_hash):
    if files.hash_file(source) != expected_hash:
        raise files.ChangedError("This file changed after it was scanned. Scan again to pick up the new version.")
    try:
        looks.save_as_jpeg(source, dest)
    except Exception as e:  # the original was already copied, so nothing is lost
        if isinstance(e, OSError) and e.errno:
            raise
        raise OSError("A JPG couldn't be made of this photo. The original is copied as usual.") from e
    files.sync(dest)


def _is_damaged(row):
    """If exiftool couldn't make sense of a file, don't let it write there."""
    meta = json.loads(row["meta"])
    return "Error" in meta or "Unread" in meta


def forget_missing(library):
    """Allow files that have gone from the library to be copied again. Returns how many."""
    gone = [row["id"] for row in library.db.execute("SELECT id, dest FROM copies WHERE state = 'done'")
            if not os.path.lexists(files.os_path(library.path_of(row["dest"])))]
    with library.db as db:
        db.executemany("UPDATE copies SET state = 'undone' WHERE id = ?", [(id,) for id in gone])
    library.release_events()
    return len(gone)


def _date_taken(item):
    return datetime.fromisoformat(item.lead["date"])


def _set_modified(path, when):
    try:
        seconds = when.timestamp() if isinstance(when, datetime) else when
        os.utime(files.os_path(path), (seconds, seconds))
    except (OSError, OverflowError, ValueError):
        pass  # some drives can't store old dates; the photo itself is fine


def _new_tags(item, takeout):
    """Metadata to write: the date if we worked out a better one, and what Google kept in its .json."""
    lead, row = item.lead, item.file
    if row["kind"] == "sidecar" or not lead["date"] or lead["date_problem"]:
        return {}
    meta, when, tags = json.loads(row["meta"]), _date_taken(item), {}
    inside = dates.from_metadata(meta)
    video = row["kind"] == "video"
    # Videos store time in UTC, and paired files can be a moment apart, so allow those some slack.
    slack = timedelta(days=1) if video or row["id"] != lead["id"] else timedelta(0)
    guess = dates.Guess(when, lead["precision"], "")
    if inside and lead["precision"] != dates.SECOND and not dates.far_apart(inside, guess, timedelta(0)):
        pass  # the photo's own date fits, and says more than "June 2009"
    elif not inside or (inside.source == "digitized" and not video) or abs(inside.when - when) > slack:
        stamp = when.strftime("%Y:%m:%d %H:%M:%S")
        if video:
            tags["QuickTime:CreateDate"] = tags["XMP-exif:DateTimeOriginal"] = stamp
        else:
            tags["EXIF:DateTimeOriginal"] = tags["EXIF:CreateDate"] = stamp
        # XMP can say just "1985", so the uncertainty isn't lost.
        length = {dates.DAY: 10, dates.MONTH: 7, dates.YEAR: 4, dates.DECADE: 4}.get(lead["precision"])
        tags["XMP-photoshop:DateCreated"] = stamp[:length] if length else stamp
    if takeout:
        latitude, longitude = takeout.get("latitude"), takeout.get("longitude")
        if latitude and longitude and "GPSLatitude" not in meta and not video:
            tags |= {"EXIF:GPSLatitude": abs(latitude), "EXIF:GPSLatitudeRef": "N" if latitude >= 0 else "S",
                     "EXIF:GPSLongitude": abs(longitude), "EXIF:GPSLongitudeRef": "E" if longitude >= 0 else "W"}
        if takeout.get("description") and not (meta.get("Description") or meta.get("ImageDescription")):
            tags["XMP-dc:Description"] = takeout["description"]
    return tags


# --- Checking --------------------------------------------------------------

@dataclass
class CheckReport:
    found: int = 0            # photos and videos in the source folders
    safe: int = 0             # of those, how many are in the library, counting duplicates
    waiting: int = 0          # date needs checking
    not_copied: list = field(default_factory=list)
    unreadable: list = field(default_factory=list)    # (path, why)
    missing: list = field(default_factory=list)       # library files that are gone
    changed: list = field(default_factory=list)       # library files that differ from what was copied
    new: list = field(default_factory=list)           # added or changed in the source folders since the scan
    sources_gone: list = field(default_factory=list)  # source folders that can't be found
    left_out: list = field(default_factory=list)      # (path, why): not photos, as far as the app can tell

    @property
    def all_safe(self):
        """Every photo the app can see is in the library. left_out is still worth showing."""
        return bool(self.found) and not (self.waiting or self.not_copied or self.unreadable or self.missing
                                         or self.changed or self.new or self.sources_gone)


def check(library, plan, thorough=True, progress=lambda done, total, message: None):
    """Compare the source folders with what's really in the library.

    A quick check only looks at whether files exist; a thorough one reads every byte.
    """
    report, db = CheckReport(), library.db
    in_library = set()
    copies = db.execute("SELECT * FROM copies WHERE state = 'done' ORDER BY dest").fetchall()
    for i, row in enumerate(copies):
        progress(i, len(copies), "Checking the library")
        path = library.path_of(row["dest"])
        if not os.path.isfile(files.os_path(path)):
            report.missing.append(row["dest"])
            continue
        if not row["converted"]:  # a JPG made from a photo doesn't stand in for it
            in_library.add(row["original_hash"])
        if thorough:
            try:
                if files.hash_file(path) != row["final_hash"]:
                    report.changed.append(row["dest"])
            except OSError as e:
                report.unreadable.append((row["dest"], e.strerror or str(e)))
                in_library.discard(row["original_hash"])

    # Look at the source folders as they are now, not as they were when scanned.
    known = {row["path"]: row for row in db.execute("SELECT path, size, mtime, hash FROM files WHERE present")}
    unreadable = {}
    for source in library.sources():
        if not os.path.isdir(files.os_path(source)):
            report.sources_gone.append(source)
            continue
        found, notices = list_files(source)
        for _, path, _, size, mtime in found:
            row = known.get(path)
            if not row or (row["size"], row["mtime"]) != (size, mtime):
                report.new.append(path)
        for _, path, reason, message in notices:
            if reason in ("unreadable", "empty"):
                unreadable[path] = message
            elif reason != "system":
                report.left_out.append((path, message))
    new = set(report.new)
    unreadable |= {path: "Couldn't be read. Scan again to retry." for path, row in known.items()
                   if not row["hash"] and path not in new}

    waiting = {row["hash"] for row in plan.waiting}
    for row in db.execute("SELECT path, hash FROM files WHERE present AND kind != 'sidecar' ORDER BY path"):
        report.found += 1
        if row["hash"] in in_library:
            report.safe += 1
        elif row["hash"] in waiting:
            report.waiting += 1
        elif row["hash"]:
            report.not_copied.append(row["path"])
    report.not_copied += [item.file["path"] for item in plan.items if item.file["kind"] == "sidecar"]
    report.unreadable += sorted(unreadable.items())
    progress(len(copies), len(copies), "Checking the library")
    return report


# --- Undo ------------------------------------------------------------------

@dataclass
class UndoReport:
    removed: int = 0
    kept: list = field(default_factory=list)   # (library file, why it was left alone)


def undo_last(library, progress=lambda done, total, message: None):
    """Remove the copies made by the latest run, but only where the original still exists unharmed."""
    db, report = library.db, UndoReport()
    run = db.execute("""SELECT id FROM runs WHERE NOT undone AND EXISTS (SELECT 1 FROM copies WHERE run_id = runs.id
                        AND state = 'done') ORDER BY id DESC LIMIT 1""").fetchone()
    if not run:
        raise UserError("There's nothing to undo.")
    copies = db.execute("SELECT * FROM copies WHERE run_id = ? AND state = 'done' ORDER BY dest", (run["id"],)).fetchall()
    for source in library.sources():
        if not os.path.isdir(files.os_path(source)):
            raise UserError(f"Can't find {source}. Undo needs to see the originals first, so it never removes an only "
                            "copy. If they're on a drive, plug it in.")
    for i, row in enumerate(copies):
        progress(i, len(copies), "Undoing")
        try:
            if why := _why_keep(library, row):
                report.kept.append((row["dest"], why))
            else:
                report.removed += _remove_copy(library, row)
        except OSError as e:
            report.kept.append((row["dest"], e.strerror or str(e)))
    with db:
        db.execute("UPDATE runs SET undone = 1 WHERE id = ?", (run["id"],))
    library.release_events()
    _remove_empty_folders(library, copies)
    progress(len(copies), len(copies), "Undoing")
    return report


def _why_keep(library, row):
    """Why a file in the library shouldn't be removed, or None if it can be."""
    path = library.path_of(row["dest"])
    if not os.path.exists(files.os_path(path)):
        return None
    if files.hash_file(path) != row["final_hash"]:
        return "You've changed this file since it was copied."
    if not _original_is_safe(library, row):
        return "The original is gone or has changed, so this may be the only copy."
    return None


def _remove_copy(library, row):
    """Remove one copy that _why_keep has cleared. Returns whether there was a file to remove."""
    path = library.path_of(row["dest"])
    existed = os.path.exists(files.os_path(path))
    try:
        if existed:
            with library.db as db:
                db.execute("UPDATE copies SET state = 'undoing' WHERE id = ?", (row["id"],))
            os.unlink(files.os_path(path))
    except OSError:
        with library.db as db:
            db.execute("UPDATE copies SET state = 'done' WHERE id = ?", (row["id"],))
        raise
    with library.db as db:
        db.execute("UPDATE copies SET state = 'undone' WHERE id = ?", (row["id"],))
    return existed


def _remove_empty_folders(library, copies):
    folders = {library.path_of(row["dest"]).parent for row in copies}
    for folder in sorted(folders, key=lambda f: len(f.parts), reverse=True):
        while folder != library.folder:
            try:
                os.rmdir(files.os_path(folder))  # only ever removes empty folders
            except OSError:
                break
            folder = folder.parent


def _original_is_safe(library, row):
    """The original must be a real, separate file: a link to the library's copy would die with it."""
    source = row["source_path"]
    try:
        real = Path(os.path.realpath(source))
        return not real.is_relative_to(library.folder) \
            and not os.path.samefile(files.os_path(source), files.os_path(library.path_of(row["dest"]))) \
            and files.hash_file(source) == row["original_hash"]
    except OSError:
        return False


# --- Moving ----------------------------------------------------------------

@dataclass
class MoveReport:
    moved: int = 0
    kept: list = field(default_factory=list)    # (library file, why it stayed where it was)
    failed: list = field(default_factory=list)  # (path, why)


def move_misplaced(library, plan, progress=lambda done, total, message: None):
    """Put photos in the library where they belong now, after a date, album or setting changed.

    Done by removing each copy and copying again from the original, as the date saved inside may
    need to change too. A photo stays where it is unless its original is still there and unharmed.
    """
    db, report = library.db, MoveReport()
    needed = sum(row["size"] for row in plan.misplaced) + SPARE_BYTES
    if shutil.disk_usage(library.folder).free < needed:
        raise UserError("There isn't enough free space on the library's drive to move photos safely.")
    leads, removed = set(), []
    try:
        for i, lead in enumerate(plan.misplaced):
            progress(i, len(plan.misplaced), "Checking the originals")
            hashes = {lead["hash"], *(row["hash"] for row in plan.already_done if row["kind"] != "sidecar" and row["lead"] == lead["hash"])}
            unit = [row for h in hashes for row in db.execute("SELECT * FROM copies WHERE state = 'done' AND lead_hash IS NULL AND original_hash = ?", (h,))]
            sidecars = {row["hash"] for row in plan.already_done if row["kind"] == "sidecar" and row["lead"] == lead["hash"]}
            unit += [row for row in db.execute("SELECT * FROM copies WHERE state = 'done' AND lead_hash = ?", (lead["hash"],))
                     if row["original_hash"] in sidecars]  # one that no longer goes with this photo stays where it is
            try:
                if why := next(filter(None, (_why_keep(library, row) for row in unit)), None):
                    report.kept.append((unit[0]["dest"], why))
                    continue
                for row in unit:
                    _remove_copy(library, row)
                    removed.append(row)
            except OSError as e:
                report.kept.append((unit[0]["dest"], e.strerror or str(e)))
                continue
            leads.add(lead["hash"])
    finally:  # even if stopped, what was removed goes straight back
        library.release_events()
        if leads:
            put_back = {row["original_hash"] if row["converted"] else (row["lead_hash"], row["original_hash"])
                        for row in removed if row["converted"] or row["lead_hash"]}
            again = Plan(items=[item for item in make_plan(library, put_back).items if item.lead["hash"] in leads])
            copied = copy_plan(library, again, lambda done, total, message: None)
            failed = {path for path, _ in copied.failed}
            report.failed = copied.failed
            report.moved = len(leads - {item.lead["hash"] for item in again.items if item.file["path"] in failed})
            _remove_empty_folders(library, removed)
    progress(len(plan.misplaced), len(plan.misplaced), "Moving")
    return report
