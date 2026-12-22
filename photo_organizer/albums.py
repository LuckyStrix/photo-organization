"""Albums: named groups of photos that get their own folder.

An event (a trip, a birthday) is filed by its date. A subject (a car, a pet, a craft) is filed
by its name, either inside each year or in one folder covering every year. An album is made of
the user's old folders, including everything inside them, and of photos picked by their dates.
"""

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from . import dates
from .library import UserError

EVENT, SUBJECT = "event", "subject"
TYPES = (EVENT, SUBJECT)


def albums(library):
    """Every album, with its old folders and the number of photos picked for it."""
    folders = defaultdict(list)
    for row in library.db.execute("SELECT path, album_id FROM album_folders WHERE album_id IS NOT NULL ORDER BY path"):
        folders[row["album_id"]].append(row["path"])
    picked = {row["album_id"]: row["n"] for row in library.db.execute("""SELECT album_id, count(*) n FROM album_photos
              WHERE hash IN (SELECT hash FROM files WHERE present) GROUP BY album_id""")}
    return [{**dict(row), "folders": folders[row["id"]], "picked": picked.get(row["id"], 0)} for row in library.db.execute("SELECT * FROM albums ORDER BY name, id")]


def candidates(library):
    """Old folders whose names mean something, for the user to choose from."""
    chosen = {row["path"]: row["album_id"] for row in library.db.execute("SELECT * FROM album_folders")}
    found = defaultdict(list)
    for row in library.db.execute("SELECT source, path, date, date_problem FROM files WHERE present AND kind != 'sidecar'"):
        folder, source = Path(row["path"]).parent, Path(row["source"])
        found[str(folder)].append(row)
        while folder != source:  # "Beach Trip/2009-06-14/IMG_1.JPG" belongs to the beach trip too
            folder = folder.parent
            found[str(folder)].append(row)
    result = []
    for folder, rows in sorted(found.items()):
        name = Path(folder).name
        if label := dates.folder_label(name):
            known = sorted(r["date"] for r in rows if r["date"] and not r["date_problem"])
            named = dates.parse_folder(name)[0]
            if named and named.precision == dates.YEAR and not named.until and known and \
                    not any(date[:4] == str(named.when.year) for date in known):
                label = name  # the year isn't when these were taken, so it's part of the name
            result.append({"path": folder, "label": label, "photos": len(rows), "album_id": chosen.get(folder),
                           "answered": folder in chosen, "looks_like_event": _looks_like_event(name, named, known),
                           "first": known[0][:10] if known else None, "last": known[-1][:10] if known else None})
    return result


def _looks_like_event(name, named, known):
    """A name with a month or day is an event, even if its photos' dates are still in question.

    A bare year needs photos that agree, as "1968 Mustang" may not be about when they were taken.
    """
    if not named or not dates.dates_photos(name):
        return False
    if named.until or named.precision not in (dates.YEAR, dates.DECADE):
        return True
    first, last = (day.isoformat() for day in (named.span()[0] - dates.FOLDER_SLACK, named.span()[1] + dates.FOLDER_SLACK))
    return bool(known) and sum(first <= date <= last for date in known) > len(known) / 2


def preselect(library):
    """Make an event of each dated, named folder the user hasn't decided about yet."""
    if not library.settings.preselect_events:
        return
    existing, by_folder = {}, {}
    for album in albums(library):
        for path in album["folders"]:
            by_folder[path] = album
            if album["type"] == EVENT:
                existing[_identity(path)] = album["id"]
    for folder in candidates(library):
        path = folder["path"]
        mine = by_folder.get(path)
        if mine and mine["auto"] and not mine["folder"] and mine["folders"][0] == path and mine["name"] != folder["label"]:
            with library.db as db:  # the app named it, so the app may name it better
                db.execute("UPDATE albums SET name = ? WHERE id = ?", (folder["label"], mine["id"]))
        outer = next((by_folder[str(p)] for p in Path(path).parents if str(p) in by_folder), None)
        if folder["looks_like_event"] and not folder["answered"] and (not outer or outer["auto"]):
            if album_id := existing.get(_identity(path)):  # "Backup/2010-07 Lake Trip" is the same event
                assign(library, [path], album_id, auto=True)
            else:
                existing[_identity(path)] = create(library, [path], folder["label"], auto=True)


def _identity(path):
    name = Path(path).name
    return dates.folder_label(name).casefold(), dates.parse_folder(name)[0]


# --- Suggestions -----------------------------------------------------------

EVENT_SIZE = 15  # fewer photos than this aren't worth a folder of their own, unless the user says so


