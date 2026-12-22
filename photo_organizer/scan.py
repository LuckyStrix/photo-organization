"""Finds every photo and records what's known about it. Never changes the source folders."""

import json
import os
import re
import stat
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from . import albums, dates, files
from .exiftool import ExifTool
from .library import UserError

SYSTEM_FILES = {"thumbs.db", "ehthumbs.db", "desktop.ini", ".ds_store", "picasa.ini", ".picasa.ini", ".nomedia"}
SYSTEM_FOLDERS = {"$recycle.bin", "system volume information", "@eadir", "__macosx", "lost+found"}
BATCH = 100


def scan(library, progress=lambda done, total, message: None):
    """Look through every source folder. Unchanged files are not read again."""
    sources = library.sources()
    if not sources:
        raise UserError("Add a folder of photos first.")
    for source in sources:  # check all first: a missing drive must not look like deleted photos
        if not os.path.isdir(files.os_path(source)):
            raise UserError(f"Can't find {source}. If it's on a drive, check that it's plugged in.")
    for i, source in enumerate(sources):
        progress(i, len(sources), "Looking for photos")
        _find_files(library, source)
    _read_files(library, progress)
    group_files(library)
    update_dates(library)


def _find_files(library, source):
    found, notices = [], []

    def note(path, reason, message):
        text = str(path).encode("utf-8", "replace").decode("utf-8")
        notices.append((source, text, reason, message))

    folders = [Path(source)]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(files.os_path(folder)) as listing:
                entries = sorted(listing, key=lambda e: e.name)
        except OSError as e:
            note(folder, "unreadable", f"Couldn't open this folder: {e.strerror}")
            continue
        for entry in entries:
            path = folder / entry.name
            try:
                if entry.is_symlink() or entry.is_junction():
                    note(path, "link", "This is a shortcut to somewhere else, so it was skipped.")
                elif entry.is_dir():
                    if entry.name.lower() in SYSTEM_FOLDERS or entry.name.startswith("."):
                        note(path, "system", "Hidden or system folder")
                    elif path != library.folder:
                        folders.append(path)
                elif entry.name.lower() in SYSTEM_FILES or entry.name.startswith("._"):
                    note(path, "system", "System file")
                elif not (kind := files.kind(path)):
                    note(path, "other", "Not a photo or video")
                elif not files.name_is_usable(path):
                    note(path, "unreadable", "The name has damaged characters. Rename it, then scan again.")
                else:
                    info = entry.stat()
                    if not stat.S_ISREG(info.st_mode):
                        note(path, "system", "Not a regular file")
                    elif info.st_size == 0:
                        note(path, "empty", "This file is empty (0 bytes), so there's no photo to save.")
                    else:
                        found.append((source, str(path), kind, info.st_size, info.st_mtime))
            except OSError as e:
                note(path, "unreadable", f"Couldn't read this: {e.strerror}")

    with library.db as db:
        db.execute("UPDATE files SET present = 0 WHERE source = ?", (source,))
        db.execute("DELETE FROM notices WHERE source = ?", (source,))
        db.executemany("INSERT INTO notices VALUES (?, ?, ?, ?)", notices)
        # Clearing the hash of a changed file is what makes _read_files read it again.
        db.executemany("""
            INSERT INTO files (source, path, kind, size, mtime) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (path) DO UPDATE SET present = 1, source = excluded.source,
                hash = CASE WHEN size = excluded.size AND mtime = excluded.mtime THEN hash END,
                size = excluded.size, mtime = excluded.mtime""", found)


def _read_files(library, progress):
    db = library.db
    waiting = db.execute("SELECT id, source, path, kind FROM files WHERE present AND hash IS NULL ORDER BY path").fetchall()
    with ExifTool() as exiftool:
        for start in range(0, len(waiting), BATCH):
            batch = waiting[start:start + BATCH]
            progress(start, len(waiting), "Reading photos")
            details = exiftool.read([row["path"] for row in batch if not row["path"].lower().endswith((".json", ".aae"))])
            with db:
                for row in batch:
                    meta = details.get(row["path"], {})
                    if row["path"].lower().endswith(".json"):
                        meta = _read_takeout(row["path"])
                    try:
                        digest = files.hash_file(row["path"])
                    except OSError as e:
                        db.execute("INSERT INTO notices VALUES (?, ?, 'unreadable', ?)",
                                   (row["source"], row["path"], f"Couldn't read this file: {e.strerror}"))
                        continue
                    db.execute("UPDATE files SET hash = ?, meta = ? WHERE id = ?", (digest, json.dumps(meta), row["id"]))
    progress(len(waiting), len(waiting), "Reading photos")


