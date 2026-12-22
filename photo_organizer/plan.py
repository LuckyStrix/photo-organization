"""Decides what goes where in the tidy library. Only plans: nothing here touches a file."""

import calendar
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import dates, looks
from .albums import EVENT
from .files import HEIC, JPEG, os_path, safe_name
from .library import UserError


@dataclass
class Item:
    file: dict       # row from the files table
    dest: str        # relative to the library, with forward slashes
    lead: dict       # the photo whose date it uses (often itself)
    lead_hash: str | None  # set for sidecars only
    event_id: int | None = None  # set when it goes in an event's folder
    converted: bool = False      # make a JPG of it, beside the original


@dataclass
class Plan:
    items: list = field(default_factory=list)
    waiting: list = field(default_factory=list)       # held until someone checks the date
    duplicates: list = field(default_factory=list)    # (extra copy, the one being kept)
    already_done: list = field(default_factory=list)  # rows with "dest" added
    left_out: list = field(default_factory=list)      # (sidecar, why)
    album_places: dict = field(default_factory=dict)  # {album id: the folders it has, or will have, in the library}
    misplaced: list = field(default_factory=list)     # in the library, but would go somewhere else now

    def folders(self):
        """{folder: number of files}, for the preview."""
        return dict(sorted(Counter(item.dest.rpartition("/")[0] for item in self.items).items()))

    def bytes_needed(self):
        return sum(item.file["size"] * (4 if item.converted else 1) for item in self.items)  # a JPG can be far bigger than a HEIC


# --- Plan ------------------------------------------------------------------