def suggest_events(library, plan):
    """Runs of days with far more photos than usual, for photos that aren't in an album: [{day: rows}], latest first.

    "Usual" is judged from the three months either side. So a weekend away stands out both for someone
    who rarely takes photos and for someone who takes a few every day.
    """
    if not library.settings.suggest_events or library.settings.layout != "albums":
        return []
    refused = {row["hash"] for row in library.db.execute("SELECT hash FROM album_photos WHERE album_id IS NULL")}
    counts, free = Counter(), defaultdict(list)
    for row in [item.file for item in plan.items if not item.converted] + plan.already_done:
        if row["kind"] == "sidecar" or row["lead_id"] or row["aside"] or row["precision"] != dates.SECOND or row["date_problem"] \
                or row["date_source"] in ("modified", "uploaded") or dates.is_scan(json.loads(row["meta"]), Path(row["path"]).name):
            continue
        day = (datetime.fromisoformat(row["date"]) - timedelta(hours=4)).date()  # a party after midnight is still the same day
        counts[day] += 1
        if not row["album"] and row["hash"] not in refused:
            free[day].append(row)

    usual = {}
    for day in free:
        nearby = [counts.get(day + timedelta(days=n), 0) for n in range(-90, 91)]
        used = [n for n, count in enumerate(nearby) if count]
        nearby = nearby[used[0]:used[-1] + 1]  # the time before someone's first photo says nothing about their habits
        usual[day] = median(nearby + [0] * (60 - len(nearby)))  # but a lone trip is still unusual

    runs, last_busy = [], None
    for day in sorted(day for day in free if len(free[day]) > 2 * usual[day]):
        busy = len(free[day]) >= max(5, 3 * usual[day])
        if runs and ((day - runs[-1][-1]).days == 1 or busy and last_busy == day - timedelta(days=2)):
            runs[-1].append(day)  # quieter days count too, if they're right beside: people take fewer photos going home
        else:
            runs.append([day])
        last_busy = day if busy else last_busy
    runs = [run for run in runs if any(len(free[day]) >= max(5, 3 * usual[day]) for day in run)]
    result = []
    for run in runs:
        days = {day: sorted(free[day], key=lambda row: row["date"]) for day in sorted(free) if run[0] <= day <= run[-1]}
        if sum(map(len, days.values())) >= EVENT_SIZE:
            result.append(days)
    return result[::-1]


def likely_name(rows):
    """The old folder's name, if most of the photos share one that means something."""
    def label(row):  # "Beach trip/100CANON/IMG_1.JPG" is from the beach trip
        folders = [p.name for p in Path(row["path"]).parents if p != Path(row["source"]) and p.is_relative_to(row["source"])]
        return next(filter(None, map(dates.folder_label, folders)), "")
    names = Counter(map(label, rows))
    name, count = names.most_common(1)[0]
    return name if name and count > len(rows) / 2 else ""


# --- Changes ---------------------------------------------------------------

def create(library, folders, name, type=EVENT, by_year=True, auto=False):
    """Make an album from old folders, taking them out of any other album. Returns its number."""
    _check(name, type)
    with library.db as db:
        album_id = db.execute("INSERT INTO albums (name, type, by_year, auto) VALUES (?, ?, ?, ?)",
                              (name.strip(), type, by_year, auto)).lastrowid
    assign(library, folders, album_id, auto)
    return album_id


def create_from_photos(library, ids, name):
    """Make an event from picked photos. Returns its number."""
    _check(name, EVENT)
    if not ids:
        raise UserError("Pick at least one photo.")
    with library.db as db:
        album_id = db.execute("INSERT INTO albums (name, type) VALUES (?, ?)", (name.strip(), EVENT)).lastrowid
        _pick(db, ids, album_id)
    return album_id


def add_photos(library, ids, album_id):
    """Put picked photos in an album. Use None for "these aren't an event", which is remembered."""
    if album_id is not None:
        get(library, album_id)
    with library.db as db:
        _pick(db, ids, album_id)
        if album_id is not None:
            db.execute("UPDATE albums SET auto = 0 WHERE id = ?", (album_id,))


def _pick(db, ids, album_id):
    db.executemany("INSERT OR REPLACE INTO album_photos SELECT hash, ? FROM files WHERE id = ? AND hash IS NOT NULL",
                   [(album_id, id) for id in ids])


def remove(library, album_id):
    """This isn't an album. Remembered, so that it isn't suggested again. The photos aren't touched."""
    get(library, album_id)
    with library.db as db:
        db.execute("UPDATE album_folders SET album_id = NULL WHERE album_id = ?", (album_id,))
        db.execute("UPDATE album_photos SET album_id = NULL WHERE album_id = ?", (album_id,))
        db.execute("DELETE FROM albums WHERE id = ?", (album_id,))


def assign(library, folders, album_id, auto=False):
    """Put old folders in an album. Use None for "this isn't an album", which is remembered."""
    if album_id is not None:
        get(library, album_id)
    with library.db as db:
        if album_id is not None and not auto:
            # An album includes everything inside its folders, so take over what the app chose there by itself.
            db.execute("UPDATE albums SET auto = 0 WHERE id = ?", (album_id,))
            chosen = db.execute("SELECT path FROM album_folders JOIN albums ON albums.id = album_id WHERE auto").fetchall()
            inside = [row["path"] for row in chosen if any(Path(row["path"]).is_relative_to(f) for f in folders)]
            db.executemany("DELETE FROM album_folders WHERE path = ?", [(path,) for path in inside])
        db.executemany("INSERT OR REPLACE INTO album_folders (path, album_id) VALUES (?, ?)",
                       [(str(folder), album_id) for folder in folders])
        db.execute("DELETE FROM albums WHERE id NOT IN (SELECT album_id FROM album_folders WHERE album_id IS NOT NULL "
                   "UNION SELECT album_id FROM album_photos WHERE album_id IS NOT NULL)")


def edit(library, album_id, name=None, type=None, by_year=None):
    """Change an album. Photos already copied stay where they are."""
    album = get(library, album_id)
    name = album["name"] if name is None else name
    type = album["type"] if type is None else type
    by_year = album["by_year"] if by_year is None else by_year
    _check(name, type)
    same = (name.strip(), type) == (album["name"], album["type"])
    with library.db as db:
        db.execute("UPDATE albums SET name = ?, type = ?, by_year = ?, folder = ?, auto = 0 WHERE id = ?",
                   (name.strip(), type, by_year, album["folder"] if same else None, album_id))


def get(library, album_id):
    row = library.db.execute("SELECT * FROM albums WHERE id = ?", (album_id,)).fetchone()
    if not row:
        raise UserError(f"There's no album number {album_id}.")
    return row


def _check(name, type):
    if not name.strip():
        raise UserError("An album needs a name.")
    if type not in TYPES:
        raise ValueError(type)