def _read_takeout(path):
    """The useful parts of a Google Takeout .json, or {} if it's something else."""
    try:
        with open(files.os_path(path), encoding="utf-8") as f:
            data = json.load(f)
        taken = int(data["photoTakenTime"]["timestamp"])
        geo = data.get("geoData") or {}
        return {"taken": taken, "latitude": geo.get("latitude"), "longitude": geo.get("longitude"),
                "description": data.get("description") or ""}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


# --- Files that belong together --------------------------------------------

def group_files(library):
    """Pair Live Photos, RAW+JPEG and sidecars with the photo they belong to."""
    folders = defaultdict(list)
    for row in library.db.execute("SELECT * FROM files WHERE present AND hash IS NOT NULL ORDER BY path"):
        folders[os.path.dirname(row["path"])].append(row)
    leads = {}
    for rows in folders.values():
        leads.update(_pair(rows))
    with library.db as db:
        db.execute("UPDATE files SET lead_id = NULL")
        db.executemany("UPDATE files SET lead_id = ? WHERE id = ?", [(lead, id) for id, lead in leads.items()])


def _pair(rows):
    """{file id: id of the file it follows} for the files of one folder."""
    media = sorted((r for r in rows if r["kind"] != "sidecar"), key=lambda r: (files.rank(r["path"]), r["path"]))
    by_stem, by_name, leads = {}, {}, {}
    for row in media:
        path = Path(row["path"])
        by_name[path.name.lower()] = row
        lead = by_stem.setdefault(path.stem.lower(), row)
        if files.rank(lead["path"]) < files.rank(path) and _same_moment(lead, row):
            leads[row["id"]] = lead["id"]
    for row in rows:
        if row["kind"] == "sidecar" and (owner := _sidecar_owner(Path(row["path"]), by_name, by_stem)):
            leads[row["id"]] = leads.get(owner["id"], owner["id"])
    return leads


def _same_moment(a, b):
    first, second = (dates.from_metadata(json.loads(r["meta"])) for r in (a, b))
    return not (first and second and dates.far_apart(first, second, timedelta(days=1)))


def _sidecar_owner(path, by_name, by_stem):
    stem = path.stem.lower()
    if path.suffix.lower() == ".json":
        # Google writes IMG_1.jpg.json, IMG_1.jpg.supplemental-metadata.json (sometimes cut
        # short), and puts the number of a repeated name last: IMG_1.jpg(2).json is for IMG_1(2).jpg.
        number = re.search(r"\(\d+\)$", stem)
        stem = re.sub(r"\(\d+\)$", "", stem)
        stem = re.sub(r"(\.\w{2,4})\.s[a-z-]*$", r"\1", stem)
        if number:
            base, dot, ext = stem.rpartition(".")
            stem = f"{base}{number[0]}{dot}{ext}" if dot else stem + number[0]
        if stem in by_name:
            return by_name[stem]
        if len(path.stem) >= 45:  # Google cuts long names short
            matches = [row for name, row in by_name.items() if name.startswith(stem)]
            return matches[0] if len(matches) == 1 else None
        return by_stem.get(stem)
    # IMG_1.jpg.xmp, IMG_1.xmp, and Apple's IMG_E1.aae for the edited IMG_E1 or original IMG_1
    return by_name.get(stem) or by_stem.get(stem) or by_stem.get(stem.replace("img_e", "img_", 1))


# --- Dates -----------------------------------------------------------------