def make_plan(library, put_back=()):
    """put_back: files taken out for a move, which return even if a setting now says not to copy such files.
    They're given as (lead hash, hash) for sidecars, and as the photo's hash for a JPG made from it.
    """
    if not library.scan_finished:
        raise UserError("The photos haven't been fully scanned yet. Scan first.")
    db, settings = library.db, library.settings
    plan = Plan()
    rows = [dict(r) for r in db.execute("SELECT * FROM files WHERE present AND hash IS NOT NULL ORDER BY path")]
    by_id = {r["id"]: r for r in rows}
    albums, album_of, picked = {}, {}, {}
    if settings.layout == "albums":
        albums = {r["id"]: r for r in db.execute("SELECT * FROM albums")}
        album_of = {r["path"]: r["album_id"] for r in db.execute("SELECT * FROM album_folders WHERE album_id IS NOT NULL")}
        picked = {r["hash"]: r["album_id"] for r in db.execute("SELECT * FROM album_photos WHERE album_id IS NOT NULL")}
    media = [r for r in rows if r["kind"] != "sidecar"]
    aside = {r["hash"] for r in db.execute("SELECT hash FROM decisions WHERE choice = 'aside'")}
    for row in media:
        row["aside"] = row["hash"] in aside
        nearest = next((str(p) for p in Path(row["path"]).parents if str(p) in album_of), None)
        row["album"] = albums.get(picked.get(row["hash"])) or (albums[album_of[nearest]] if nearest else None)

    # One copy of each identical photo.
    same = defaultdict(list)
    for row in media:
        same[row["hash"]].append(row)
    keepers = {digest: min(group, key=_keep_order) for digest, group in same.items()}
    plan.duplicates = [(row, keepers[row["hash"]]) for row in media if row is not keepers[row["hash"]]]

    def lead_of(row):
        """The photo this one follows, stepping over duplicates."""
        visited = set()
        while row["lead_id"] and row["id"] not in visited:
            visited.add(row["id"])
            row = keepers[by_id[row["lead_id"]]["hash"]]
        return row

    done = db.execute("SELECT original_hash, lead_hash, dest, date, converted FROM copies WHERE state = 'done'").fetchall()
    unopenable = {r["hash"] for r in db.execute("SELECT hash FROM looks WHERE problem IS NOT NULL")}
    has_jpeg = {r["original_hash"] for r in done if r["converted"]}
    done_media = {r["original_hash"]: r["dest"] for r in done if not r["lead_hash"] and not r["converted"]}
    done_dates = {r["original_hash"]: r["date"] for r in done if not r["lead_hash"] and not r["converted"]}
    done_sidecars = {(r["lead_hash"], r["original_hash"]): r["dest"] for r in done if r["lead_hash"]}

    # Units: a lead photo with everything that travels with it.
    units = defaultdict(list)
    for keeper in keepers.values():
        units[lead_of(keeper)["hash"]].append(keeper)
    seen = set()
    for row in rows:
        if row["kind"] == "sidecar" and row["lead_id"]:
            lead = lead_of(row)
            key = (lead["hash"], row["hash"])
            if not settings.copy_sidecars and key not in done_sidecars and key not in put_back:
                plan.left_out.append((row, "Copying sidecar files is switched off."))
            elif key in seen:
                plan.duplicates.append((row, lead))
            else:
                seen.add(key)
                units[lead["hash"]].append(row)
        elif row["kind"] == "sidecar":
            plan.left_out.append((row, "No matching photo was found for this sidecar file."))

    event_folders = _event_folders(albums, keepers.values())
    names = _Names(library, [r["dest"] for r in done])

    for lead_hash, members in sorted(units.items(), key=lambda u: (keepers[u[0]]["date"] or "", keepers[u[0]]["path"])):
        lead = keepers[lead_hash]
        todo = []
        for row in members:
            row["dest"] = done_sidecars.get((lead_hash, row["hash"])) if row["kind"] == "sidecar" else done_media.get(row["hash"])
            row["lead"] = lead_hash
            if row["dest"]:
                plan.already_done.append(row)
            else:
                todo.append(row)
        jpegs = [row for row in members if (settings.convert_heic or row["hash"] in put_back) and looks.HEIC_WORKS
                 and row["hash"] not in unopenable and Path(row["path"]).suffix.lower() in HEIC and row["hash"] not in has_jpeg and not any(Path(m["path"]).suffix.lower() in JPEG for m in members)]
        unsure = settings.hold_unsure_dates and (not lead["date"] or lead["date_problem"]) and not lead["aside"]
        if lead["album"] and not lead["aside"] and (lead_hash in done_media or not unsure):
            place = done_media[lead_hash].rpartition("/")[0] if lead_hash in done_media else \
                _folder_for(lead, settings, event_folders)
            plan.album_places.setdefault(lead["album"]["id"], set()).add(place)
        if lead_hash in done_media:
            now = done_media[lead_hash].rpartition("/")[0]
            redated = done_dates[lead_hash] and done_dates[lead_hash] != lead["date"]
            if not unsure and (redated or _folder_for(lead, settings, event_folders) != now):
                plan.misplaced.append(lead)
        if not todo and not jpegs:
            continue
        if unsure and lead_hash not in done_media:
            plan.waiting.extend(todo)
            continue
        if lead_hash in done_media:  # e.g. a Live Photo's video that turned up later
            folder, _, name = done_media[lead_hash].rpartition("/")
            stem = name.rpartition(".")[0]
        else:
            folder = _folder_for(lead, settings, event_folders)
            stem = _stem_for(lead, settings)
        in_event = lead["album"] and not lead["aside"] and event_folders.get(lead["album"]["id"]) == folder
        event_id = lead["album"]["id"] if in_event else None
        endings = _endings(todo, lead)
        stem = names.claim(folder, stem, endings + [".jpg"] * bool(jpegs))
        for row, ending in zip(todo, endings):
            plan.items.append(Item(row, f"{folder}/{stem}{ending}", lead,
                                   lead_hash if row["kind"] == "sidecar" else None, event_id))
        for row in jpegs[:1]:
            plan.items.append(Item(row, f"{folder}/{stem}.jpg", lead, None, event_id, converted=True))
    return plan


_TRUST = {"user": 0, "metadata": 0, "clock fix": 0, "folder": 2, "title": 2, "uploaded": 3, "modified": 3}


def _keep_order(row):
    """Of identical files, prefer the one whose location says the most."""
    path = Path(row["path"])
    looks_copied = bool(re.search(r"copy|\(\d+\)$", path.stem, re.I))
    return (bool(row["date_problem"]), _TRUST.get(row["date_source"], 1), row["album"] is None,
            row["lead_id"] is None and row["kind"] == "video", looks_copied, len(path.parts), row["path"])


def _event_folders(albums, rows):
    """{album id: folder} for events. Once an event has photos in the library, its folder stays the same."""
    photos = defaultdict(list)
    for row in rows:
        if row["album"] and row["album"]["type"] == EVENT and row["date"] and not row["date_problem"] and not row["aside"]:
            photos[row["album"]["id"]].append(row)
    return {id: albums[id]["folder"] or f"{_year(row)}/{_date_text(row)} {safe_name(albums[id]['name'], 60)}"
            for id, group in photos.items() for row in [_first_of_event(group)]}


