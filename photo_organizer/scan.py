"""Finds every photo and records what's known about it. Never changes the source folders."""

import json
import os
import re
import stat
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from . import albums, dates, files, looks
from .exiftool import ExifTool
from .library import UserError, is_library

SYSTEM_FILES = {"thumbs.db", "ehthumbs.db", "desktop.ini", ".ds_store", "picasa.ini", ".picasa.ini", ".nomedia"}
SYSTEM_FOLDERS = {"$recycle.bin", "system volume information", "@eadir", "__macosx", "lost+found", ".thumbnails",
                  ".cache", ".trash", ".trashes", ".spotlight-v100", ".fseventsd", ".git"}
BATCH = 100


def scan(library, progress=lambda done, total, message: None):
    """Look through every source folder. Unchanged files are not read again."""
    sources = library.sources()
    if not sources:
        raise UserError("Add a folder of photos first.")
    for source in sources:  # check all first: a missing drive must not look like deleted photos
        if not os.path.isdir(files.os_path(source)):
            raise UserError(f"Can't find {source}. If it's on a drive, check that it's plugged in. "
                            "If it has moved for good, remove it from the list of folders.")
    listings = {}
    for i, source in enumerate(sources):
        progress(i, len(sources), "Looking for photos")
        listings[source] = found, _ = list_files(source)
        if not found and source != library.settings.incoming and library.db.execute("SELECT 1 FROM files WHERE present AND source = ?", (source,)).fetchone():
            raise UserError(f"{source} had photos before, but now looks empty. If it's on a drive, check that it's "
                            "plugged in. If you emptied it on purpose, remove it from the list of folders.")
    with ExifTool() as exiftool:
        exiftool.check()
        library.scan_finished = False
        for source, (found, notices) in listings.items():
            _record_files(library, source, found, notices)
        _read_files(library, exiftool, progress)
    group_files(library)
    update_dates(library)
    library.scan_finished = True
    settings = library.settings
    if settings.find_damaged or settings.find_similar or settings.find_junk or settings.use_ai:
        looks.look_at_all(library, progress)  # last, as it's slow and everything else works without it


def list_files(source):
    """What's in a source folder now: (photos as database rows, notices about everything else)."""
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
        if is_library(folder):
            note(folder, "library", "This is a tidy library made by this app, so it was skipped.")
            continue
        for entry in entries:
            path = folder / entry.name
            try:
                if entry.is_symlink() or entry.is_junction():
                    note(path, "link", "This is a shortcut to somewhere else, so it was skipped.")
                elif entry.is_dir():
                    if entry.name.lower() in SYSTEM_FOLDERS or entry.name.lower().startswith(".trash-"):
                        note(path, "system", "System folder")
                    else:  # including hidden ones: Picasa kept originals in .picasaoriginals
                        folders.append(path)
                elif entry.name.lower() in SYSTEM_FILES or entry.name.startswith("._"):
                    note(path, "system", "System file")
                elif entry.name.lower().endswith(".icloud"):
                    note(path, "unreadable", "This photo is still in iCloud. Download it to this computer, then scan again.")
                elif entry.name.lower().endswith(".zip"):
                    note(path, "zip", "Photos inside a .zip file can't be seen until it's unpacked. The app can do that for you.")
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
    return found, notices


def _record_files(library, source, found, notices):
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


def _read_files(library, exiftool, progress):
    db = library.db
    waiting = db.execute("""SELECT id, source, path, kind FROM files WHERE present
                            AND (hash IS NULL OR meta LIKE '%"Unread"%') ORDER BY path""").fetchall()
    if waiting:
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
                "description": data.get("description") or "",
                "uploaded": int((data.get("creationTime") or {}).get("timestamp") or 0)}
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
    """Files can share a name by chance: every memory card has an IMG_0001."""
    first, second = (dates.from_metadata(json.loads(r["meta"])) for r in (a, b))
    if first and second:
        return not dates.far_apart(first, second, timedelta(days=1))
    if a["kind"] == b["kind"] == "image":
        return False
    return abs(a["mtime"] - b["mtime"]) <= 86400


