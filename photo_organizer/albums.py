"""Albums: named groups of photos that get their own folder.

An event (a trip, a birthday) is filed by its date. A subject (a car, a pet, a craft) is filed
by its name, either inside each year or in one folder covering every year. An album is made of
one or more of the user's old folders, including everything inside them.
"""

from collections import defaultdict
from pathlib import Path

from . import dates
from .library import UserError

EVENT, SUBJECT = "event", "subject"
TYPES = (EVENT, SUBJECT)


def albums(library):
    """Every album, with its old folders."""
    folders = defaultdict(list)
    for row in library.db.execute("SELECT path, album_id FROM album_folders WHERE album_id IS NOT NULL ORDER BY path"):
        folders[row["album_id"]].append(row["path"])
    return [{**dict(row), "folders": folders[row["id"]]} for row in library.db.execute("SELECT * FROM albums ORDER BY name, id")]


def candidates(library):
    """Old folders whose names mean something, for the user to choose from."""
    chosen = {row["path"]: row["album_id"] for row in library.db.execute("SELECT * FROM album_folders")}
    found = defaultdict(list)
    for row in library.db.execute("SELECT source, path, date, date_problem FROM files WHERE present AND kind != 'sidecar'"):
        folder, source = Path(row["path"]).parent, Path(row["source"])
        found[str(folder)].append(row)
        while folder != source:  # "Beach Trip/2009-06-14/IMG_1.JPG" belongs to the beach trip too
            folder = folder.parent
            if folder != source:
                found[str(folder)].append(row)
    result = []
    for folder, rows in sorted(found.items()):
        name = Path(folder).name
        if label := dates.folder_label(name):
            known = sorted(r["date"] for r in rows if r["date"] and not r["date_problem"])
            named = dates.parse_folder(name)[0]
            if named and named.precision == dates.YEAR and known and \
                    not any(date[:4] == str(named.when.year) for date in known):
                label = name  # the year isn't when these were taken, so it's part of the name
            result.append({"path": folder, "label": label, "photos": len(rows), "album_id": chosen.get(folder),
                           "answered": folder in chosen, "looks_like_event": _fits(named, known),
                           "first": known[0][:10] if known else None, "last": known[-1][:10] if known else None})
    return result


def _fits(named, known):
    """True if the folder's name gives a date that its photos agree with."""
    if not named or not known:
        return False
    first, last = (day.isoformat() for day in (named.span()[0] - dates.FOLDER_SLACK, named.span()[1] + dates.FOLDER_SLACK))
    return sum(first <= date <= last for date in known) > len(known) / 2


def preselect(library):
    """Make an event of each dated, named folder the user hasn't decided about yet."""
    if library.settings.preselect_events:
        for folder in candidates(library):
            if folder["looks_like_event"] and not folder["answered"]:
                create(library, [folder["path"]], folder["label"])


# --- Changes ---------------------------------------------------------------

def create(library, folders, name, type=EVENT, by_year=True):
    """Make an album from old folders, taking them out of any other album. Returns its number."""
    _check(name, type)
    with library.db as db:
        album_id = db.execute("INSERT INTO albums (name, type, by_year) VALUES (?, ?, ?)",
                              (name.strip(), type, by_year)).lastrowid
    assign(library, folders, album_id)
    return album_id


def assign(library, folders, album_id):
    """Put old folders in an album. Use None for "this isn't an album", which is remembered."""
    if album_id is not None:
        get(library, album_id)
    with library.db as db:
        db.executemany("INSERT OR REPLACE INTO album_folders (path, album_id) VALUES (?, ?)",
                       [(str(folder), album_id) for folder in folders])
        db.execute("DELETE FROM albums WHERE id NOT IN (SELECT album_id FROM album_folders WHERE album_id IS NOT NULL)")


def edit(library, album_id, name=None, type=None, by_year=None):
    """Change an album. Photos already copied stay where they are."""
    album = get(library, album_id)
    name = album["name"] if name is None else name
    type = album["type"] if type is None else type
    by_year = album["by_year"] if by_year is None else by_year
    _check(name, type)
    with library.db as db:
        db.execute("UPDATE albums SET name = ?, type = ?, by_year = ?, folder = NULL WHERE id = ?",
                   (name.strip(), type, by_year, album_id))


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