def _first_of_event(rows):
    """The photo an event is dated by. One stray date mustn't move the whole event."""
    def fits(row):
        guess = dates.Guess(datetime.fromisoformat(row["date"]), row["precision"], "")
        named = [g for p in Path(row["path"]).parents if dates.dates_photos(p.name) and (g := dates.parse_folder(p.name)[0])]
        return named and not dates.far_apart(guess, named[0], dates.FOLDER_SLACK)
    rows = [row for row in rows if fits(row)] or rows
    vagueness = {dates.SECOND: 0, dates.DAY: 0, dates.MONTH: 1, dates.YEAR: 2, dates.DECADE: 3}
    best = min(vagueness[row["precision"]] for row in rows)
    rows = sorted((row for row in rows if vagueness[row["precision"]] == best), key=lambda row: row["date"])
    # Start from the middle and go back while there's no gap of more than a month.
    i = (len(rows) - 1) // 2
    days = [datetime.fromisoformat(row["date"]) for row in rows]
    while i and days[i] - days[i - 1] <= dates.FOLDER_SLACK:
        i -= 1
    return rows[i]


def _year(row):
    year = int(row["date"][:4])
    return f"{year // 10 * 10}s" if row["precision"] == dates.DECADE else str(year)


def _date_text(row):
    length = {dates.MONTH: 7, dates.YEAR: 4}.get(row["precision"], 10)
    return _year(row) if row["precision"] == dates.DECADE else row["date"][:length]


def _folder_for(row, settings, event_folders):
    if row["aside"]:
        return f"Set Aside/{_year(row)}" if row["date"] and not row["date_problem"] else "Set Aside/Date Unknown"
    if not row["date"] or row["date_problem"]:
        return "Date Unknown"
    year, album = _year(row), row["album"]
    if album and album["type"] == EVENT:
        return event_folders[album["id"]]
    if album:
        return f"{year if album['by_year'] else 'Subjects'}/{safe_name(album['name'], 60)}"
    if settings.layout == "year" or row["precision"] == dates.DECADE:
        return year
    if row["precision"] == dates.YEAR:
        return f"{year}/{year} (month unknown)"
    month = int(row["date"][5:7])
    return f"{year}/{year}-{month:02} {calendar.month_name[month]}"


def _stem_for(row, settings):
    original = safe_name(Path(row["path"]).stem)
    if not settings.rename_files or not row["date"] or row["date_problem"]:
        return original
    if row["precision"] == dates.SECOND:
        stem = datetime.fromisoformat(row["date"]).strftime("%Y-%m-%d_%H%M%S")
    else:  # without a time, the old name is what tells photos apart
        stem = f"{_date_text(row)}_{original}"
    camera = dates.camera_name(json.loads(row["meta"])) if settings.camera_in_names else ""
    return f"{stem}_{safe_name(camera, 30).replace(' ', '-')}" if camera else stem


def _endings(rows, lead):
    """What follows the shared name for each file: '.jpg', '.mov', or '.jpg.xmp' if that's how it was named."""
    lead_path, result = Path(lead["path"]), []
    for row in rows:
        path = Path(row["path"])
        ending = path.suffix.lower()
        if row["kind"] == "sidecar" and path.name.lower().startswith(lead_path.name.lower() + "."):
            ending = lead_path.suffix.lower() + ending
        number, unique = 1, ending
        while unique in result:
            number += 1
            unique = f" ({number}){ending}"
        result.append(unique)
    return result


class _Names:
    """Hands out names nothing else is using. Ignores upper/lower case, as Windows does."""

    def __init__(self, library, taken):
        self.library = library
        self.taken = {dest.casefold() for dest in taken}

    def claim(self, folder, stem, endings):
        number, candidate = 1, stem
        while any(self._used(f"{folder}/{candidate}{e}") for e in endings):
            number += 1
            candidate = f"{stem}_{number}"
        self.taken.update(f"{folder}/{candidate}{e}".casefold() for e in endings)
        return candidate

    def _used(self, dest):
        return dest.casefold() in self.taken or os.path.lexists(os_path(self.library.path_of(dest)))