def _sidecar_owner(path, by_name, by_stem):
    stem = path.stem.lower()
    if path.suffix.lower() == ".json":
        # Google writes IMG_1.jpg.json, IMG_1.jpg.supplemental-metadata.json (sometimes cut
        # short), and puts the number of a repeated name last: IMG_1.jpg(2).json is for IMG_1(2).jpg.
        number = re.search(r"\(\d+\)$", stem)
        stem = re.sub(r"\(\d+\)$", "", stem).rstrip(".")
        cut_short = stem
        stem = re.sub(r"(\.\w{2,4})\.s[a-z-]*$", r"\1", stem)
        if number:
            base, dot, ext = stem.rpartition(".")
            stem = f"{base}{number[0]}{dot}{ext}" if dot else stem + number[0]
        if stem in by_name:
            return by_name[stem]
        if len(path.stem) >= 45:  # Google cuts long names short
            matches = [row for name, row in by_name.items() if name.startswith(cut_short)]
            return matches[0] if len(matches) == 1 else None
        return by_stem.get(stem)
    # IMG_1.jpg.xmp, IMG_1.xmp, and Apple's IMG_E1.aae for the edited IMG_E1 or original IMG_1
    return by_name.get(stem) or by_stem.get(stem) or by_stem.get(stem.replace("img_e", "img_", 1))


# --- Dates -----------------------------------------------------------------

def takeout_by_file(library):
    """{file id: Google Takeout data}, including for the edited versions, which don't get their own."""
    rows = library.db.execute("SELECT id, path, kind, lead_id, hash, meta FROM files WHERE present AND hash IS NOT NULL").fetchall()
    result = {r["lead_id"]: meta for r in rows
              if r["kind"] == "sidecar" and r["lead_id"] and "taken" in (meta := json.loads(r["meta"]))}
    by_path = {r["path"].lower(): r["id"] for r in rows}
    for row in rows:
        original = re.sub(r"-(edited|bearbeitet|modifié|editado|modificato|bewerkt)(?=(\(\d+\))?\.\w+$)", "", row["path"].lower())
        if original != row["path"].lower() and (match := result.get(by_path.get(original))):
            result.setdefault(row["id"], match)
    by_hash = {row["hash"]: result[row["id"]] for row in rows if row["id"] in result}  # identical copies share it
    return {row["id"]: by_hash[row["hash"]] for row in rows if row["hash"] in by_hash}


def update_dates(library):
    """Work out every date again. Quick, so call it whenever an answer or a setting changes."""
    db = library.db
    fixes = db.execute("SELECT * FROM clock_fixes ORDER BY id DESC").fetchall()
    takeout = takeout_by_file(library)
    rows = [dict(r) for r in db.execute("SELECT * FROM files WHERE present AND hash IS NOT NULL ORDER BY path")]
    thumbs, xmp_dates = {}, {}  # cameras put a video's details in a .thm, and photo editors put corrections in an .xmp
    for row in rows:
        row["meta"] = json.loads(row["meta"])
        if row["kind"] == "sidecar" and row["lead_id"] and (guess := dates.from_metadata(row["meta"])):
            if row["path"].lower().endswith(".thm"):
                thumbs[row["lead_id"]] = row["meta"]
            else:
                xmp_dates[row["lead_id"]] = replace(guess, source="xmp")
    media = [row for row in rows if row["kind"] != "sidecar"]
    resets, neighbours = defaultdict(list), defaultdict(list)
    for row in media:
        if row["id"] in thumbs and not dates.from_metadata(row["meta"]):
            row["meta"] = {**row["meta"], **thumbs[row["id"]]}
        if dates.clock_was_reset(row["meta"], row["kind"] == "video"):
            if camera := dates.camera_name(row["meta"]):
                resets[camera].append(dates.from_metadata(row["meta"]).when)
        if (taken := dates.from_metadata(row["meta"])) and not dates.is_scan(row["meta"]):
            neighbours[os.path.dirname(row["path"])].append(taken)
    answers = {row["hash"]: row for row in db.execute("SELECT * FROM answers")}
    updates, by_hash = [], defaultdict(list)
    for row in media:
        if answer := answers.get(row["hash"]):
            updates.append((answer["date"], answer["precision"], "user", None, row["id"]))
            continue
        path, source = Path(row["path"]), Path(row["source"])
        folders = [p.name for p in path.parents if p.is_relative_to(source)]
        guess, problem = dates.resolve(
            path.name, folders, row["meta"], row["mtime"], takeout.get(row["id"]), fixes,
            library.settings.flag_date_conflicts, xmp_dates.get(row["id"]), resets.get(dates.camera_name(row["meta"]), ()))
        if guess and guess.source == "folder" and not problem and library.settings.flag_date_conflicts:
            nearby = neighbours[str(path.parent)]
            if sum(dates.far_apart(guess, taken, dates.FOLDER_SLACK) for taken in nearby) > len(nearby) / 2:
                problem = f"The folder's name says {guess.describe()}, but most photos in it have other dates."
        if guess:
            by_hash[row["hash"]].append(guess)
        updates.append((guess and guess.when.isoformat(), guess and guess.precision, guess and guess.source,
                        problem, row["id"]))
    if library.settings.flag_date_conflicts:
        torn = {row["id"] for row in media
                if any(dates.far_apart(by_hash[row["hash"]][0], g, dates.FOLDER_SLACK) for g in by_hash[row["hash"]][1:])}
        updates = [(*u[:3], u[3] or "Identical copies of this are in folders that suggest different dates.", u[4])
                   if u[4] in torn else u for u in updates]
    with db:
        db.executemany("UPDATE files SET date = ?, precision = ?, date_source = ?, date_problem = ? WHERE id = ?", updates)
    albums.preselect(library)