def takeout_by_file(library):
    """{file id: Google Takeout data}, including for the edited versions, which don't get their own."""
    rows = library.db.execute("SELECT id, path, kind, lead_id, meta FROM files WHERE present AND hash IS NOT NULL").fetchall()
    result = {r["lead_id"]: meta for r in rows
              if r["kind"] == "sidecar" and r["lead_id"] and "taken" in (meta := json.loads(r["meta"]))}
    by_path = {r["path"].lower(): r["id"] for r in rows}
    for row in rows:
        original = re.sub(r"-edited(?=(\(\d+\))?\.\w+$)", "", row["path"].lower())
        if original != row["path"].lower() and (match := result.get(by_path.get(original))):
            result.setdefault(row["id"], match)
    return result


def update_dates(library):
    """Work out every date again. Quick, so call it whenever an answer or a setting changes."""
    db = library.db
    fixes = db.execute("SELECT * FROM clock_fixes ORDER BY id DESC").fetchall()
    takeout = takeout_by_file(library)
    rows = [dict(r) for r in db.execute("SELECT * FROM files WHERE present AND hash IS NOT NULL ORDER BY path")]
    sidecar_meta = {}  # cameras put a video's date in its .thm, and photo editors use .xmp
    for row in rows:
        row["meta"] = json.loads(row["meta"])
        if row["kind"] == "sidecar" and row["lead_id"] and dates.from_metadata(row["meta"]):
            sidecar_meta.setdefault(row["lead_id"], row["meta"])
    media = [row for row in rows if row["kind"] != "sidecar"]
    inside = defaultdict(list)  # folder: the dates inside its photos, at any depth
    for row in media:
        if not dates.from_metadata(row["meta"]) and row["id"] in sidecar_meta:
            row["meta"] = sidecar_meta[row["id"]] | row["meta"]
        if guess := dates.trusted_date(row["meta"]):
            for parent in Path(row["path"]).parents:
                inside[parent].append(guess)

    updates, folder_names = [], {}
    for row in media:
        if row["user_date"]:
            updates.append((row["user_date"], row["user_precision"], "user", None, row["id"]))
            continue
        path, source = Path(row["path"]), Path(row["source"])
        if path.parent not in folder_names:
            parents = [p for p in path.parents if p.is_relative_to(source)]
            folder_names[path.parent] = dates.without_misleading_years(
                [p.name for p in parents], [inside[p] for p in parents])
        guess, problem = dates.resolve(path.name, folder_names[path.parent], row["meta"], row["mtime"],
                                       takeout.get(row["id"]), fixes, library.settings.flag_date_conflicts)
        updates.append((guess and guess.when.isoformat(), guess and guess.precision, guess and guess.source,
                        problem, row["id"]))
    with db:
        db.executemany("UPDATE files SET date = ?, precision = ?, date_source = ?, date_problem = ? WHERE id = ?", updates)
    albums.preselect(library)


def set_date(library, file_ids, when, precision):
    """Record the user's answer. For 'about 1985', use datetime(1985, 1, 1) and 'year'."""
    if precision not in dates.PRECISIONS:
        raise ValueError(precision)
    with library.db as db:
        db.executemany("UPDATE files SET user_date = ?, user_precision = ? WHERE id = ?",
                       [(when.isoformat(), precision, id) for id in file_ids])
    update_dates(library)


def accept_dates(library, file_ids):
    """'Your best guess is fine' for these files."""
    with library.db as db:
        db.executemany("UPDATE files SET user_date = date, user_precision = precision "
                       "WHERE id = ? AND date IS NOT NULL", [(id,) for id in file_ids])
    update_dates(library)


def fix_clock(library, camera, first, last, shift):
    """Move every photo this camera dated between first and last by the same amount."""
    with library.db as db:
        db.execute("INSERT INTO clock_fixes (camera, first, last, seconds) VALUES (?, ?, ?, ?)",
                   (camera, first.isoformat(), last.isoformat(), int(shift.total_seconds())))
    update_dates(library)


def needs_help(library):
    """Photos whose date a person should look at."""
    return library.db.execute("""
        SELECT id, path, date, precision, date_problem FROM files
        WHERE present AND date_problem IS NOT NULL AND lead_id IS NULL ORDER BY path""").fetchall()