def set_date(library, file_ids, when, precision):
    """Record the user's answer. For 'about 1985', use datetime(1985, 1, 1) and 'year'."""
    if precision not in dates.PRECISIONS:
        raise ValueError(precision)
    if not dates.is_possible(when):
        raise UserError(f"{when.year} can't be when a photo was taken.")
    with library.db as db:
        db.executemany("INSERT OR REPLACE INTO answers SELECT hash, ?, ? FROM files WHERE id = ? AND hash IS NOT NULL",
                       [(when.isoformat(), precision, id) for id in file_ids])
    update_dates(library)


def accept_dates(library, file_ids):
    """'Your best guess is fine' for these files."""
    with library.db as db:
        db.executemany("INSERT OR REPLACE INTO answers SELECT hash, date, precision FROM files "
                       "WHERE id = ? AND date IS NOT NULL AND hash IS NOT NULL", [(id,) for id in file_ids])
    update_dates(library)


def fix_clock(library, camera, first, last, shift):
    """Move every photo this camera dated between first and last by the same amount."""
    with library.db as db:
        db.execute("INSERT INTO clock_fixes (camera, first, last, seconds) VALUES (?, ?, ?, ?)",
                   (camera, first.isoformat(), last.isoformat(), int(shift.total_seconds())))
    update_dates(library)


def cameras(library):
    """Cameras whose clock could be corrected, with the dates they gave: {name: [photo rows with "taken" added]}."""
    result = defaultdict(list)
    for row in library.db.execute("SELECT id, path, date, precision, date_source, date_problem, meta, min(path) FROM files WHERE present "
                                  "AND kind IN ('image', 'raw', 'video') AND lead_id IS NULL AND hash IS NOT NULL GROUP BY hash"):
        meta = json.loads(row["meta"])
        taken, camera = dates.from_metadata(meta), dates.camera_name(meta)
        if taken and camera and not dates.is_scan(meta, Path(row["path"]).name):
            result[camera].append({**dict(row), "taken": taken.when})
    return {camera: sorted(rows, key=lambda r: (r["taken"], r["path"])) for camera, rows in sorted(result.items())}


def same_stretch(rows, id):
    """The photos around one, up to the first gap of over a month. A clock often goes wrong part way through."""
    at = next(i for i, row in enumerate(rows) if row["id"] == id)
    first = last = at
    while first and rows[first]["taken"] - rows[first - 1]["taken"] <= dates.FOLDER_SLACK:
        first -= 1
    while last < len(rows) - 1 and rows[last + 1]["taken"] - rows[last]["taken"] <= dates.FOLDER_SLACK:
        last += 1
    return rows[first:last + 1]


def remove_clock_fix(library, id):
    with library.db as db:
        db.execute("DELETE FROM clock_fixes WHERE id = ?", (id,))
    update_dates(library)


def needs_help(library):
    """Photos whose date a person should look at. Identical copies are asked about once."""
    return library.db.execute("""
        SELECT id, min(path) path, date, precision, date_problem FROM files
        WHERE present AND date_problem IS NOT NULL AND lead_id IS NULL
        AND hash NOT IN (SELECT hash FROM files WHERE present AND hash IS NOT NULL AND kind != 'sidecar' AND date_problem IS NULL)
        AND hash NOT IN (SELECT hash FROM decisions WHERE choice = 'aside')
        GROUP BY hash ORDER BY path""").fetchall()
